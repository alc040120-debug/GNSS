"""按固定时间窗计算 GNSS 位移统计量与线性变化速率。"""

import numpy as np
import pandas as pd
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


def _statistics_for_group(group, segment, window_start, window_end):
    """每个方向生成一行；OLS 时间先平移再中心化，降低时间戳精度损失。"""
    start_time, end_time = group["time"].iloc[0], group["time"].iloc[-1]
    # 用相对时间，不能直接把自 1970 年以来的纳秒时间戳用于拟合。
    elapsed_days = (group["time"] - start_time).dt.total_seconds().to_numpy() / 86400.0
    duration_days = float(elapsed_days[-1])
    centered_time = elapsed_days - elapsed_days.mean()
    time_energy = float(np.dot(centered_time, centered_time))
    rows = []
    for direction, column in DIRECTIONS.items():
        values = group[column].to_numpy(dtype=float)
        mean = float(values.mean())
        net_change = float(values[-1] - values[0])
        can_estimate = len(values) > 1 and duration_days > 0.0 and time_energy > 0.0
        rate = float(np.dot(centered_time, values - mean) / time_energy) if can_estimate else np.nan
        rows.append({
            "segment": segment,
            "window_start": window_start,
            "window_end": window_end,
            "start_time": start_time,
            "end_time": end_time,
            "count": len(values),
            "duration_days": duration_days,
            "direction": direction,
            "mean_mm": mean,
            # 使用样本标准差；单样本不足以估计样本方差，以 NaN 表示。
            "std_mm": float(values.std(ddof=1)) if len(values) > 1 else np.nan,
            "min_mm": float(values.min()),
            "max_mm": float(values.max()),
            "max_abs_mm": float(np.abs(values).max()),
            "net_change_mm": net_change,
            "rate_mm_per_day": rate,
            "endpoint_rate_mm_per_day": net_change / duration_days if can_estimate else np.nan,
        })
    return rows


def calculate_statistics(displacements, segment="1D"):
    """按左闭右开固定时间窗分组，并附加整体统计。

    输入必须属于同一监测站/同一文件，时间已升序排列且不重复；
    主程序逐文件调用以避免将多个站点混算。all 只输出整体统计。
    每日零点作为固定时间窗起点，空窗口不生成统计行。
    """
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
    # 保证数值字符串等合法输入也以浮点数参与计算。
    data[list(DIRECTIONS.values())] = values
    rows = []
    if segment != "all":
        offset = to_offset(segment)
        try:
            # 直接给现有观测分配窗口，避免细频率或长缺测期生成海量空窗口。
            # 使用整数纳秒运算，保持左闭右开边界的精确性。
            origin_ns = data["time"].iloc[0].normalize().value
            step_ns = offset.nanos
            window_labels = pd.DatetimeIndex([
                pd.Timestamp(origin_ns + ((timestamp.value - origin_ns) // step_ns) * step_ns)
                for timestamp in data["time"]
            ])
            groups = data.groupby(window_labels, sort=True)
            for window_start, group in groups:
                if not group.empty:
                    rows.extend(_statistics_for_group(
                        group, segment, window_start, window_start + offset
                    ))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("分段时间窗超出支持范围，请检查时间和分段参数。") from exc
    rows.extend(_statistics_for_group(
        data, "overall", data["time"].iloc[0], data["time"].iloc[-1]
    ))
    return pd.DataFrame(rows, columns=STAT_COLUMNS)
