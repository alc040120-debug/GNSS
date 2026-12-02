"""CSV 读取、字段校验、质量筛选及坐标 3σ 粗差剔除。"""

import csv
from pathlib import Path
import warnings

import numpy as np
import pandas as pd

import config


class DataValidationError(ValueError):
    """输入文件或观测记录不满足数据约定。"""


REQUIRED_COLUMNS = ('time', 'x', 'y', 'z', 'satellites', 'pdop')
ALIASES = {
    '时间': 'time', 'time': 'time', 'timestamp': 'time',
    'x坐标': 'x', 'x': 'x', 'y坐标': 'y', 'y': 'y',
    'z坐标': 'z', 'z': 'z', '卫星数': 'satellites',
    'satellites': 'satellites', 'pdop值': 'pdop', 'pdop': 'pdop',
}


def _column_name(value):
    name = str(value).strip().lower()
    return ALIASES.get(name, name)


def read_gnss_csv(path, on_invalid=config.DEFAULT, encoding=config.DEFAULT):
    """返回 (有效记录, 拒绝记录)。默认遇到非法行立即报错，不静默填零。

    时间采用无时区 ISO 8601 字符串，各历元须使用同一时间标准。
    source_row 为含标题的 CSV 记录序号；对普通单行记录等于文件行号。
    """
    on_invalid = config.resolve(on_invalid, 'ON_INVALID')
    encoding = config.resolve(encoding, 'INPUT_ENCODING')
    if on_invalid not in ('raise', 'drop'):
        raise ValueError("on_invalid 只能是 'raise' 或 'drop'。")
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f'文件不存在：{path}')
    if not path.is_file():
        raise DataValidationError(f'输入路径不是文件：{path}')
    try:
        # 先检查标题，避免 pandas 自动改写重复列名而掩盖输入错误。
        with path.open('r', encoding=encoding, newline='') as handle:
            reader = csv.reader(handle, strict=True)
            header = next(reader, [])
            normalized = [_column_name(name) for name in header]
            if not header:
                raise DataValidationError(f'CSV 文件为空：{path}')
            if len(normalized) != len(set(normalized)):
                raise DataValidationError('CSV 存在重复列名或重复含义的中英文列。')
            missing = sorted(set(REQUIRED_COLUMNS) - set(normalized))
            if missing:
                raise DataValidationError('缺少必需字段：' + ', '.join(missing))
            rows = []
            for record_number, row in enumerate(reader, start=2):
                if not row:
                    row = [''] * len(header)
                if len(row) != len(header):
                    raise DataValidationError(
                        f'CSV 第 {record_number} 条记录字段数为 {len(row)}，应为 {len(header)}。')
                rows.append(row)
        # 显式核对宽度，避免多余首字段被隐式当作索引而静默错位。
        raw = pd.DataFrame(rows, columns=normalized)
    except (UnicodeError, LookupError) as exc:
        raise DataValidationError(f'无法按 {encoding} 解码文件，请检查 --encoding。') from exc
    except (pd.errors.ParserError, pd.errors.EmptyDataError, csv.Error) as exc:
        raise DataValidationError(f'CSV 格式错误：{exc}') from exc
    if raw.empty:
        raise DataValidationError('CSV 没有观测记录。')
    raw.columns = normalized
    raw = raw.loc[:, list(REQUIRED_COLUMNS)].copy()
    raw.insert(0, 'source_row', np.arange(2, len(raw) + 2))
    data = raw.copy()
    # 性能优化：仅为非法行分配原因列表，正常大文件不再逐行创建空 list。
    reasons = {}
    bad = np.zeros(len(data), dtype=bool)

    def flag(mask, message):
        indices = np.flatnonzero(np.asarray(mask, dtype=bool))
        bad[indices] = True
        for i in indices:
            if i not in reasons:
                reasons[i] = []
            reasons[i].append(message)

    text_time = raw['time'].str.strip()
    has_timezone = text_time.str.contains(
        r'[zZ]$|[Tt ]\d{2}.*[+-]\d{2}(?::?\d{2})?(?::?\d{2}(?:\.\d+)?)?$', regex=True)
    flag(has_timezone, '时间不应带时区，请先统一为同一无时区时间标准')
    # 非时间字符串、空值、超出 pandas 时间范围均转换为 NaT 后报告。
    data['time'] = pd.to_datetime(text_time.mask(has_timezone, ''),
                                  format='ISO8601', errors='coerce')
    flag(data['time'].isna(), '时间缺失或不是有效 ISO 8601 日期时间')
    for column in REQUIRED_COLUMNS[1:]:
        values = pd.to_numeric(raw[column].str.strip(), errors='coerce')
        data[column] = values.astype(float)
        flag(~np.isfinite(data[column]), f'{column} 缺失或不是有限数值')
    sat = data['satellites']
    flag(np.isfinite(sat) & ((sat < 0) | (sat != np.floor(sat))),
         '卫星数必须是非负整数')
    flag(np.isfinite(data['pdop']) & (data['pdop'] <= 0), 'PDOP 必须大于 0')
    # 重复历元全部标记，避免随意保留某一条改变统计结果。
    flag(data['time'].notna() & data['time'].duplicated(keep=False), '时间重复')
    rejected = raw.loc[bad].copy()
    rejected['reason'] = ['；'.join(reasons[i]) for i in np.flatnonzero(bad)]
    if bad.any() and on_invalid == 'raise':
        details = ' | '.join(
            f'第 {row.source_row} 条记录：{row.reason}'
            for row in rejected.head(5).itertuples())
        raise DataValidationError(f'发现 {int(bad.sum())} 条非法记录。{details}')
    # 性能优化：常见的全有效、已按历元升序 CSV 不再复制全长布尔筛选或重复排序。
    valid = data.loc[~bad] if bad.any() else data
    if not valid['time'].is_monotonic_increasing:
        valid = valid.sort_values('time', kind='stable')
    valid = valid.reset_index(drop=True)
    if valid.empty:
        raise DataValidationError('数据校验后没有有效观测记录。')
    return valid, rejected.reset_index(drop=True)


def filter_quality(data, min_satellites=config.DEFAULT, max_pdop=config.DEFAULT):
    """可选卫星数与 PDOP 质量筛选；显式 None 不启用对应质量阈值。"""
    min_satellites = config.resolve(min_satellites, 'MIN_SATELLITES')
    max_pdop = config.resolve(max_pdop, 'MAX_PDOP')
    if min_satellites is not None:
        if not np.isfinite(min_satellites) or min_satellites < 0 or int(min_satellites) != min_satellites:
            raise ValueError('最小卫星数必须为非负整数。')
    if max_pdop is not None and (not np.isfinite(max_pdop) or max_pdop <= 0):
        raise ValueError('最大 PDOP 必须是有限正数。')
    # 性能优化：默认不开启质量阈值时，直接返回独立副本，省去全长掩码和字符串列。
    if min_satellites is None and max_pdop is None:
        rejected = data.iloc[:0].copy()
        rejected['reason'] = pd.Series('', index=rejected.index)
        return data.copy().reset_index(drop=True), rejected.reset_index(drop=True)
    rejected_mask = pd.Series(False, index=data.index)
    reasons = pd.Series('', index=data.index)
    if min_satellites is not None:
        mask = data['satellites'] < min_satellites
        rejected_mask |= mask
        reasons.loc[mask] += f'卫星数小于 {min_satellites}；'
    if max_pdop is not None:
        mask = data['pdop'] > max_pdop
        rejected_mask |= mask
        reasons.loc[mask] += f'PDOP 大于 {max_pdop}；'
    rejected = data.loc[rejected_mask].copy()
    rejected['reason'] = reasons.loc[rejected_mask].str.rstrip('；')
    return data.loc[~rejected_mask].copy().reset_index(drop=True), rejected.reset_index(drop=True)


def sigma_clip(data, sigma=config.DEFAULT, max_iterations=config.DEFAULT):
    """任何坐标分量超过均值 ± sigma×样本标准差即剔除整行。

    默认单轮 3σ，不把逐轮重新估计阈值误写成一次 3σ。
    小于 3 点不估计阈值；零标准差轴不剔点；返回值不修改输入。
    """
    sigma = config.resolve(sigma, 'SIGMA')
    max_iterations = config.resolve(max_iterations, 'MAX_ITERATIONS')
    if not np.isfinite(sigma) or sigma <= 0:
        raise ValueError('sigma 必须是有限正数。')
    if (isinstance(max_iterations, bool) or not isinstance(max_iterations, (int, np.integer))
            or max_iterations < 1):
        raise ValueError('max_iterations 必须是正整数。')
    if data.empty:
        raise DataValidationError('没有可供粗差剔除的有效观测。')
    xyz = data.loc[:, ['x', 'y', 'z']].to_numpy(dtype=float)
    if not np.isfinite(xyz).all():
        raise DataValidationError('粗差剔除输入含非法坐标，请先完成数据校验。')
    if len(data) <= 10:
        warnings.warn('有效样本不超过 10 个，使用样本标准差的 3σ 检出能力有限。',
                      RuntimeWarning, stacklevel=2)
    current = data.copy().reset_index(drop=True)
    # 性能优化：复用已验证的坐标数组，每轮只同步保留行，不重复抽取 pandas 三列。
    values = xyz
    rejected_parts = []
    for iteration in range(1, max_iterations + 1):
        if len(current) < 3:
            break
        # 先减固定原点，减轻百万米 ECEF 上毫米差分的均值舍入误差。
        centered = values - values[0]
        mean = centered.mean(axis=0)
        std = centered.std(axis=0, ddof=1)
        if not np.isfinite(mean).all() or not np.isfinite(std).all():
            raise DataValidationError('坐标量级过大，无法进行稳定的 3σ 计算。')
        outside = (std > 0) & (np.abs(centered - mean) > sigma * std)
        bad = outside.any(axis=1)
        if not bad.any():
            break
        rejected = current.loc[bad].copy()
        axes = np.array(['X', 'Y', 'Z'])
        rejected['reason'] = [
            f'{sigma:g}σ 粗差，第 {iteration} 轮，超限轴：' + ','.join(axes[mask])
            for mask in outside[bad]
        ]
        rejected_parts.append(rejected)
        current = current.loc[~bad].reset_index(drop=True)
        if iteration < max_iterations:
            values = values[~bad]
    empty = data.iloc[:0].copy()
    empty['reason'] = pd.Series(dtype=str)
    rejected = pd.concat(rejected_parts, ignore_index=True) if rejected_parts else empty
    return current, rejected.reset_index(drop=True)
