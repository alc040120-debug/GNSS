"""小规模边界回归：数值溢出、Windows 短路径与报告覆盖保护。"""
import ctypes
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings

import numpy as np
import pandas as pd

from report_generator import _check_target, _is_redirecting_link
from stats_calc import calculate_statistics


class StatisticsBoundaryTests(unittest.TestCase):
    def frame(self, values):
        return pd.DataFrame({
            'time': pd.date_range('2026-01-01', periods=len(values), freq='h'),
            'east_mm': values, 'north_mm': np.arange(len(values), dtype=float),
            'settlement_mm': np.zeros(len(values)),
        })

    def test_extreme_standard_deviation_is_controlled_for_all_and_windows(self):
        """两点可绕过粗差筛选；标准差溢出不能输出 inf 或误报时间窗。"""
        for segment in ('all', '1D'):
            with self.subTest(segment=segment), warnings.catch_warnings():
                warnings.simplefilter('error', RuntimeWarning)
                with self.assertRaisesRegex(ValueError, '位移统计计算溢出') as caught:
                    calculate_statistics(self.frame([0.0, 1e200]), segment)
                self.assertNotIn('分段时间窗', str(caught.exception))

    def test_mean_overflow_and_nonfinite_dot_results_are_rejected(self):
        """有限输入仍可能归约溢出；检查未触发浮点异常的底层 dot 结果。"""
        with self.assertRaisesRegex(ValueError, '位移统计计算溢出'):
            calculate_statistics(self.frame([1e308, 1e308]), 'all')
        actual_dot = np.dot
        def nonfinite_rate(left, right):
            # 时间能量使用同一数组；OLS 分子模拟底层归约返回非有限数。
            return actual_dot(left, right) if left is right else np.inf
        with patch('stats_calc.np.dot', side_effect=nonfinite_rate):
            with self.assertRaisesRegex(ValueError, '位移统计计算溢出'):
                calculate_statistics(self.frame([0.0, 1.0]), 'all')

    def test_single_epoch_nan_and_ordinary_statistics_are_preserved(self):
        """单点无法估计的指标仍为 NaN，普通样本保持样本标准差与速率定义。"""
        single = calculate_statistics(self.frame([3.0]), 'all')
        self.assertTrue(single[['std_mm', 'rate_mm_per_day',
                                'endpoint_rate_mm_per_day']].isna().all().all())
        result = calculate_statistics(self.frame([0.0, 2.0, 4.0]), 'all')
        east = result.set_index('direction').loc['east']
        self.assertEqual(east['mean_mm'], 2.0)
        self.assertEqual(east['std_mm'], 2.0)
        self.assertEqual(east['rate_mm_per_day'], 48.0)
        self.assertEqual(east['endpoint_rate_mm_per_day'], 48.0)

    def test_time_window_failure_keeps_time_window_diagnostic(self):
        data = self.frame([0.0, 1.0])
        data['time'] = pd.to_datetime(['1600-01-01', '2400-01-01'])
        with self.assertRaisesRegex(ValueError, '分段时间窗超出支持范围'):
            calculate_statistics(data, '1D')


class ReportPathBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.directory = self.root / 'long monitoring report folder'
        self.directory.mkdir()
        self.batch = {'output_dir': str(self.root), 'results': [], 'errors': []}
        self.target = self.directory / 'monitoring_report.docx'

    @unittest.skipUnless(os.name == 'nt', 'Windows 8.3 路径回归仅适用于 Windows')
    def test_windows_short_directory_is_accepted(self):
        get_short_path = ctypes.WinDLL('kernel32', use_last_error=True).GetShortPathNameW
        get_short_path.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)
        get_short_path.restype = ctypes.c_uint
        needed = get_short_path(str(self.directory), None, 0)
        if not needed:
            self.fail(f'GetShortPathNameW failed: {ctypes.get_last_error()}')
        buffer = ctypes.create_unicode_buffer(needed)
        if not get_short_path(str(self.directory), buffer, needed):
            self.fail(f'GetShortPathNameW failed: {ctypes.get_last_error()}')
        short_directory = Path(buffer.value)
        if short_directory == self.directory:
            self.skipTest('该卷未启用 8.3 短名称')
        self.assertEqual(short_directory.resolve(), self.directory)
        _check_target(short_directory / self.target.name, self.batch, True)
        _check_target(short_directory / self.target.name, self.batch, False)

    def test_junction_and_symlink_metadata_are_rejected(self):
        """直接使用 lstat 标签兼容 Python 3.10，不依赖 is_junction。"""
        actual_lstat = Path.lstat
        for link_path, mode, tag in (
                (self.directory, stat.S_IFDIR, 0xA0000003),
                (self.root, stat.S_IFLNK, 0xA000000C),
                (self.target, stat.S_IFLNK, 0xA000000C)):
            def link_lstat(path):
                if path == link_path:
                    return SimpleNamespace(st_mode=mode, st_reparse_tag=tag)
                return actual_lstat(path)
            with self.subTest(path=link_path, tag=tag), patch.object(Path, 'lstat', link_lstat):
                self.assertTrue(_is_redirecting_link(link_path))
                with self.assertRaisesRegex(ValueError, '链接|联接'):
                    _check_target(self.target, self.batch, True)

    def test_input_summary_and_log_hardlinks_are_protected(self):
        """新增批次总表、运行日志及原始输入均不能被 Word 报告替换。"""
        source = self.root / 'protected.csv'
        source.write_bytes(b'original contents')
        batches = [
            dict(self.batch, summary_total_path=str(source)),
            dict(self.batch, log_path=str(source)),
            dict(self.batch, results=[{'source_file': str(source)}]),
        ]
        for batch in batches:
            with self.subTest(protected=list(batch)):
                os.link(source, self.target)
                try:
                    with self.assertRaisesRegex(ValueError, '冲突'):
                        _check_target(self.target, batch, True)
                    self.assertEqual(source.read_bytes(), b'original contents')
                    self.assertTrue(self.target.samefile(source))
                finally:
                    self.target.unlink()
        for key in ('summary_total_path', 'log_path'):
            with self.subTest(same_path=key), self.assertRaisesRegex(ValueError, '冲突'):
                _check_target(self.target, dict(self.batch, **{key: str(self.target)}), True)

    def test_implicit_report_directory_must_stay_directly_under_output(self):
        outside = self.root / 'extra' / 'report' / self.target.name
        with self.assertRaisesRegex(ValueError, '直接位于批次输出'):
            _check_target(outside, self.batch, False)
        _check_target(outside, self.batch, True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
