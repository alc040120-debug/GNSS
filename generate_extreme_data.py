"""生成固定种子的 GNSS 极端测试输入；只写专用空目录，不覆盖已有内容。"""

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path

import config

import numpy as np
import pandas as pd


SEED = 20261125
DATASET_ID = 'gnss-extreme-v1'
COLUMNS = ['time', 'x', 'y', 'z', 'satellites', 'pdop']


def _frame(count, rng, *, noise_mm=0.08, days=None, radius=6378137.0):
    days = np.arange(count, dtype=float) / 1440.0 if days is None else np.asarray(days, dtype=float)
    noise = rng.normal(0.0, noise_mm, (count, 3))
    noise[0] = 0.0
    time = pd.Timestamp('2026-01-01') + pd.to_timedelta(days, unit='D')
    return pd.DataFrame({
        'time': time.strftime('%Y-%m-%d %H:%M:%S'),
        'x': radius - (0.4 * days + noise[:, 2]) / 1000.0,
        'y': (1.5 * days + noise[:, 0]) / 1000.0,
        'z': (-0.8 * days + noise[:, 1]) / 1000.0,
        'satellites': np.full(count, 18, dtype=int),
        'pdop': np.full(count, 1.2),
    })


def _csv_bytes(frame):
    # 优化：一次向内存缓冲区序列化，写盘前即可校验整套内容，避免半途覆盖原文件。
    return frame.to_csv(index=False, lineterminator='\n', float_format='%.12f').encode('utf-8-sig')


def _injection(kind, indices, **extra):
    indices = sorted(int(value) for value in indices)
    return {'type': kind, 'indices_zero_based': indices,
            'source_rows': [index + 2 for index in indices], 'count': len(indices), **extra}


def build_extreme_dataset(seed=SEED):
    """在内存中生成文件字节和清单；不读取/修改任何已有数据。"""
    if isinstance(seed, bool) or not isinstance(seed, (int, np.integer)) or seed < 0:
        raise ValueError('seed 必须是非负整数。')
    rng = np.random.default_rng(seed)
    files, entries = {}, {}
    truth = {
        'reference_xyz_m': [6378137.0, 0.0, 0.0],
        'origin_time': '2026-01-01 00:00:00',
        'rates_mm_per_day': {'east': 1.5, 'north': -0.8, 'settlement': 0.4},
        'formula': 'd=(time-origin)/86400s; X=6378137-(0.4*d+noise_up)/1000; '
                   'Y=(1.5*d+noise_east)/1000; Z=(-0.8*d+noise_north)/1000; '
                   '独立正态噪声；首历元噪声为零；注入发生在噪声之后。',
        'noise_std_mm': 0.08,
        'seed': int(seed),
        'rng': 'numpy.random.default_rng/PCG64；按生成器中文件顺序及调用顺序消费',
    }

    def add(name, frame, *, purpose, injections=None, expected=None, synthetic_truth=None, content=None):
        payload = _csv_bytes(frame) if content is None else content
        files[name] = payload
        entries[name] = {
            'row_count': len(frame) if frame is not None else 0,
            'purpose': purpose, 'injections': injections or [],
            'expected': expected or {}, 'synthetic_truth': synthetic_truth or dict(truth),
            'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest(),
        }

    heavy = _frame(12000, rng)
    block = np.arange(2200, 3400)
    candidates = np.setdiff1d(np.arange(1, len(heavy)), block)
    scattered = np.sort(rng.choice(candidates, size=2400, replace=False))
    heavy.loc[block, ['x', 'y', 'z']] += [0.22, 0.28, -0.25]
    heavy.loc[scattered, ['x', 'y', 'z']] += [-0.22, -0.28, 0.25]
    add('01_heavy_outliers.csv', heavy,
        purpose='12000 个有效历元，30% 坐标粗差；成片与离散同量级污染可抬高均值/标准差而遮蔽 3σ。',
        injections=[_injection('block_coordinate_outlier', block, delta_xyz_m=[0.22, 0.28, -0.25]),
                    _injection('scattered_coordinate_outlier', scattered, delta_xyz_m=[-0.22, -0.28, 0.25])],
        expected={'read_raise': 'accept', 'read_drop': 'accept', 'pipeline': 'success',
                  'known_outlier_count': 3600, 'outlier_fraction': 0.30,
                  'sigma_note': '记录实际检出率，不要求 3σ 找到全部或指定数量粗差。'})

    mixed = _frame(4000, rng).astype(object)
    injections = []
    cases = [('empty_x', 'x', ''), ('nan_y', 'y', 'NaN'), ('positive_inf_z', 'z', 'Inf'),
             ('negative_inf_x', 'x', '-Inf'), ('negative_satellites', 'satellites', -1),
             ('fractional_satellites', 'satellites', 8.5), ('zero_pdop', 'pdop', 0),
             ('negative_pdop', 'pdop', -2), ('invalid_date', 'time', '2026-02-30 00:00:00'),
             ('empty_time', 'time', ''), ('timezone_time', 'time', '2026-01-01T00:00:00Z')]
    for case_index, (kind, column, value) in enumerate(cases):
        indices = np.arange(20 + case_index * 100, 70 + case_index * 100)
        mixed.loc[indices, column] = value
        injections.append(_injection(kind, indices, column=column, value=value))
    duplicate_sources = np.arange(1200, 1250)
    duplicate_targets = np.arange(1300, 1350)
    mixed.loc[duplicate_targets, 'time'] = mixed.loc[duplicate_sources, 'time'].to_numpy()
    injections.append(_injection('duplicate_time', np.r_[duplicate_sources, duplicate_targets],
                                 changed_indices_zero_based=duplicate_targets.tolist(),
                                 note='重复时刻的原始行与复制行都应拒绝。'))
    # 有限地心坐标可通过逐字段校验；其语义与粗差检出分开记录。
    geocentre = np.arange(1500, 1505)
    mixed.loc[geocentre, ['x', 'y', 'z']] = 0.0
    injections.append(_injection('finite_geocentre_coordinate', geocentre,
                                 value_xyz_m=[0.0, 0.0, 0.0], validation_invalid=False))
    invalid_rows = sorted({row for item in injections if item['type'] != 'finite_geocentre_coordinate'
                           for row in item['source_rows']})
    add('02_mixed_invalid.csv', mixed, purpose='缺失、NaN/Inf、卫星/PDOP非法、无效/重复时间和有限地心坐标。',
        injections=injections,
        expected={'read_raise': 'reject', 'read_drop': 'accept', 'pipeline_drop': 'success',
                  'validation_invalid_count': len(invalid_rows), 'validation_invalid_source_rows': invalid_rows,
                  'validation_valid_count': 4000 - len(invalid_rows)})

    overflow = _frame(24, rng, noise_mm=0)
    overflow['x'] = np.linspace(1e300, 1.1e300, len(overflow))
    add('03_extreme_magnitude.csv', overflow, purpose='有限 1e300 坐标触发数值溢出防护；不能以有限值等同可计算。',
        injections=[_injection('finite_extreme_x', range(len(overflow)), interval_m=[1e300, 1.1e300])],
        expected={'read_raise': 'accept', 'read_drop': 'accept', 'pipeline': 'reject',
                  'failure_reason': '坐标量级超出稳定数值运算或 ECEF 基准允许范围。'},
        synthetic_truth={'physical_truth': '无工程意义；仅检验数值边界。'})

    interior = _frame(24, rng, noise_mm=0, radius=2000000.0)
    add('04_implausible_ecef.csv', interior, purpose='半径约 2000 km 的地下有限 ECEF；落在宽松半径范围内，暴露工程语义校验边界。',
        injections=[_injection('implausible_earth_interior', range(len(interior)), nominal_radius_m=2000000.0)],
        expected={'read_raise': 'accept', 'read_drop': 'accept', 'pipeline': 'observe',
                  'engineering_note': '成功不代表坐标适用于公路边坡；允许未来加强物理校验后拒绝。'},
        synthetic_truth={**truth, 'reference_xyz_m': [2000000.0, 0.0, 0.0],
                         'nominal_height_m': 2000000.0 - 6378137.0,
                         'formula': '与标准趋势相同，但 X 基准换为 2000000 m；无噪声。', 'noise_std_mm': 0.0})

    invalid = _frame(16, rng).astype(object)
    invalid['x'] = ''
    add('05_all_invalid.csv', invalid, purpose='全部行缺 X，drop 也必须拒绝空的有效集。',
        injections=[_injection('empty_x', range(len(invalid)), column='x', value='')],
        expected={'read_raise': 'reject', 'read_drop': 'reject', 'pipeline': 'reject'})
    add('06_empty.csv', None, purpose='零字节文件。', content=b'',
        expected={'read_raise': 'reject', 'read_drop': 'reject', 'pipeline': 'reject'})
    malformed = _frame(3, rng)
    malformed_content = _csv_bytes(malformed).decode('utf-8-sig').splitlines()
    malformed_content[2] += ',unexpected_extra_field'
    add('07_malformed_width.csv', malformed, purpose='中间记录多一列，禁止 CSV 静默错位。',
        content=('\n'.join(malformed_content) + '\n').encode('utf-8-sig'),
        injections=[_injection('extra_field', [1], field_count=7)],
        expected={'read_raise': 'reject', 'read_drop': 'reject', 'pipeline': 'reject'})
    days = [0, 1, 183, 365, 730]
    gaps = _frame(5, rng, noise_mm=0, days=days)
    add('08_gaps_short.csv', gaps, purpose='仅 5 点、最大历元间隔 365 天；检验真实 dt、短样本与长缺测，不据此判断持续变形。',
        injections=[_injection('sparse_epochs', range(5), elapsed_days=days)],
        expected={'read_raise': 'accept', 'read_drop': 'accept', 'pipeline': 'success',
                  'boundary': '样本少于 11 个，3σ 能力有限；图中连线不表示缺测期有观测。'},
        synthetic_truth={**truth, 'noise_std_mm': 0.0, 'elapsed_days': days})
    single = _frame(1, rng, noise_mm=0)
    add('09_single_epoch.csv', single, purpose='单历元：位移为零、标准差和速率不可估计。',
        expected={'read_raise': 'accept', 'read_drop': 'accept', 'pipeline': 'success',
                  'boundary': '标准差与速率应保留为空值，不伪造为零；不足以评价稳定性。'},
        synthetic_truth={**truth, 'noise_std_mm': 0.0})
    tail = _frame(2400, rng)
    add('10_valid_tail.csv', tail, purpose='末尾完全有效 2400 点；验证前面坏文件不阻断续跑，可单独用于有效数据计时。',
        expected={'read_raise': 'accept', 'read_drop': 'accept', 'pipeline': 'success'})
    manifest = {
        'dataset_id': DATASET_ID, 'schema_version': 1, 'seed': int(seed),
        'coordinate_system': 'WGS84 ECEF metres；原点为赤道本初子午线，E=Y,N=Z,settlement=-X',
        'time_standard': 'synthetic naive ISO8601；不代表真实监测项目',
        'source_row_definition': 'CSV 记录序号（标题为1，首数据行为2）；此集合无带换行字段。',
        'file_count': len(entries), 'total_data_rows': sum(item['row_count'] for item in entries.values()),
        'recommended_options': {'on_invalid': 'drop', 'segment': 'all', 'sigma': 3.0, 'max_iterations': 1,
                                'east_threshold': 20, 'north_threshold': 20, 'vertical_threshold': 20},
        'benchmark_files': ['01_heavy_outliers.csv', '10_valid_tail.csv'],
        'boundary_policy': 'expected=observe 的物理语义案例仅记录观测，不把现有缺陷固化为单测要求。',
        'files': entries,
    }
    files['manifest.json'] = (json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
    return files, manifest


def generate_extreme_data(output_dir=None, seed=SEED):
    """只接收空目录或与本次生成内容逐字节一致的目录；相同内容重复运行不重写。"""
    requested = Path(output_dir) if output_dir is not None else config.resolve_path(config.EXTREME_DATA_DIR)
    if requested.is_symlink():
        raise ValueError('极端数据目标不能是符号链接目录。')
    target = requested.resolve()
    payloads, manifest = build_extreme_dataset(seed)
    if target.exists():
        if not target.is_dir():
            raise ValueError('极端数据目标必须是文件夹。')
        existing = list(target.iterdir())
        if existing:
            same = {path.name for path in existing} == set(payloads) and all(
                not path.is_symlink() and path.is_file() and path.read_bytes() == payloads[path.name]
                for path in existing)
            if not same:
                raise ValueError(f'目标目录非空且内容不匹配，拒绝覆盖：{target}。请使用新的专用目录。')
            print(f'[极端数据] 已存在且逐字节一致，复用 {len(manifest["files"])} 个 CSV：{target}')
            return manifest
    else:
        target.mkdir(parents=True)
    for name, payload in payloads.items():
        # 排他创建，防止校验后出现的新文件被覆盖；失败时保留已生成部分以供检查。
        with (target / name).open('xb') as handle:
            handle.write(payload)
    print(f'[极端数据] 已生成 {manifest["file_count"]} 个 CSV、{manifest["total_data_rows"]} 条记录：{target}')
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', help='专用输出目录；已有内容不一致时拒绝覆盖')
    parser.add_argument('--seed', type=int, default=SEED)
    args = parser.parse_args()
    try:
        generate_extreme_data(args.output, args.seed)
    except (ValueError, OSError) as exc:
        parser.exit(1, f'[错误] {exc}\n')