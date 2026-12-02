"""对清洗后的站心位移作滑动平均或常速度卡尔曼滤波，保留原始位移。"""

from numbers import Integral, Real

import numpy as np
import pandas as pd


FILTER_COLUMNS = {
    'east_mm': 'east_filtered_mm',
    'north_mm': 'north_filtered_mm',
    'up_mm': 'up_filtered_mm',
    'settlement_mm': 'settlement_filtered_mm',
}


def validate_window_size(window_size):
    """窗口按有效观测点数计，必须是正整数（不接受布尔值）。"""
    if isinstance(window_size, (bool, np.bool_)) or not isinstance(window_size, Integral):
        raise ValueError('滤波窗口必须是正整数，单位为有效观测点数。')
    if window_size < 1:
        raise ValueError('滤波窗口必须是正整数，单位为有效观测点数。')
    return int(window_size)


def validate_kalman_parameters(process_noise=0.01, measurement_noise=1.0,
                               initial_velocity_variance=1.0):
    """校验卡尔曼方差参数，返回 (过程噪声谱密度, 观测方差, 初速方差)。

    单位依次为 mm²/day³、mm²、(mm/day)²；过程噪声允许为零。
    """
    parameters = []
    for name, value, allow_zero in (
            ('过程噪声', process_noise, True),
            ('观测噪声', measurement_noise, False),
            ('初始速度方差', initial_velocity_variance, False)):
        requirement = '有限非负数' if allow_zero else '有限正数'
        message = f'卡尔曼{name}必须是{requirement}，不接受布尔值或字符串。'
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
            raise ValueError(message)
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(message) from exc
        if not np.isfinite(number) or number < 0 or (not allow_zero and number == 0):
            raise ValueError(message)
        parameters.append(number)
    return tuple(parameters)


def _validate_displacements(displacements):
    """两种滤波共用的输入校验；返回时间和东、北、天、沉降数值。"""
    if not isinstance(displacements, pd.DataFrame) or displacements.empty:
        raise ValueError('滤波输入必须是非空 DataFrame。')
    required = ['time', *FILTER_COLUMNS]
    missing = sorted(set(required).difference(displacements.columns))
    if missing:
        raise ValueError(f"滤波输入缺少字段：{', '.join(missing)}。")
    try:
        times = pd.to_datetime(displacements['time'], errors='raise')
        values = displacements[list(FILTER_COLUMNS)].to_numpy(dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError('滤波输入包含非法时间或非数值位移。') from exc
    if times.isna().any() or not np.isfinite(values).all():
        raise ValueError('滤波输入包含缺失时间、NaN 或无穷大位移。')
    if not pd.api.types.is_datetime64_any_dtype(times.dtype) or times.dt.tz is not None:
        raise ValueError('滤波时间必须是不带时区的统一时间。')
    if not times.is_monotonic_increasing or times.duplicated().any():
        raise ValueError('滤波时间必须严格升序且不能重复，请先进行数据清洗。')
    return times, values


def moving_average(displacements, window_size=5):
    """返回添加滤波列的副本，不修改原始列、索引或记录数。

    窗口为当前点及前 window_size-1 个有效点，不使用未来观测。
    序列开头不足一个窗口时对已有点取平均（min_periods=1）。
    非等间隔观测仍按点数等权平均；跨日连续，不跨文件。
    *_filtered_mm 是保留的旧列名，与 *_moving_average_mm 完全相同。
    """
    window_size = validate_window_size(window_size)
    _times, values = _validate_displacements(displacements)
    # 截断至数据长度与原窗口完全等价，也支持大于记录数的窗口。
    smoothed = pd.DataFrame(values).rolling(
        window=min(window_size, len(values)), min_periods=1).mean().to_numpy()
    if not np.isfinite(smoothed).all():
        raise ValueError('滑动平均结果溢出，请检查位移数值。')
    result = displacements.copy()
    result[list(FILTER_COLUMNS.values())] = smoothed
    # 平面和三维模长从平滑后的分量计算，不能直接对原模长取平均。
    result['horizontal_filtered_mm'] = np.hypot(
        result['east_filtered_mm'], result['north_filtered_mm'])
    result['displacement_3d_filtered_mm'] = np.hypot(
        result['horizontal_filtered_mm'], result['up_filtered_mm'])
    if not np.isfinite(result[['horizontal_filtered_mm', 'displacement_3d_filtered_mm']]).all().all():
        raise ValueError('滤波后位移模长溢出，请检查位移数值。')
    for component in ('east', 'north', 'up', 'settlement', 'horizontal', 'displacement_3d'):
        result[f'{component}_moving_average_mm'] = result[f'{component}_filtered_mm']
    return result


def kalman_filter(displacements, process_noise=0.01, measurement_noise=1.0,
                  initial_velocity_variance=1.0):
    """独立估计东、北、天位移的常速度状态 [位移 mm, 速度 mm/day]。

    使用真实历元间隔（天）递推，不使用未来观测，不重采样。
    初始状态为 [首个观测, 0]，协方差为 diag(观测方差, 初速方差)；
    首个观测仅用于初始化，输出首点与原始位移一致。沉降始终为 -up。
    """
    q, r, initial_variance = validate_kalman_parameters(
        process_noise, measurement_noise, initial_velocity_variance)
    times, values = _validate_displacements(displacements)
    # 先转 Python 整数再相减，避免跨度较大时 int64 时间差溢出。
    unit = np.datetime_data(times.dtype)[0]
    days_per_tick = float(np.timedelta64(1, unit) / np.timedelta64(1, 'D'))
    ticks = times.array.asi8
    intervals = np.array([(int(current) - int(previous)) * days_per_tick
                          for previous, current in zip(ticks[:-1], ticks[1:])])
    if not np.isfinite(intervals).all() or (intervals <= 0).any():
        raise ValueError('卡尔曼滤波时间间隔必须是有限正数。')
    filtered = np.empty((len(values), 3), dtype=float)
    identity = np.eye(2)
    observation = np.array([1.0, 0.0])
    for direction in range(3):
        state = np.array([values[0, direction], 0.0])
        covariance = np.diag([r, initial_variance])
        filtered[0, direction] = state[0]
        for index, dt in enumerate(intervals, start=1):
            with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
                transition = np.array([[1.0, dt], [0.0, 1.0]])
                process_covariance = q * np.array(
                    [[dt**3 / 3.0, dt**2 / 2.0], [dt**2 / 2.0, dt]])
                predicted_state = transition @ state
                predicted_covariance = transition @ covariance @ transition.T + process_covariance
                innovation_variance = predicted_covariance[0, 0] + r
            if (not np.isfinite(predicted_state).all()
                    or not np.isfinite(predicted_covariance).all()
                    or not np.isfinite(innovation_variance) or innovation_variance <= 0):
                raise ValueError('卡尔曼预测结果溢出或方差非法，请检查位移、时间间隔及噪声参数。')
            with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
                gain = predicted_covariance[:, 0] / innovation_variance
                state = predicted_state + gain * (values[index, direction] - predicted_state[0])
                residual = identity - np.outer(gain, observation)
                # Joseph 形式保持数值稳定；每个方向仅使用该方向观测。
                covariance = (residual @ predicted_covariance @ residual.T
                              + r * np.outer(gain, gain))
                covariance = 0.5 * covariance + 0.5 * covariance.T
            if not np.isfinite(state).all() or not np.isfinite(covariance).all():
                raise ValueError('卡尔曼更新结果溢出，请检查位移及噪声参数。')
            filtered[index, direction] = state[0]
    result = displacements.copy()
    result[['east_kalman_mm', 'north_kalman_mm', 'up_kalman_mm']] = filtered
    result['settlement_kalman_mm'] = -result['up_kalman_mm']
    result['horizontal_kalman_mm'] = np.hypot(result['east_kalman_mm'], result['north_kalman_mm'])
    result['displacement_3d_kalman_mm'] = np.hypot(
        result['horizontal_kalman_mm'], result['up_kalman_mm'])
    if not np.isfinite(result[['horizontal_kalman_mm', 'displacement_3d_kalman_mm']]).all().all():
        raise ValueError('卡尔曼滤波后位移模长溢出，请检查位移数值。')
    return result
