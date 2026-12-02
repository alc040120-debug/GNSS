"""对清洗后的站心位移作滑动平均或常速度卡尔曼滤波，保留原始位移。"""

from math import isfinite
from numbers import Integral, Real

import numpy as np
import pandas as pd

import config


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


def validate_kalman_parameters(process_noise=config.DEFAULT, measurement_noise=config.DEFAULT,
                               initial_velocity_variance=config.DEFAULT):
    """校验卡尔曼方差参数，返回 (过程噪声谱密度, 观测方差, 初速方差)。

    单位依次为 mm²/day³、mm²、(mm/day)²；过程噪声允许为零。
    """
    process_noise = config.resolve(process_noise, 'KALMAN_PROCESS_NOISE')
    measurement_noise = config.resolve(measurement_noise, 'KALMAN_MEASUREMENT_NOISE')
    initial_velocity_variance = config.resolve(
        initial_velocity_variance, 'KALMAN_INITIAL_VELOCITY_VARIANCE')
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


def moving_average(displacements, window_size=config.DEFAULT):
    """返回添加滤波列的副本，不修改原始列、索引或记录数。

    窗口为当前点及前 window_size-1 个有效点，不使用未来观测。
    序列开头不足一个窗口时对已有点取平均（min_periods=1）。
    非等间隔观测仍按点数等权平均；跨日连续，不跨文件。
    *_filtered_mm 是保留的旧列名，与 *_moving_average_mm 完全相同。
    """
    window_size = config.resolve(window_size, 'FILTER_WINDOW')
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


def kalman_filter(displacements, process_noise=config.DEFAULT, measurement_noise=config.DEFAULT,
                  initial_velocity_variance=config.DEFAULT):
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
    # 性能优化：时间差按历元生成，避免为长序列额外保存 Python 浮点列表。
    intervals = ((int(current) - int(previous)) * days_per_tick
                 for previous, current in zip(ticks[:-1], ticks[1:]))
    filtered = np.empty((len(values), 3), dtype=float)
    position = values[0, :3].tolist()
    velocity = [0.0, 0.0, 0.0]
    filtered[0] = position
    p00, p01, p11 = r, 0.0, initial_variance
    # 性能优化：三轴的时间、Q、R 和初始 P 相同，P 与增益不依赖观测值，
    # 因而只递推一次共享协方差；状态仍逐轴独立，不引入轴间观测耦合。
    # 性能优化：固定 2×2 状态方程按标量展开，避免每历元反复创建小矩阵、
    # 外积及 NumPy 错误上下文。保留 Joseph 形式和每次预测/更新的有限性检查。
    for index, dt in enumerate(intervals, start=1):
        if not isfinite(dt) or dt <= 0:
            raise ValueError('卡尔曼滤波时间间隔必须是有限正数。')
        dt_squared = dt * dt
        predicted_position = [position[axis] + dt * velocity[axis] for axis in range(3)]
        a = (p00 + dt * p01) + (p01 + dt * p11) * dt + q * (dt_squared * dt / 3.0)
        b = p01 + dt * p11 + q * (dt_squared / 2.0)
        c = p11 + q * dt
        innovation_variance = a + r
        if (not all(isfinite(value) for value in (*predicted_position, a, b, c, innovation_variance))
                or innovation_variance <= 0):
            raise ValueError('卡尔曼预测结果溢出或方差非法，请检查位移、时间间隔及噪声参数。')
        gain_position = a / innovation_variance
        gain_velocity = b / innovation_variance
        residual_position = 1.0 - gain_position
        # Joseph: (I-KH) P_pred (I-KH)^T + R K K^T；上下三角平均与旧实现一致。
        left00 = residual_position * a
        left01 = residual_position * b
        left10 = -gain_velocity * a + b
        left11 = -gain_velocity * b + c
        p00 = left00 * residual_position + r * (gain_position * gain_position)
        upper01 = -left00 * gain_velocity + left01 + r * (gain_position * gain_velocity)
        lower01 = left10 * residual_position + r * (gain_velocity * gain_position)
        p01 = 0.5 * upper01 + 0.5 * lower01
        p11 = -left10 * gain_velocity + left11 + r * (gain_velocity * gain_velocity)
        for axis in range(3):
            innovation = float(values[index, axis]) - predicted_position[axis]
            position[axis] = predicted_position[axis] + gain_position * innovation
            velocity[axis] += gain_velocity * innovation
        if not all(isfinite(value) for value in (*position, *velocity, p00, p01, p11)):
            raise ValueError('卡尔曼更新结果溢出，请检查位移及噪声参数。')
        filtered[index] = position
    result = displacements.copy()
    result[['east_kalman_mm', 'north_kalman_mm', 'up_kalman_mm']] = filtered
    result['settlement_kalman_mm'] = -result['up_kalman_mm']
    result['horizontal_kalman_mm'] = np.hypot(result['east_kalman_mm'], result['north_kalman_mm'])
    result['displacement_3d_kalman_mm'] = np.hypot(
        result['horizontal_kalman_mm'], result['up_kalman_mm'])
    if not np.isfinite(result[['horizontal_kalman_mm', 'displacement_3d_kalman_mm']]).all().all():
        raise ValueError('卡尔曼滤波后位移模长溢出，请检查位移数值。')
    return result
