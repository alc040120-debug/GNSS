"""GNSS 位移阈值预警：检查清洗后未滤波位移，记录逐历元、逐方向超限事件。"""

from numbers import Real

import numpy as np
import pandas as pd

import config


DIRECTIONS = {
    'east': ('east_mm', '东向'),
    'north': ('north_mm', '北向'),
    'vertical': ('settlement_mm', '竖向'),
}
ALARM_COLUMNS = [
    'source_file', 'source_row', 'time', 'x', 'y', 'z', 'direction',
    'east_mm', 'north_mm', 'settlement_mm',
    'displacement_mm', 'threshold_mm', 'exceedance_mm',
]


def validate_thresholds(east_threshold=config.DEFAULT, north_threshold=config.DEFAULT,
                        vertical_threshold=config.DEFAULT):
    """校验毫米阈值，返回各方向的 float 或 None；None 表示该方向不启用。"""
    east_threshold = config.resolve(east_threshold, 'EAST_THRESHOLD_MM')
    north_threshold = config.resolve(north_threshold, 'NORTH_THRESHOLD_MM')
    vertical_threshold = config.resolve(vertical_threshold, 'VERTICAL_THRESHOLD_MM')
    thresholds = {}
    for direction, value in zip(DIRECTIONS, (east_threshold, north_threshold, vertical_threshold)):
        if value is None:
            thresholds[direction] = None
            continue
        message = f'{DIRECTIONS[direction][1]}预警阈值必须是有限正数（单位 mm），不能为零、负数、NaN 或无穷大。'
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, (Real, str)):
            raise ValueError(message)
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(message) from exc
        if not np.isfinite(number) or number <= 0:
            raise ValueError(message)
        thresholds[direction] = number
    return thresholds


def detect_alarms(displacements, east_threshold=config.DEFAULT, north_threshold=config.DEFAULT,
                  vertical_threshold=config.DEFAULT, source_file=''):
    """返回固定字段的告警表；不修改输入；没有告警时仍保留表头。

    对原始 east_mm、north_mm、settlement_mm 使用 abs(位移) > 阈值。
    等于阈值不告警，竖向下沉/抬升均检查；同历元多方向超限分别记录。
    日志保留原 ECEF 坐标（米），位移、阈值、超限差值均为毫米。
    输入应为清洗后的单站位移表；允许乱序，时间不能重复。
    """
    thresholds = validate_thresholds(east_threshold, north_threshold, vertical_threshold)
    if not isinstance(displacements, pd.DataFrame):
        raise ValueError('预警输入必须是 DataFrame。')
    if displacements.empty:
        return pd.DataFrame(columns=ALARM_COLUMNS)
    coordinate_columns = ['x', 'y', 'z', 'east_mm', 'north_mm', 'settlement_mm']
    missing = sorted(set(['time', *coordinate_columns]).difference(displacements.columns))
    if missing:
        raise ValueError(f"预警输入缺少字段：{', '.join(missing)}。")
    # 性能优化：仅复制告警所需字段，调用者传入多种滤波结果时无需复制整张宽表。
    fields = ['time', *coordinate_columns]
    if 'source_row' in displacements.columns:
        fields.append('source_row')
    data = displacements[fields].copy()
    try:
        data['time'] = pd.to_datetime(data['time'], errors='raise')
        values = data[coordinate_columns].to_numpy(dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError('预警输入包含非法时间、坐标或位移。') from exc
    if data['time'].isna().any() or not np.isfinite(values).all():
        raise ValueError('预警输入包含缺失时间、NaN 或无穷大坐标/位移。')
    if (not pd.api.types.is_datetime64_any_dtype(data['time'].dtype)
            or data['time'].dt.tz is not None):
        raise ValueError('预警时间必须是不带时区的统一时间。')
    if data['time'].duplicated().any():
        raise ValueError('预警时间不能重复，请先进行数据清洗。')
    data[coordinate_columns] = values
    if 'source_row' not in data.columns:
        data['source_row'] = pd.NA
    records = []
    for direction, (column, _label) in DIRECTIONS.items():
        threshold = thresholds[direction]
        if threshold is None:
            continue
        selected = data.loc[data[column].abs() > threshold,
                            ['source_row', 'time', *coordinate_columns]].copy()
        if selected.empty:
            continue
        selected['source_file'] = str(source_file)
        selected['direction'] = direction
        selected['displacement_mm'] = selected[column]
        selected['threshold_mm'] = threshold
        selected['exceedance_mm'] = selected[column].abs() - threshold
        records.append(selected[ALARM_COLUMNS])
    if not records:
        return pd.DataFrame(columns=ALARM_COLUMNS)
    # 稳定排序使同历元按 east、north、vertical 顺序输出，不依赖 DataFrame 索引。
    return pd.concat(records, ignore_index=True).sort_values(
        'time', kind='mergesort').reset_index(drop=True)
