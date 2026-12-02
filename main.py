"""GNSS 形变监测：读取、清洗、转换、三模式滤波、预警、统计及对比输出。"""

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import inspect
import io
import json
from pathlib import Path
import sys
import warnings

import pandas as pd

import config

from data_clean import DataValidationError, filter_quality, read_gnss_csv, sigma_clip
from coord_transform import transform_displacements
from displacement_filter import (
    kalman_filter, moving_average, validate_kalman_parameters, validate_window_size,
)
from alarm import detect_alarms, validate_thresholds
from stats_calc import calculate_statistics, validate_segment
from plot_draw import plot_displacements
from report_generator import generate_monitoring_report
from batch_summary import build_success_row, build_failure_row, write_summary_total
from logging_utils import batch_logger


PROJECT_DIR = config.PROJECT_DIR
FILTER_MODES = ('none', 'moving_average', 'kalman')
DISPLACEMENT_DIRECTIONS = ('east', 'north', 'up', 'settlement', 'horizontal', 'displacement_3d')


class GNSSArgumentParser(argparse.ArgumentParser):
    """在参数解析阶段提供中文阈值及滤波配置错误说明。"""

    def error(self, message):
        if any(flag in message for flag in
               ('--east-threshold', '--north-threshold', '--vertical-threshold')):
            self.print_usage(sys.stderr)
            self.exit(2, f'[错误] 预警阈值参数错误：{message}\n'
                         '请提供有限正数（单位 mm），不能为零、负数、NaN 或无穷大。\n')
        if any(flag in message for flag in
               ('--filter-mode', '--filter-window', '--kalman-', '--enable-filter', '--disable-filter')):
            self.print_usage(sys.stderr)
            self.exit(2, f'[错误] 滤波参数错误：{message}\n请使用 --help 查看模式和参数格式。\n')
        super().error(message)


def resolve_filter_mode(filter_mode=None, enable_filter=None):
    """兼容旧布尔开关；显式冲突报错；省略时读取配置，旧显式开关可覆盖配置。"""
    if enable_filter is not None and not isinstance(enable_filter, bool):
        raise ValueError('enable_filter 必须是布尔值 True、False 或 None。')
    legacy_mode = None if enable_filter is None else ('moving_average' if enable_filter else 'none')
    if filter_mode is None:
        filter_mode = legacy_mode if legacy_mode is not None else config.FILTER_MODE
    if not isinstance(filter_mode, str) or filter_mode not in FILTER_MODES:
        raise ValueError('滤波模式必须为 none、moving_average 或 kalman。')
    if legacy_mode is not None and legacy_mode != filter_mode:
        raise ValueError('filter_mode 与旧 enable_filter 开关冲突，请只设置一种模式。')
    return filter_mode


def _series_statistics(displacement, series, segment, source_file, counts):
    if series == 'original':
        data = displacement
    else:
        mapping = {f'{direction}_{series}_mm': f'{direction}_mm'
                   for direction in ('east', 'north', 'settlement')}
        data = displacement[['time', *mapping]].rename(columns=mapping)
    statistics = calculate_statistics(data, segment)
    statistics.insert(0, 'source_file', source_file)
    for key, value in counts.items():
        statistics[key] = value
    return statistics


def run_pipeline(input_files, output_dir, reference_xyz=config.DEFAULT, segment=config.DEFAULT,
                 on_invalid=config.DEFAULT, min_satellites=config.DEFAULT, max_pdop=config.DEFAULT,
                 sigma=config.DEFAULT, max_iterations=config.DEFAULT, encoding=config.DEFAULT,
                 enable_filter=None, filter_window=config.DEFAULT, east_threshold=config.DEFAULT,
                 north_threshold=config.DEFAULT, vertical_threshold=config.DEFAULT, filter_mode=None,
                 kalman_process_noise=config.DEFAULT, kalman_measurement_noise=config.DEFAULT,
                 kalman_initial_velocity_variance=config.DEFAULT):
    """三模式选择正式结果，始终计算两个滤波序列用于三栏图和同口径统计。

    summary.csv 保留未滤波口径；selected_summary.csv 对应所选模式。
    所有模式预警均使用清洗后未滤波位移；全部输入计算完成才开始写出。
    """
    # 省略参数读取当前配置；显式 None 对告警/质量/基准仍保留原义。
    reference_xyz = config.resolve(reference_xyz, 'REFERENCE_XYZ')
    segment = config.resolve(segment, 'STAT_SEGMENT')
    on_invalid = config.resolve(on_invalid, 'ON_INVALID')
    min_satellites = config.resolve(min_satellites, 'MIN_SATELLITES')
    max_pdop = config.resolve(max_pdop, 'MAX_PDOP')
    sigma = config.resolve(sigma, 'SIGMA')
    max_iterations = config.resolve(max_iterations, 'MAX_ITERATIONS')
    encoding = config.resolve(encoding, 'INPUT_ENCODING')
    filter_window = config.resolve(filter_window, 'FILTER_WINDOW')
    east_threshold = config.resolve(east_threshold, 'EAST_THRESHOLD_MM')
    north_threshold = config.resolve(north_threshold, 'NORTH_THRESHOLD_MM')
    vertical_threshold = config.resolve(vertical_threshold, 'VERTICAL_THRESHOLD_MM')
    kalman_process_noise = config.resolve(kalman_process_noise, 'KALMAN_PROCESS_NOISE')
    kalman_measurement_noise = config.resolve(kalman_measurement_noise, 'KALMAN_MEASUREMENT_NOISE')
    kalman_initial_velocity_variance = config.resolve(kalman_initial_velocity_variance, 'KALMAN_INITIAL_VELOCITY_VARIANCE')
    plot_options = config.plot_settings()
    filter_mode = resolve_filter_mode(filter_mode, enable_filter)
    filter_window = validate_window_size(filter_window)
    q, r, pv = validate_kalman_parameters(
        kalman_process_noise, kalman_measurement_noise, kalman_initial_velocity_variance)
    alarm_thresholds = validate_thresholds(east_threshold, north_threshold, vertical_threshold)
    if isinstance(input_files, (str, Path)):
        input_files = [input_files]
    files = [Path(item).resolve() for item in input_files]
    if not files:
        raise ValueError('至少提供一个输入 CSV 文件。')
    if len({file.stem.casefold() for file in files}) != len(files):
        raise ValueError('多个输入文件的文件名主干相同，会导致输出冲突，请先重命名。')
    segment = validate_segment(segment)
    output_dir = Path(output_dir).resolve()
    alarm_log_path = output_dir / 'alarm_log.csv'
    comparison_path = output_dir / 'filter_comparison.csv'
    selected_summary_path = output_dir / 'selected_summary.csv'
    explanation_path = output_dir / 'filter_comparison.txt'
    explanation_source = PROJECT_DIR / 'FILTER_COMPARISON.txt'
    generated = [output_dir / name for name in
                 ('summary.csv', 'selected_summary.csv', 'processing_report.json',
                  'alarm_log.csv', 'filter_comparison.csv', 'filter_comparison.txt')]
    for file in files:
        generated.extend(output_dir / (file.stem + suffix) for suffix in
                         ('_displacements.csv', '_rejected.csv', '_east.png', '_north.png', '_settlement.png'))
    protected = [*files, explanation_source.resolve()]
    for target in generated:
        if target.resolve() in protected or (target.exists() and any(
                file.exists() and target.samefile(file) for file in protected)):
            raise ValueError('输出文件路径或链接与原始输入或项目说明冲突，请更换输出目录。')
    explanation_template = explanation_source.read_text(encoding='utf-8')
    prepared = []
    selected_series = 'original' if filter_mode == 'none' else filter_mode
    for file in files:
        valid, invalid = read_gnss_csv(file, on_invalid=on_invalid, encoding=encoding)
        raw_count = len(valid) + len(invalid)
        quality_data, quality_rejected = filter_quality(valid, min_satellites, max_pdop)
        if quality_data.empty:
            raise DataValidationError(f'{file.name}：质量筛选后无有效数据。')
        cleaned, outliers = sigma_clip(quality_data, sigma, max_iterations)
        if cleaned.empty:
            raise DataValidationError(f'{file.name}：粗差剔除后无有效数据。')
        displacement, metadata = transform_displacements(cleaned, reference_xyz)
        alarms = detect_alarms(displacement, east_threshold=alarm_thresholds['east'],
                               north_threshold=alarm_thresholds['north'],
                               vertical_threshold=alarm_thresholds['vertical'],
                               source_file=file.name)
        # 比较视图始终需要两个算法；*_filtered_mm 别名只代表所选模式。
        displacement = moving_average(displacement, filter_window)
        displacement = displacement.drop(columns=[f'{direction}_filtered_mm'
                                                  for direction in DISPLACEMENT_DIRECTIONS])
        displacement = kalman_filter(displacement, q, r, pv)
        if filter_mode != 'none':
            for direction in DISPLACEMENT_DIRECTIONS:
                displacement[f'{direction}_filtered_mm'] = displacement[f'{direction}_{filter_mode}_mm']
        counts = {'raw_count': raw_count, 'invalid_count': len(invalid),
                  'quality_count': len(quality_rejected), 'outlier_count': len(outliers),
                  'cleaned_count': len(cleaned)}
        by_series = {series: _series_statistics(displacement, series, segment, file.name, counts)
                     for series in ('original', 'moving_average', 'kalman')}
        comparison = pd.concat([frame.assign(series=series)
                                for series, frame in by_series.items()], ignore_index=True)
        comparison.insert(1, 'series', comparison.pop('series'))
        selected_statistics = comparison[comparison['series'] == selected_series].copy()
        rejected_parts = []
        for stage, frame in [('validation', invalid), ('quality', quality_rejected), ('sigma', outliers)]:
            frame = frame.copy()
            frame['stage'] = stage
            if not frame.empty:
                rejected_parts.append(frame)
        rejected = (pd.concat(rejected_parts, ignore_index=True).sort_values('source_row')
                    if rejected_parts else pd.DataFrame(columns=[
                        'source_row', 'time', 'x', 'y', 'z', 'satellites', 'pdop', 'reason', 'stage']))
        prepared.append((file, displacement, by_series['original'], selected_statistics,
                         rejected, metadata, counts, comparison, alarms))
    output_dir.mkdir(parents=True, exist_ok=True)
    results, summaries, selected_summaries, comparisons, alarm_tables = [], [], [], [], []
    for file, displacement, statistics, selected, rejected, metadata, counts, comparison, alarms in prepared:
        displacement_path = output_dir / f'{file.stem}_displacements.csv'
        rejected_path = output_dir / f'{file.stem}_rejected.csv'
        displacement.to_csv(displacement_path, index=False, encoding='utf-8-sig', float_format='%.9f')
        rejected.to_csv(rejected_path, index=False, encoding='utf-8-sig')
        plots = plot_displacements(displacement, output_dir, file.stem, alarms=alarms, filter_mode=filter_mode)
        results.append({'source_file': str(file), **counts, 'metadata': metadata,
                        'alarm_count': len(alarms), 'alarm_point_count': int(alarms['time'].nunique()),
                        'displacements_path': str(displacement_path),
                        'rejected_path': str(rejected_path), 'plots': [str(p) for p in plots]})
        summaries.append(statistics)
        selected_summaries.append(selected)
        comparisons.append(comparison)
        alarm_tables.append(alarms)
    summary_path = output_dir / 'summary.csv'
    all_comparisons = pd.concat(comparisons, ignore_index=True)
    for frame, path in [(pd.concat(summaries, ignore_index=True), summary_path),
                        (pd.concat(selected_summaries, ignore_index=True), selected_summary_path),
                        (all_comparisons, comparison_path)]:
        frame.to_csv(path, index=False, encoding='utf-8-sig', float_format='%.9f', na_rep='')
    nonempty_alarms = [frame for frame in alarm_tables if not frame.empty]
    alarm_log = (pd.concat(nonempty_alarms, ignore_index=True).sort_values(
        ['time', 'source_file', 'direction'], kind='mergesort')
        if nonempty_alarms else alarm_tables[0])
    alarm_log.to_csv(alarm_log_path, index=False, encoding='utf-8-sig', na_rep='')
    overall = all_comparisons[all_comparisons['segment'] == 'overall']
    metrics = ['source_file', 'direction', 'series', 'mean_mm', 'std_mm', 'max_abs_mm', 'rate_mm_per_day']
    run_notes = (
        f'\n\n本次运行配置与全时段统计\n正式输出模式：{filter_mode}\n'
        f'滑动平均窗口：{filter_window} 个有效观测点\n'
        f'卡尔曼 q={q} mm²/day³，R={r} mm²，初始速度方差={pv} (mm/day)²\n'
        '以下标准差包含真实趋势；没有真实位移标签，不能据此断言哪种算法更准确。\n'
        + overall[metrics].to_string(index=False, float_format=lambda value: f'{value:.6f}') + '\n')
    explanation_path.write_text(explanation_template.rstrip() + run_notes, encoding='utf-8')
    report = {'summary_path': str(summary_path), 'selected_summary_path': str(selected_summary_path),
              'alarm_log_path': str(alarm_log_path), 'alarm_count': len(alarm_log),
              'filter_comparison_path': str(comparison_path),
              'filter_explanation_path': str(explanation_path),
              'parameters': {
        'segment': segment, 'sigma': sigma, 'max_iterations': max_iterations,
        # JSON 原生列表保证返回结果与落盘报告一致。
        'plot_settings': {**plot_options, 'figsize': list(plot_options['figsize']),
                          'font_candidates': list(plot_options['font_candidates'])},
        'on_invalid': on_invalid, 'encoding': encoding,
        'min_satellites': min_satellites, 'max_pdop': max_pdop,
        'filter_mode': filter_mode, 'selected_series': selected_series,
        'enable_filter': filter_mode != 'none', 'filter_window': filter_window,
        'filter_method': {'none': 'none', 'moving_average': 'trailing_moving_average',
                          'kalman': 'constant_velocity_kalman'}[filter_mode],
        'filter_min_periods': 1, 'comparison_series': ['original', 'moving_average', 'kalman'],
        'kalman_process_noise': q, 'kalman_measurement_noise': r,
        'kalman_initial_velocity_variance': pv, 'kalman_time_unit': 'day',
        'kalman_state': ['displacement_mm', 'velocity_mm_per_day'],
        'alarm_thresholds_mm': alarm_thresholds,
        'alarm_basis': 'cleaned_unfiltered_displacement',
        'alarm_rule': 'abs(displacement_mm) > threshold_mm',
        'coordinate_system': 'WGS84 ECEF metres; ENU millimetres; settlement=-up',
        'time_convention': 'naive ISO 8601, same time standard for all epochs',
    }, 'results': results}
    (output_dir / 'processing_report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    return report



_PIPELINE_SIGNATURE = inspect.signature(run_pipeline)
_PIPELINE_SETTINGS = {
    'reference_xyz': 'REFERENCE_XYZ',
    'segment': 'STAT_SEGMENT',
    'on_invalid': 'ON_INVALID',
    'min_satellites': 'MIN_SATELLITES',
    'max_pdop': 'MAX_PDOP',
    'sigma': 'SIGMA',
    'max_iterations': 'MAX_ITERATIONS',
    'encoding': 'INPUT_ENCODING',
    'filter_window': 'FILTER_WINDOW',
    'east_threshold': 'EAST_THRESHOLD_MM',
    'north_threshold': 'NORTH_THRESHOLD_MM',
    'vertical_threshold': 'VERTICAL_THRESHOLD_MM',
    'kalman_process_noise': 'KALMAN_PROCESS_NOISE',
    'kalman_measurement_noise': 'KALMAN_MEASUREMENT_NOISE',
    'kalman_initial_velocity_variance': 'KALMAN_INITIAL_VELOCITY_VARIANCE',
}

def _validate_batch_options(output_dir, options):
    """在触碰输入或输出前，复用各模块校验公共参数。"""
    try:
        bound = _PIPELINE_SIGNATURE.bind([], output_dir, **options)
        bound.apply_defaults()
        values = {key: value for key, value in bound.arguments.items()
                  if key not in ('input_files', 'output_dir')}
        for key, name in _PIPELINE_SETTINGS.items():
            values[key] = config.resolve(values[key], name)
        config.plot_settings()
        mode = resolve_filter_mode(values['filter_mode'], values['enable_filter'])
        validate_window_size(values['filter_window'])
        validate_kalman_parameters(values['kalman_process_noise'], values['kalman_measurement_noise'],
                                   values['kalman_initial_velocity_variance'])
        validate_thresholds(values['east_threshold'], values['north_threshold'], values['vertical_threshold'])
        validate_segment(values['segment'])
        if values['on_invalid'] not in ('raise', 'drop'):
            raise ValueError('on_invalid 必须为 raise 或 drop。')
        encoding = values['encoding']
        if not isinstance(encoding, str) or not encoding.strip():
            raise ValueError('输入编码必须是有效的文本编码名称。')
        # lookup 单独会接受 base64_codec 等非文本编码；包装内存流才与读CSV要求一致。
        with io.TextIOWrapper(io.BytesIO(), encoding=encoding):
            pass
        # 复用清洗模块的实际参数校验，避免两套规则；11个常值点不会产生短样本警告。
        probe = pd.DataFrame({
            'time': pd.date_range('2026-01-01', periods=11, freq='h'),
            'x': [6378137.0] * 11, 'y': [0.0] * 11, 'z': [0.0] * 11,
            'satellites': [16] * 11, 'pdop': [1.0] * 11, 'source_row': range(2, 13),
        })
        filter_quality(probe, values['min_satellites'], values['max_pdop'])
        sigma_clip(probe, values['sigma'], values['max_iterations'])
        transform_displacements(probe.iloc[:1], values['reference_xyz'])
    except (TypeError, ValueError, OverflowError, LookupError) as exc:
        raise ValueError(f'批处理参数错误：{exc}') from exc
    return values, mode


def _batch_inputs(input_files, input_dir):
    if input_files is None:
        directory = Path(input_dir) if input_dir is not None else config.resolve_path(config.INPUT_DIR)
        directory = directory.resolve()
        if not directory.is_dir():
            raise ValueError(f'输入目录不存在或不是文件夹：{directory}')
        files = [path for path in directory.iterdir()
                 if path.is_file() and path.suffix.casefold() == '.csv']
    else:
        directory = None
        files = [input_files] if isinstance(input_files, (str, Path)) else list(input_files)
    unique = {}
    for item in files:
        path = Path(item).resolve()
        unique.setdefault(str(path).casefold(), path)
    ordered = sorted(unique.values(), key=lambda path: (path.name.casefold(), str(path).casefold()))
    return ordered, directory


def _batch_destinations(files, output_root):
    """同名文件使用路径摘要后缀；同时避免和其他文件的真实主干重名。"""
    report_folder = config.report_location(output_root).parent.name.casefold()
    # 固定批次文件也属于保留名称，不能被同名输入主干占为目录。
    blocked = {report_folder, 'batch_report.json', 'batch_errors.csv', 'summary_total.csv'}
    log_directory = config.resolve_path(config.LOG_DIR)
    if log_directory.parent == output_root:
        blocked.add(log_directory.name.casefold())
    reserved = {file.stem.casefold() for file in files} | blocked
    counts = Counter(file.stem.casefold() for file in files)
    used, planned = set(), []
    for file in files:
        stem = file.stem
        name = stem
        if counts[stem.casefold()] > 1 or stem.casefold() in blocked:
            digest = hashlib.sha256(str(file).casefold().encode('utf-8')).hexdigest()
            width = 8
            name = f'{stem}__{digest[:width]}'
            while name.casefold() in reserved or name.casefold() in used:
                width += 4
                if width > len(digest):
                    raise ValueError('无法为同名输入分配唯一输出目录，请重命名输入文件。')
                name = f'{stem}__{digest[:width]}'
        child = output_root / name
        if not stem or child.resolve().parent != output_root:
            raise ValueError(f'输出子目录必须位于批次输出文件夹内：{child}')
        used.add(name.casefold())
        planned.append((file, child))
    return planned


def _check_batch_outputs(planned, output_root, batch_paths, template_path, document_path):
    """交叉保护全部原始输入；也拒绝把生成文件经链接写到输出目录之外。"""
    protected = [file for file, _ in planned] + [template_path.resolve()]
    targets = [(path, output_root) for path in batch_paths]
    if document_path.parent.resolve().parent != output_root:
        raise ValueError(f'报告目录必须位于批次输出文件夹内：{document_path.parent}')
    targets.append((document_path, document_path.parent.resolve()))
    for file, destination in planned:
        names = ['summary.csv', 'selected_summary.csv', 'filter_comparison.csv',
                 'filter_comparison.txt', 'alarm_log.csv', 'processing_report.json']
        names += [file.stem + suffix for suffix in
                  ('_displacements.csv', '_rejected.csv', '_east.png', '_north.png', '_settlement.png')]
        targets.extend((destination / name, destination.resolve()) for name in names)
    for target, owner in targets:
        resolved = target.resolve()
        if resolved.parent != owner:
            raise ValueError(f'生成文件链接指向输出目录之外：{target}')
        if resolved in protected or (target.exists() and any(
                source.exists() and target.samefile(source) for source in protected)):
            raise ValueError(f'输出路径或链接与原始输入或项目说明冲突：{target}')


def run_batch(input_files=None, output_dir=config.DEFAULT, input_dir=None, **pipeline_options):
    """逐文件隔离输出，每批独立日志；失败续跑，结束时汇总全部文件。"""
    with batch_logger(config.resolve_path(config.LOG_DIR)) as (logger, log_path):
        logger.info('[运行日志] %s', log_path)
        try:
            return _run_batch(input_files, output_dir, input_dir, pipeline_options, logger, log_path)
        except (ValueError, OSError) as exc:
            logger.error('[批处理失败] %s: %s', type(exc).__name__, exc)
            raise
        except Exception:
            logger.exception('[批处理异常] 未预期的程序异常')
            raise


def _run_batch(input_files, output_dir, input_dir, pipeline_options, logger, log_path):
    output_root = (config.resolve_path(config.OUTPUT_DIR) if output_dir is config.DEFAULT
                   else Path(output_dir).resolve())
    options, mode = _validate_batch_options(output_root, pipeline_options)
    files, source_directory = _batch_inputs(input_files, input_dir)
    planned = _batch_destinations(files, output_root)
    batch_report_path = output_root / 'batch_report.json'
    error_log_path = output_root / 'batch_errors.csv'
    summary_total_path = output_root / 'summary_total.csv'
    template_path = PROJECT_DIR / 'FILTER_COMPARISON.txt'
    document_path = config.report_location(output_root)
    _check_batch_outputs(planned, output_root, [batch_report_path, error_log_path, summary_total_path],
                         template_path, document_path)
    # 所有文件共用的说明资源错误属于整批环境错误，不能误记为逐个CSV损坏。
    template_path.read_text(encoding='utf-8')
    report = {
        'status': 'running', 'total_files': len(planned), 'success_count': 0, 'failed_count': 0,
        'started_at': datetime.now(timezone.utc).isoformat(), 'finished_at': None,
        'input_dir': str(source_directory) if source_directory is not None else None,
        'output_dir': str(output_root), 'filter_mode': mode,
        'batch_report_path': str(batch_report_path), 'error_log_path': str(error_log_path),
        'log_path': str(log_path), 'summary_total_path': str(summary_total_path),
        'summary_total_status': 'pending', 'summary_total_error': None,
        'results': [], 'errors': [],
        'report_status': 'pending', 'report_path': None, 'report_error': None,
    }

    def save_report():
        batch_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False),
                                     encoding='utf-8')

    output_root.mkdir(parents=True, exist_ok=True)
    fields = ['index', 'source_file', 'output_dir', 'error_type', 'message']
    total_rows = []
    logger.info('[批处理开始] 文件 %s 个，模式 %s，输出 %s', len(planned), mode, output_root)
    with error_log_path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        stream.flush()
        save_report()
        if not planned:
            logger.warning('[批处理] 未找到 CSV 文件。')
        for index, (source, destination) in enumerate(planned, start=1):
            logger.info('[处理 %s/%s] %s → %s', index, len(planned), source.name, destination.name)
            caught = []
            try:
                # 将模块发出的短样本/质量等警告归入本批日志，不丢失文件上下文。
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter('always', UserWarning)
                    item = run_pipeline([source], destination, **options)
                item.update({'index': index, 'source_file': str(source), 'output_dir': str(destination),
                             'processing_report_path': str(destination / 'processing_report.json')})
                total_row = build_success_row(item)
            except (ValueError, OSError) as exc:
                error = {'index': index, 'source_file': str(source), 'output_dir': str(destination),
                         'error_type': type(exc).__name__, 'message': str(exc)}
                report['errors'].append(error)
                report['failed_count'] += 1
                total_rows.append(build_failure_row(error, mode))
                writer.writerow(error)
                stream.flush()
                logger.error('[跳过 %s/%s] %s：%s: %s', index, len(planned), source.name,
                             type(exc).__name__, exc)
            else:
                report['results'].append(item)
                report['success_count'] += 1
                total_rows.append(total_row)
                detail = item['results'][0]
                logger.info('[完成 %s/%s] %s：保留 %s 条，粗差 %s 条，告警 %s 条。',
                            index, len(planned), source.name, detail['cleaned_count'],
                            detail['outlier_count'], item['alarm_count'])
                if detail['invalid_count'] or detail['quality_count'] or detail['outlier_count']:
                    logger.warning('[数据剔除] %s：非法 %s 条，质量 %s 条，粗差 %s 条。', source.name,
                                   detail['invalid_count'], detail['quality_count'], detail['outlier_count'])
                if item['alarm_count']:
                    logger.warning('[位移告警] %s：%s 条方向事件，%s 个历元。', source.name,
                                   item['alarm_count'], detail['alarm_point_count'])
            finally:
                for warning in caught:
                    logger.warning('[模块警告] %s：%s: %s', source.name,
                                   warning.category.__name__, warning.message)
            # 中途被中断也保留已完成文件；status=running表示本批尚未完成。
            save_report()
        report['status'] = ('empty' if not planned else 'success' if not report['failed_count']
                            else 'partial' if report['success_count'] else 'failed')
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        save_report()
    # 汇总与报告各自记录失败，保留已完成的单文件结果，CLI最终据此返回非零。
    try:
        write_summary_total(summary_total_path, total_rows)
    except (ValueError, OSError) as exc:
        report['summary_total_status'] = 'failed'
        report['summary_total_error'] = f'{type(exc).__name__}: {exc}'
        logger.error('[汇总总表生成失败] %s', exc)
    else:
        report['summary_total_status'] = 'generated'
        logger.info('[汇总总表] %s', summary_total_path)
    save_report()
    try:
        generated_path = generate_monitoring_report(report)
    except (ValueError, OSError, ImportError) as exc:
        report['report_status'] = 'failed'
        report['report_error'] = f'{type(exc).__name__}: {exc}'
        logger.error('[报告生成失败] %s', exc)
    else:
        report['report_status'] = 'generated'
        report['report_path'] = str(generated_path)
        logger.info('[监测分析报告] %s', generated_path)
    save_report()
    logger.info('[批处理结束] 总数 %s，成功 %s，失败/跳过 %s。',
                report['total_files'], report['success_count'], report['failed_count'])
    logger.info('[批次报告] %s', batch_report_path)
    logger.info('[错误清单] %s', error_log_path)
    return report


def build_parser():
    parser = GNSSArgumentParser(description='GNSS 形变监测：三模式滤波、三栏对比、阈值预警和统计。')
    parser.add_argument('input_files', nargs='*', help='一个或多个 CSV；省略时扫描 config.INPUT_DIR 下全部 CSV')
    parser.add_argument('--input-dir', help='扫描此目录直接子层的全部CSV（不递归）；不能与CSV位置参数同时使用')
    parser.add_argument('--output', default=config.DEFAULT, help='输出目录；省略时使用 config.OUTPUT_DIR')
    reference_group = parser.add_mutually_exclusive_group()
    reference_group.add_argument('--reference', default=config.DEFAULT, nargs=3, type=float, metavar=('X', 'Y', 'Z'),
                        help='固定基准的 ECEF X Y Z（米）；省略时使用 config.REFERENCE_XYZ；None 表示首历元')
    reference_group.add_argument('--auto-reference', dest='reference', action='store_const', const=None,
                                 help='覆盖配置的固定基准，使用每文件首个有效点')
    parser.add_argument('--segment', default=config.DEFAULT, help='固定分段时长，例如 1D、6h、30min，或 all')
    parser.add_argument('--on-invalid', choices=['raise', 'drop'], default=config.DEFAULT,
                        help='非法记录处理：raise 报错，drop 剔除并记录；默认读 config.ON_INVALID')
    parser.add_argument('--min-satellites', type=int, default=config.DEFAULT, help='可选最小卫星数（含边界）')
    parser.add_argument('--max-pdop', type=float, default=config.DEFAULT, help='可选最大 PDOP（含边界）')
    parser.add_argument('--sigma', type=float, default=config.DEFAULT, help='粗差倍数，默认读 config.SIGMA')
    parser.add_argument('--max-iterations', type=int, default=config.DEFAULT, help='σ 剔除迭代上限，默认读 config.MAX_ITERATIONS')
    parser.add_argument('--encoding', default=config.DEFAULT, help='CSV 编码，例如 utf-8-sig、gb18030')
    switch = parser.add_mutually_exclusive_group()
    switch.add_argument('--filter-mode', choices=FILTER_MODES,
                        help='正式输出：none 不滤波、moving_average 滑动平均、kalman 卡尔曼；默认读 config.FILTER_MODE')
    switch.add_argument('--enable-filter', dest='enable_filter', action='store_true',
                        help='旧接口：等同 --filter-mode moving_average')
    switch.add_argument('--disable-filter', dest='enable_filter', action='store_false',
                        help='旧接口：等同 --filter-mode none')
    parser.set_defaults(enable_filter=None)
    parser.add_argument('--filter-window', type=int, default=config.DEFAULT,
                        help='滑动平均窗口点数，正整数，默认读 config.FILTER_WINDOW；所有模式均生成三栏对比')
    parser.add_argument('--kalman-process-noise', type=float, default=config.DEFAULT,
                        help='卡尔曼连续白噪声加速度谱密度 q，mm²/day³，有限非负数；默认读 config.KALMAN_PROCESS_NOISE')
    parser.add_argument('--kalman-measurement-noise', type=float, default=config.DEFAULT,
                        help='卡尔曼观测噪声方差 R，mm²，有限正数；省略时读取 config 的对应参数')
    parser.add_argument('--kalman-initial-velocity-variance', type=float, default=config.DEFAULT,
                        help='卡尔曼初始速度方差，(mm/day)²，有限正数；省略时读取 config 的对应参数')
    east_group = parser.add_mutually_exclusive_group()
    east_group.add_argument('--east-threshold', metavar='MM', default=config.DEFAULT,
                        help='东向绝对位移阈值（mm，有限正数）；省略时使用 config 中对应阈值')
    north_group = parser.add_mutually_exclusive_group()
    north_group.add_argument('--north-threshold', metavar='MM', default=config.DEFAULT,
                        help='北向绝对位移阈值（mm，有限正数）；省略时使用 config 中对应阈值')
    vertical_group = parser.add_mutually_exclusive_group()
    vertical_group.add_argument('--vertical-threshold', metavar='MM', default=config.DEFAULT,
                        help='竖向绝对位移阈值（mm，沉降/抬升均检查）；省略时使用 config 中对应阈值')
    east_group.add_argument('--disable-east-alarm', dest='east_threshold',
        action='store_const', const=None, help='覆盖配置，关闭该方向告警')
    north_group.add_argument('--disable-north-alarm', dest='north_threshold',
        action='store_const', const=None, help='覆盖配置，关闭该方向告警')
    vertical_group.add_argument('--disable-vertical-alarm', dest='vertical_threshold',
        action='store_const', const=None, help='覆盖配置，关闭该方向告警')
    parser.set_defaults(reference=config.DEFAULT, east_threshold=config.DEFAULT,
                        north_threshold=config.DEFAULT, vertical_threshold=config.DEFAULT)
    return parser



def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.input_files and args.input_dir is not None:
        parser.error('--input-dir 不能与 CSV 位置参数同时使用。')
    try:
        report = run_batch(
            input_files=args.input_files or None, input_dir=args.input_dir, output_dir=args.output,
            reference_xyz=args.reference, segment=args.segment, on_invalid=args.on_invalid,
            min_satellites=args.min_satellites, max_pdop=args.max_pdop,
            sigma=args.sigma, max_iterations=args.max_iterations, encoding=args.encoding,
            enable_filter=args.enable_filter, filter_window=args.filter_window,
            east_threshold=args.east_threshold, north_threshold=args.north_threshold,
            vertical_threshold=args.vertical_threshold, filter_mode=args.filter_mode,
            kalman_process_noise=args.kalman_process_noise,
            kalman_measurement_noise=args.kalman_measurement_noise,
            kalman_initial_velocity_variance=args.kalman_initial_velocity_variance)
    except (OSError, ValueError) as exc:
        print(f'[错误] {exc}', file=sys.stderr)
        return 1
    return 0 if (report['status'] == 'success' and report['report_status'] == 'generated'
                 and report['summary_total_status'] == 'generated') else 1


if __name__ == '__main__':
    raise SystemExit(main())
