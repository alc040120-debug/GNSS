"""报告流式聚合的独立回归：乱序、多向同历元及损坏日志。"""
import csv
from pathlib import Path
import tempfile
import unittest

from report_generator import _alarm_summary, _statistics


class OptimizedReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'events.csv'

    def write(self, rows):
        with self.path.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['direction', 'time', 'threshold_mm', 'exceedance_mm', 'displacement_mm'])
            writer.writerows(rows)

    def test_streamed_alarm_summary_unsorted_and_shared_epochs(self):
        """流式汇总在乱序日志中保留最早/最晚、最大超限与去重历元。"""
        self.write([
            ['east', '2026-01-03', 5, 4, -9],
            ['north', '2026-01-01', 3, 6, 9],
            ['east', '2026-01-01', 5, 1, 6],
            ['vertical', '2026-01-03', 2, 8, -10],
            ['north', '2026-01-02', 3, 2, -5],
        ])
        actual = _alarm_summary(self.path)
        self.assertEqual((actual['count'], actual['epoch_count'], actual['maximum']), (5, 3, 8))
        self.assertEqual(actual['directions']['east'], {
            'count': 2, 'first': '2026-01-01', 'last': '2026-01-03', 'maximum': 4})
        self.assertEqual(actual['directions']['north']['maximum'], 6)
        self.assertEqual(actual['directions']['vertical']['count'], 1)

    def test_streamed_empty_alarm_summary(self):
        """仅表头日志输出零事件和空极值，不残留其他批次计数。"""
        self.write([])
        actual = _alarm_summary(self.path)
        self.assertEqual((actual['count'], actual['epoch_count'], actual['maximum']), (0, 0, None))
        for summary in actual['directions'].values():
            self.assertEqual(summary, {'count': 0, 'first': None, 'last': None, 'maximum': None})

    def test_streamed_alarm_rejects_late_corruption(self):
        """即使已扫描合法前缀，仍拒绝坏宽度、未知方向和非有限数值。"""
        good = ['east', '2026-01-01', 5, 1, 6]
        for bad in [good[:-1], good + ['extra'], ['bad', *good[1:]],
                    ['east', '2026-01-02', 5, 'nan', 6],
                    ['east', '2026-01-02', 'inf', 1, 6]]:
            with self.subTest(bad=bad):
                self.write([good, bad])
                with self.assertRaises(ValueError):
                    _alarm_summary(self.path)

    def test_statistics_checks_rows_after_overall(self):
        """只保留 overall 的优化不能跳过后续分段的字段宽度检查。"""
        fields = ['segment', 'direction', 'start_time', 'end_time', 'count',
                  'mean_mm', 'std_mm', 'max_abs_mm', 'rate_mm_per_day']
        with self.path.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(fields)
            for direction in ('east', 'north', 'settlement'):
                writer.writerow(['overall', direction, '2026-01-01', '2026-01-02', 2, 1, 1, 2, 1])
            writer.writerow(['2026-01-01', 'east'])
        with self.assertRaises(ValueError):
            _statistics(self.path)


if __name__ == '__main__':
    unittest.main()
