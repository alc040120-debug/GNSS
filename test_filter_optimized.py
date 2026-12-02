"""卡尔曼热点优化的独立冻结基线与数值边界回归测试。"""

import importlib.util
from pathlib import Path
import unittest
import warnings

import numpy as np
import pandas as pd

from displacement_filter import kalman_filter


_BASELINE = Path(__file__).resolve().parent / 'performance' / 'baseline_20261125' / 'displacement_filter.py'
_spec = importlib.util.spec_from_file_location('_gnss_filter_frozen_reference', _BASELINE)
_reference = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_reference)
_COMPONENTS = [f'{name}_kalman_mm' for name in
               ('east', 'north', 'up', 'settlement', 'horizontal', 'displacement_3d')]


def _observations(count=200, seed=20261125):
    rng = np.random.default_rng(seed)
    seconds = np.r_[0.0, np.cumsum(10.0 ** rng.uniform(-3, 4, count - 1))]
    data = pd.DataFrame({'time': pd.Timestamp('2026-01-01') + pd.to_timedelta(seconds, unit='s')})
    for direction, rate in [('east', 1.2), ('north', -0.8), ('up', 0.3)]:
        data[f'{direction}_mm'] = seconds / 86400.0 * rate + rng.normal(0, 2, count)
    data['settlement_mm'] = -data['up_mm']
    return data


class OptimizedKalmanTests(unittest.TestCase):
    def test_irregular_multi_scale_matches_frozen_reference(self):
        """不等历元、零过程噪声和跨数量级方差均与冻结旧版数值一致。"""
        data = _observations()
        scenarios = [(0.0, 1.0, 1.0), (1e-12, 1e-9, 1e-6),
                     (1e-9, 1e9, 1e-12), (1e9, 1e-9, 1e9),
                     (1e12, 1e12, 1e12), (0.01, 0.04, 1.0),
                     (1.0, 1e-12, 1e12), (1e-12, 1e12, 1.0)]
        for seed in [20261125, 26, 27]:
            data = _observations(seed=seed)
            for q, r, initial in scenarios:
                with self.subTest(seed=seed, q=q, r=r, initial=initial):
                    arguments = dict(process_noise=q, measurement_noise=r,
                                     initial_velocity_variance=initial)
                    expected = _reference.kalman_filter(data, **arguments)
                    actual = kalman_filter(data, **arguments)
                    np.testing.assert_allclose(actual[_COMPONENTS], expected[_COMPONENTS],
                                               rtol=5e-11, atol=1e-10)

    def test_full_timestamp_range_keeps_positive_python_integer_intervals(self):
        """超过 int64 纳秒时间差范围时仍以实际天数递推，不发生时间差回绕。"""
        data = _observations(3)
        data['time'] = pd.to_datetime(['1700-01-01', '2000-01-01', '2200-01-01']).astype('datetime64[ns]')
        self.assertGreater(int(data['time'].array.asi8[1]) - int(data['time'].array.asi8[0]),
                           np.iinfo(np.int64).max)
        actual = kalman_filter(data)
        expected = _reference.kalman_filter(data)
        np.testing.assert_allclose(actual[_COMPONENTS], expected[_COMPONENTS],
                                   rtol=5e-11, atol=1e-10)
        self.assertTrue(np.isfinite(actual[_COMPONENTS]).all().all())

    def test_noncontiguous_index_and_input_immutability(self):
        """优化保持任意索引、附加字段、原始列与输入对象不变。"""
        data = _observations(23)
        data.index = pd.Index([f'station:{n * 7}' for n in range(len(data))], name='epoch')
        data['quality'] = ['accepted'] * len(data)
        before = data.copy(deep=True)
        result = kalman_filter(data)
        pd.testing.assert_frame_equal(data, before)
        pd.testing.assert_frame_equal(result[data.columns], before)
        self.assertIsNot(result, data)

    def test_prefix_causality_and_axis_independence(self):
        """共享协方差不耦合观测轴，未来观测变化也不改变历史输出。"""
        data = _observations(50)
        actual = kalman_filter(data)
        prefix = kalman_filter(data.iloc[:17])
        pd.testing.assert_frame_equal(actual[_COMPONENTS].iloc[:17], prefix[_COMPONENTS])
        modified = data.copy()
        modified['north_mm'] *= 1e6
        modified.loc[17:, 'east_mm'] += 1e5
        changed = kalman_filter(modified)
        np.testing.assert_array_equal(actual['up_kalman_mm'], changed['up_kalman_mm'])
        np.testing.assert_array_equal(actual['east_kalman_mm'].iloc[:17],
                                      changed['east_kalman_mm'].iloc[:17])

    def test_single_observation_remains_initial_state(self):
        """单点数据仅初始化；沉降为天向相反数，模长来自原始三轴。"""
        data = _observations(1)
        result = kalman_filter(data, process_noise=1e308, measurement_noise=1e308)
        for direction in ['east', 'north', 'up', 'settlement']:
            self.assertEqual(result[f'{direction}_kalman_mm'].iloc[0], data[f'{direction}_mm'].iloc[0])
        expected = _reference.kalman_filter(data, process_noise=1e308, measurement_noise=1e308)
        pd.testing.assert_frame_equal(result, expected)

    def test_extreme_finite_values_fail_without_runtime_warning(self):
        """预测、观测差及模长溢出均明确报错，不静默传播 NaN/Inf。"""
        pair = _observations(2)
        pair['time'] = pd.to_datetime(['2026-01-01', '2026-01-03'])
        huge_innovation = pair.copy()
        huge_innovation['east_mm'] = [1e308, -1e308]
        huge_magnitude = pair.iloc[:1].copy()
        for column in ['east_mm', 'north_mm', 'up_mm']:
            huge_magnitude[column] = 1.5e308
        scenarios = [(pair, {'process_noise': 1e308}),
                     (pair, {'measurement_noise': 1e308}),
                     (pair, {'initial_velocity_variance': 1e308}),
                     (huge_innovation, {})]
        for data, arguments in scenarios:
            with self.subTest(arguments=arguments, east=data['east_mm'].iloc[0]):
                with warnings.catch_warnings():
                    warnings.simplefilter('error', RuntimeWarning)
                    with self.assertRaisesRegex(ValueError, '溢出|方差非法'):
                        kalman_filter(data, **arguments)
                with self.assertRaises(ValueError):
                    _reference.kalman_filter(data, **arguments)
        # NumPy hypot 在超大模长处可能先发 RuntimeWarning；异常仍必须由公开 API 明确给出。
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', RuntimeWarning)
            with self.assertRaisesRegex(ValueError, '模长溢出'):
                kalman_filter(huge_magnitude)

    def test_long_random_series_matches_frozen_reference(self):
        """长随机序列检验共享协方差累积舍入误差，无累计滤波漂移。"""
        data = _observations(4000, seed=807)
        expected = _reference.kalman_filter(data, process_noise=0, measurement_noise=0.25)
        actual = kalman_filter(data, process_noise=0, measurement_noise=0.25)
        np.testing.assert_allclose(actual[_COMPONENTS], expected[_COMPONENTS],
                                   rtol=5e-11, atol=1e-10)


if __name__ == '__main__':
    unittest.main(verbosity=2)