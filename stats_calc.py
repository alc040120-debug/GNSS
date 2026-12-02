"""按固定时间窗计算 GNSS 位移统计量与线性变化速率。"""

import numpy as np
import pandas as pd

import config
from pandas.tseries.frequencies import to_offset
from pandas.tseries.offsets import Day, Tick


STAT_COLUMNS = [
    "segment", "window_start", "window_end", "start_time", "end_time", "count",
    "duration_days", "direction", "mean_mm", "std_mm", "min_mm", "max_mm",
    "max_abs_mm", "net_change_mm", "rate_mm_per_day", "endpoint_rate_mm_per_day",
]
DIRECTIONS = {"east": "east_mm", "north": "north_mm", "settlement": "settlement_mm"}


def validate_segment(segment):
    """校验分段：接受正固定时长（如 1D/6h/30min）或者 all。"""
    if not isinstance(segment, str) or not segment.strip():
        raise ValueError("分段参数必须是非空字符串，例如 1D、6h、30min 或 all。")
    value = segment.strip()
    if value.lower() == "all":
        return "all"
    try:
        offset = to_offset(value)
        # pandas 3 将 Day 与 Tick 分离；无时区条件下 1D 仍等于固定 24 小时。
        valid = isinstance(offset, (Tick, Day)) and offset.n > 0 and offset.nanos > 0
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("分段参数非法，请使用正固定时长，例如 1D、6h 或 30min。") from exc
    if not valid:
        raise ValueError("只支持正固定时长分段，不支持月、季度、年等非固定长度周期。")
    return value


def _statistics_for_arrays(times, ticks, ticks_per_day, values, start, stop,
                           segment, window_start, window_end):
    """复用只读数组切片计算三轴统计，保留样本标准差及中心化 OLS 定义。"""
    # 不改变正常归约公式；将浮点溢出转换为可记录、可跳过的输入异常。
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            start_time, end_time = times[start], times[stop - 1]
            first_tick = int(ticks[start])
            # 性能优化：常规时间跨度直接向量化求相对时间；极长跨度使用 Python
            # 整数差，避免 int64 相减溢出后产生负时长或错误斜率。
            if int(ticks[stop - 1]) - first_tick <= np.iinfo(np.int64).max:
                elapsed_days = (ticks[start:stop] - first_tick) / ticks_per_day
            else:
                elapsed_days = np.fromiter(
                    ((int(tick) - first_tick) / ticks_per_day for tick in ticks[start:stop]),
                    dtype=float, count=stop - start)
            duration_days = float(elapsed_days[-1])
            centered_time = elapsed_days - elapsed_days.mean()
            time_energy = float(np.dot(centered_time, centered_time))
            block = values[start:stop]
            count = stop - start
            # 性能优化：一次提取三轴，避免每个分段反复建立 DataFrame / Series。
            means = block.mean(axis=0)
            stds = block.std(axis=0, ddof=1) if count > 1 else np.full(3, np.nan)
            minima, maxima = block.min(axis=0), block.max(axis=0)
            max_abs = np.abs(block).max(axis=0)
            changes = block[-1] - block[0]
            can_estimate = count > 1 and duration_days > 0.0 and time_energy > 0.0
            rows = []
            for axis, direction in enumerate(DIRECTIONS):
                rate = (float(np.dot(centered_time, block[:, axis] - means[axis]) / time_energy)
                        if can_estimate else np.nan)
                rows.append({
                    "segment": segment, "window_start": window_start, "window_end": window_end,
                    "start_time": start_time, "end_time": end_time, "count": count,
                    "duration_days": duration_days, "direction": direction,
                    "mean_mm": float(means[axis]), "std_mm": float(stds[axis]),
                    "min_mm": float(minima[axis]), "max_mm": float(maxima[axis]),
                    "max_abs_mm": float(max_abs[axis]), "net_change_mm": float(changes[axis]),
                    "rate_mm_per_day": rate,
                    "endpoint_rate_mm_per_day": float(changes[axis]) / duration_days
                    if can_estimate else np.nan,
                })
            # 数值边界：单历元的标准差/速率允许 NaN；其余计算必须保持有限。
            # dot 等底层归约未必触发 errstate，最终结果还需显式校验。
            required = [duration_days, time_energy, *means, *minima, *maxima, *max_abs, *changes]
            if count > 1:
                required.extend(stds)
            if can_estimate:
                required.extend(row[key] for row in rows
                                for key in ("rate_mm_per_day", "endpoint_rate_mm_per_day"))
            if not np.all(np.isfinite(required)):
                raise ValueError("位移统计计算溢出或产生非有限结果，请检查坐标幅值和时间间隔。")
            return rows
    except (FloatingPointError, OverflowError) as exc:
        raise ValueError("位移统计计算溢出或产生非有限结果，请检查坐标幅值和时间间隔。") from exc


def _observed_windows(times, segment):
    """只枚举有观测的窗口；以 Python 整数保护超长跨度的窗口编号。"""
    offset = to_offset(segment)
    origin_ns = times[0].normalize().value
    step_ns = offset.nanos
    ns = times.as_unit("ns").asi8
    # 性能优化：对现有历元的整数窗编号取相邻差，避免逐历元 Timestamp
    # 和 pandas groupby 开销，也不生成缺测期间的空窗口。
    if int(ns[-1]) - origin_ns <= np.iinfo(np.int64).max:
        labels = (ns - origin_ns) // step_ns
        starts = np.r_[0, np.flatnonzero(labels[1:] != labels[:-1]) + 1]
        window_starts = [origin_ns + int(labels[index]) * step_ns for index in starts]
    else:
        starts, window_starts = [], []
        previous = None
        for index, tick in enumerate(ns):
            label = (int(tick) - origin_ns) // step_ns
            if label != previous:
                starts.append(index)
                window_starts.append(origin_ns + label * step_ns)
                previous = label
    stops = [*starts[1:], len(times)]
    for start, stop, window_ns in zip(starts, stops, window_starts):
        window_start = pd.Timestamp(window_ns)
        yield int(start), int(stop), window_start, window_start + offset


def _checked_windows(times, segment):
    """仅包装时间窗生成异常，保留统计数值溢出的真实诊断。"""
    try:
        yield from _observed_windows(times, segment)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("分段时间窗超出支持范围，请检查时间和分段参数。") from exc


def calculate_statistics(displacements, segment=config.DEFAULT):
    """按左闭右开固定时间窗分组，并附加整体统计。

    输入必须属于同一监测站/同一文件，时间已升序排列且不重复；
    主程序逐文件调用以避免将多个站点混算。all 只输出整体统计。
    每日零点作为固定时间窗起点，空窗口不生成统计行。
    """
    segment = config.resolve(segment, 'STAT_SEGMENT')
    segment = validate_segment(segment)
    if not isinstance(displacements, pd.DataFrame) or displacements.empty:
        raise ValueError("统计输入必须是非空 DataFrame。")
    required = ["time", *DIRECTIONS.values()]
    missing = sorted(set(required).difference(displacements.columns))
    if missing:
        raise ValueError(f"统计输入缺少字段：{', '.join(missing)}。")
    data = displacements[required].copy()
    try:
        data["time"] = pd.to_datetime(data["time"], errors="raise")
        values = data[list(DIRECTIONS.values())].to_numpy(dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("统计输入包含非法时间或非数值位移。") from exc
    if data["time"].isna().any() or not np.all(np.isfinite(values)):
        raise ValueError("统计输入包含缺失时间、NaN 或无穷大位移。")
    if not pd.api.types.is_datetime64_any_dtype(data["time"].dtype):
        raise ValueError("统计时间格式不统一。")
    if data["time"].dt.tz is not None:
        raise ValueError("统计时间必须是不带时区的统一时间。")
    if not data["time"].is_monotonic_increasing or data["time"].duplicated().any():
        raise ValueError("统计时间必须严格升序且不能重复，请先进行数据清洗。")
    # 性能优化：只建立一次时间索引和数值矩阵，后续分段均为数组视图。
    times = pd.DatetimeIndex(data["time"])
    ticks = times.asi8
    unit = np.datetime_data(times.dtype)[0]
    ticks_per_day = {"s": 86400.0, "ms": 86400000.0,
                     "us": 86400000000.0, "ns": 86400000000000.0}[unit]
    rows = []
    if segment != "all":
        for start, stop, window_start, window_end in _checked_windows(times, segment):
            rows.extend(_statistics_for_arrays(
                times, ticks, ticks_per_day, values, start, stop,
                segment, window_start, window_end))
    rows.extend(_statistics_for_arrays(
        times, ticks, ticks_per_day, values, 0, len(times), "overall", times[0], times[-1]))
    return pd.DataFrame(rows, columns=STAT_COLUMNS)
