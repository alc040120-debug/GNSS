"""批次统一复盘表：只读取每文件原始位移的 overall 三行统计。"""

import csv
import math
import os
from numbers import Integral
from pathlib import Path
import tempfile


SUMMARY_FIELDS = (
    'source_file', 'file_name', 'status', 'filter_mode', 'statistics_series',
    'raw_count', 'cleaned_count', 'east_max_abs_mm', 'east_std_mm',
    'north_max_abs_mm', 'north_std_mm', 'settlement_max_abs_mm',
    'settlement_std_mm', 'alarm_count', 'alarm_point_count', 'error_type', 'error',
)
_DIRECTIONS = ('east', 'north', 'settlement')
_METRICS = tuple(f'{direction}_{metric}' for direction in _DIRECTIONS
                 for metric in ('max_abs_mm', 'std_mm'))
_COUNTS = ('raw_count', 'cleaned_count', 'alarm_count', 'alarm_point_count')
_FILTER_MODES = ('none', 'moving_average', 'kalman')


def _count(value, name, minimum=0):
    """计数字段必须为整数，拒绝布尔值和小数截断。"""
    if isinstance(value, bool):
        raise ValueError(f'汇总字段 {name} 必须为整数。')
    if isinstance(value, Integral):
        result = int(value)
    elif isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        result = int(value.strip())
    else:
        raise ValueError(f'汇总字段 {name} 必须为整数。')
    if result < minimum:
        raise ValueError(f'汇总字段 {name} 不能小于 {minimum}。')
    return result


def _metric(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f'汇总字段 {name} 必须为有限非负数。') from exc
    if isinstance(value, bool) or not math.isfinite(number) or number < 0:
        raise ValueError(f'汇总字段 {name} 必须为有限非负数。')
    return number


def _base_row(source_file, status, filter_mode):
    if filter_mode not in _FILTER_MODES:
        raise ValueError('汇总滤波模式必须为 none、moving_average 或 kalman。')
    if not isinstance(source_file, (str, Path)) or not str(source_file).strip():
        raise ValueError('汇总缺少原始文件路径。')
    source = Path(source_file).resolve()
    row = dict.fromkeys(SUMMARY_FIELDS, '')
    row.update(source_file=str(source), file_name=source.name, status=status,
               filter_mode=filter_mode, statistics_series='original')
    return row


def build_success_row(result):
    """将 run_batch 中一个成功的 run_pipeline 返回结果转换为总表一行。

    性能优化：使用流式 CSV 读取，仅保留 overall 三行，不重读位移时序文件。
    全时段统计固定采用清洗后未滤波位移，与告警判定口径相同。
    """
    try:
        details = result['results']
        if len(details) != 1:
            raise ValueError('每个汇总成功项必须恰好包含一个原始文件。')
        detail = details[0]
        row = _base_row(detail['source_file'], 'success', result['parameters']['filter_mode'])
        if 'source_file' in result and Path(result['source_file']).resolve() != Path(row['source_file']):
            raise ValueError('汇总成功项的原始文件路径不一致。')
        for field in _COUNTS:
            row[field] = _count(detail[field], field, minimum=1 if field == 'cleaned_count' else 0)
        if row['raw_count'] < row['cleaned_count']:
            raise ValueError('汇总保留条数不能大于原始条数。')
        if not (row['alarm_point_count'] <= row['cleaned_count']
                and row['alarm_point_count'] <= row['alarm_count'] <= 3 * row['alarm_point_count']):
            raise ValueError('汇总告警条数与告警历元数量不一致。')
        if 'alarm_count' in result and _count(result['alarm_count'], 'alarm_count') != row['alarm_count']:
            raise ValueError('汇总成功项的告警数量不一致。')
        summary_path = Path(result['summary_path'])
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError('汇总成功项缺少所需字段或结构非法。') from exc
    required = {'source_file', 'segment', 'direction', 'count', 'std_mm', 'max_abs_mm'}
    seen = set()
    try:
        with summary_path.open('r', encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream)
            header = reader.fieldnames
            if not header or len(header) != len(set(header)) or not required.issubset(header):
                raise ValueError('原始统计表缺少必需字段或存在重复表头。')
            for record in reader:
                if record.get('segment') != 'overall':
                    continue
                if None in record or any(record.get(field) is None for field in required):
                    raise ValueError('原始统计表 overall 行字段数量不正确。')
                direction = record['direction']
                if (record['source_file'] != row['file_name'] or direction not in _DIRECTIONS
                        or direction in seen):
                    raise ValueError('原始统计表 overall 文件名或方向错误，或存在重复方向。')
                count = _count(record['count'], 'count', minimum=1)
                if count != row['cleaned_count']:
                    raise ValueError('原始统计表 overall 条数与保留条数不一致。')
                row[f'{direction}_max_abs_mm'] = _metric(record['max_abs_mm'], f'{direction}_max_abs_mm')
                std = record['std_mm'].strip()
                if count == 1:
                    if std.casefold() not in ('', 'nan'):
                        raise ValueError('单点样本标准差必须为空或 NaN，不能记为零。')
                    row[f'{direction}_std_mm'] = ''
                else:
                    row[f'{direction}_std_mm'] = _metric(std, f'{direction}_std_mm')
                seen.add(direction)
    except (csv.Error, UnicodeError) as exc:
        raise ValueError(f'无法读取原始统计 CSV：{summary_path}') from exc
    if seen != set(_DIRECTIONS):
        raise ValueError('原始统计表必须包含东向、北向、沉降各一行 overall 统计。')
    return row


def build_failure_row(error, filter_mode):
    """失败文件保留路径与原因；指标留空，避免将失败误认为零位移或零告警。"""
    try:
        row = _base_row(error['source_file'], 'failed', filter_mode)
        row.update(error_type=str(error['error_type']), error=str(error['message']))
    except (KeyError, TypeError) as exc:
        raise ValueError('汇总失败项缺少所需字段或结构非法。') from exc
    return row


def write_summary_total(path, rows):
    """写出固定列顺序、UTF-8 BOM 的总表；空批次仍写表头，浮点保留九位。"""
    prepared = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(SUMMARY_FIELDS):
            raise ValueError('总表行字段必须与固定表头完全一致。')
        output = row.copy()
        if row['status'] not in ('success', 'failed') or row['statistics_series'] != 'original':
            raise ValueError('总表行状态或统计口径非法。')
        if row['status'] == 'failed':
            if any(row[field] != '' for field in (*_COUNTS, *_METRICS)):
                raise ValueError('失败文件的统计与告警指标必须留空。')
        else:
            for field in _COUNTS:
                output[field] = _count(row[field], field, minimum=1 if field == 'cleaned_count' else 0)
            for field in _METRICS:
                if field.endswith('_std_mm') and row['cleaned_count'] == 1 and row[field] == '':
                    continue
                output[field] = f'{_metric(row[field], field):.9f}'
        prepared.append(output)
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        # 同目录排他临时文件 + 原子替换，失败时保留上次完整总表。
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8-sig', newline='',
                                         prefix=f'.{destination.name}.', suffix='.tmp',
                                         dir=destination.parent, delete=False) as stream:
            temporary_path = Path(stream.name)
            writer = csv.DictWriter(stream, fieldnames=SUMMARY_FIELDS)
            writer.writeheader()
            writer.writerows(prepared)
        os.replace(temporary_path, destination)
    finally:
        if temporary_path is not None:
            # 仅清理本次排他创建的文件，不枚举或删除其他运行的临时文件。
            temporary_path.unlink(missing_ok=True)
    return destination
