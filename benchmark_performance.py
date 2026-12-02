"""可复现基准：冻结旧版与当前版在同一解释器中分别执行完整流水线。

计时覆盖读取、清洗、滤波、统计、180dpi三栏PNG、CSV/JSON和Word报告；
导入、预热、结果核对不计入。每个版本/场景使用独立子进程与输出目录。
"""
from pathlib import Path
import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def worker(args):
    # 性能测量隔离：模块只从被测版本目录导入，避免候选版缓存污染旧版。
    revision = Path(args.revision).resolve()
    sys.path.insert(0, str(revision))
    from main import run_batch
    spec = json.loads(Path(args.spec).read_text(encoding='utf-8'))
    output = Path(args.output).resolve()
    inputs = [str(Path(p).resolve()) for p in spec['inputs']]
    run_batch(inputs, output, **spec['options'])  # 同负载预热，不计入统计。
    measurements = []
    for repeat in range(args.repeats):
        started = time.perf_counter()
        cpu_started = time.process_time()
        result = run_batch(inputs, output, **spec['options'])
        cpu_seconds = time.process_time() - cpu_started
        elapsed = time.perf_counter() - started
        measurements.append({'repeat': repeat + 1, 'wall_seconds': elapsed, 'cpu_seconds': cpu_seconds})
        if result['report_status'] != 'generated':
            raise RuntimeError('报告生成失败，不能作为完整功能计时：' + str(result['report_error']))
    save_json(Path(args.measurement), {'revision': str(revision), 'case': spec['name'],
        'input_hashes': {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in inputs},
        'options': spec['options'], 'measurements': measurements,
        'median_seconds': statistics.median(row['wall_seconds'] for row in measurements),
        'min_seconds': min(row['wall_seconds'] for row in measurements),
        'max_seconds': max(row['wall_seconds'] for row in measurements),
        'batch_report_path': result['batch_report_path'],
        'status': result['status'], 'success_count': result['success_count'],
        'failed_count': result['failed_count'], 'report_status': result['report_status']})


def compare_reports(before_path, after_path):
    import numpy as np
    import pandas as pd
    before = json.loads(Path(before_path).read_text(encoding='utf-8'))
    after = json.loads(Path(after_path).read_text(encoding='utf-8'))
    errors = []
    checked_tables = 0
    max_abs_difference = 0.0
    for key in ('status', 'total_files', 'success_count', 'failed_count', 'report_status'):
        if before[key] != after[key]:
            errors.append(f'{key}: {before[key]} != {after[key]}')
    left = {item['source_file']: item for item in before['results']}
    right = {item['source_file']: item for item in after['results']}
    if left.keys() != right.keys():
        errors.append('成功文件集合不同')
    for source in left.keys() & right.keys():
        a, b = left[source], right[source]
        detail_a, detail_b = a['results'][0], b['results'][0]
        for key in ('raw_count', 'invalid_count', 'quality_count', 'outlier_count', 'cleaned_count', 'alarm_count', 'alarm_point_count'):
            if detail_a[key] != detail_b[key]:
                errors.append(f'{Path(source).name}/{key} 不同')
        paths = [(a[key], b[key]) for key in ('summary_path', 'selected_summary_path', 'filter_comparison_path', 'alarm_log_path')]
        paths += [(detail_a[key], detail_b[key]) for key in ('displacements_path', 'rejected_path')]
        for p, q in paths:
            aa, bb = pd.read_csv(p), pd.read_csv(q)
            try:
                pd.testing.assert_frame_equal(aa, bb, check_exact=False, check_dtype=False, rtol=1e-9, atol=2e-8)
                checked_tables += 1
                if aa.shape == bb.shape:
                    for column in aa.select_dtypes(include='number').columns:
                        difference = np.abs(aa[column].to_numpy(dtype=float) - bb[column].to_numpy(dtype=float))
                        finite = difference[np.isfinite(difference)]
                        if finite.size:
                            max_abs_difference = max(max_abs_difference, float(finite.max()))
            except AssertionError as exc:
                errors.append(f'{Path(source).name}/{Path(p).name}: {str(exc)[:400]}')
    old_failures = {(Path(item['source_file']).name, item['error_type']) for item in before['errors']}
    new_failures = {(Path(item['source_file']).name, item['error_type']) for item in after['errors']}
    if old_failures != new_failures:
        errors.append('失败文件或异常类型不同')
    return {'equivalent_within_tolerance': not errors, 'checked_tables': checked_tables,
            'rtol': 1e-9, 'atol': 2e-8, 'maximum_numeric_absolute_difference': max_abs_difference,
            'differences': errors}


def benchmark(args):
    baseline = Path(args.baseline).resolve()
    candidate = Path(args.candidate).resolve()
    out = Path(args.output).resolve()
    dataset = Path(args.dataset).resolve()
    base_options = {'filter_mode': 'kalman', 'east_threshold': 5.0, 'north_threshold': 3.0,
                    'vertical_threshold': 1.5, 'segment': '1D'}
    cases = [
        {'name': 'samples', 'inputs': sorted(str(p) for p in (ROOT/'sample_data').glob('*.csv')), 'options': base_options},
        {'name': 'load_12000', 'inputs': [str(ROOT/'performance'/'inputs'/'load_12000.csv')], 'options': base_options},
        {'name': 'extreme_raise', 'inputs': sorted(str(p) for p in dataset.glob('*.csv')), 'options': {**base_options, 'on_invalid': 'raise'}},
        {'name': 'extreme_drop', 'inputs': sorted(str(p) for p in dataset.glob('*.csv')), 'options': {**base_options, 'on_invalid': 'drop'}},
    ]
    if args.cases:
        cases = [case for case in cases if case['name'] in args.cases.split(',')]
    if not cases or any(not case['inputs'] for case in cases):
        raise ValueError('没有基准场景或输入；请先生成极端数据。')
    manifest_path = baseline/'snapshot_manifest.json'
    frozen = json.loads(manifest_path.read_text(encoding='utf-8'))
    for name, expected in frozen['files'].items():
        if hashlib.sha256((baseline/name).read_bytes()).hexdigest() != expected:
            raise ValueError('基线快照被更改：' + name)
    candidate_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in candidate.glob('*.py')}
    results = []
    for index, case in enumerate(cases):
        spec_path = out/'specs'/(case['name']+'.json')
        save_json(spec_path, case)
        measurements = {}
        versions = [('baseline', baseline), ('optimized', candidate)]
        if index % 2:
            versions.reverse()
        for label, revision in versions:
            measure_path = out/(label+'_'+case['name']+'.json')
            log_path = out/(label+'_'+case['name']+'.log')
            command = [sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), '--worker',
                       '--revision', str(revision), '--spec', str(spec_path), '--repeats', str(args.repeats),
                       '--measurement', str(measure_path), '--output', str(out/'runs'/label/case['name'])]
            print(f'[计时] {label}/{case["name"]}: 预热1次 + 正式{args.repeats}次', flush=True)
            with log_path.open('w', encoding='utf-8') as log:
                subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True, cwd=revision)
            measurements[label] = json.loads(measure_path.read_text(encoding='utf-8'))
        old, new = measurements['baseline'], measurements['optimized']
        verification = compare_reports(old['batch_report_path'], new['batch_report_path'])
        if old['input_hashes'] != new['input_hashes']:
            verification['equivalent_within_tolerance'] = False
            verification['differences'].append('两版本输入 SHA256 不同')
        results.append({'case': case['name'], 'baseline': old, 'optimized': new,
                        'speedup': old['median_seconds']/new['median_seconds'],
                        'reduction_percent': 100*(1-new['median_seconds']/old['median_seconds']),
                        'comparison': verification})
        print(f'[完成] {case["name"]}: {old["median_seconds"]:.3f}s → {new["median_seconds"]:.3f}s; 一致性={verification["equivalent_within_tolerance"]}', flush=True)
        save_json(out/'benchmark_results.json', {'in_progress': True, 'cases': results})
    if candidate_hashes != {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in candidate.glob('*.py')}:
        raise RuntimeError('计时期间候选代码改变，请重新测量。')
    report = {'in_progress': False, 'candidate_source_sha256': candidate_hashes, 'measured_at_utc': __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
        'environment': {'python': sys.version, 'executable': sys.executable, 'platform': platform.platform(),
            'processor': platform.processor(), 'cpu_count': os.cpu_count(),
            'dependencies': {name: importlib.metadata.version(name) for name in ('numpy','pandas','matplotlib','python-docx')}},
        'method': {'warmups_per_case_version': 1, 'repeats': args.repeats, 'clock': 'time.perf_counter',
            'includes': 'CSV读取至PNG/CSV/JSON/DOCX落盘的run_batch完整调用',
            'excludes': 'Python启动/模块导入/预热/结果比对；未清空操作系统磁盘缓存',
            'order': '各场景交替baseline/optimized先后顺序；单任务串行测量'},
        'baseline_manifest': str(manifest_path), 'cases': results}
    save_json(out/'benchmark_results.json', report)
    print(out/'benchmark_results.json')
    return 0 if all(case['comparison']['equivalent_within_tolerance'] for case in results) else 1


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', default=str(ROOT/'performance'/'baseline_20261125'))
    parser.add_argument('--candidate', default=str(ROOT))
    parser.add_argument('--dataset', default=str(ROOT/'extreme_data'))
    parser.add_argument('--output', default=str(ROOT/'performance'/'results'))
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--cases')
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    for name in ('revision', 'spec', 'measurement'):
        parser.add_argument('--'+name, help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats必须为正整数')
    if args.worker:
        worker(args)
        return 0
    return benchmark(args)

if __name__ == '__main__':
    raise SystemExit(main())
