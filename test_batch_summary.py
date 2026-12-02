"""批次总表的小规模回归，运行 python -m unittest test_batch_summary -v。"""

import copy
import csv
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from batch_summary import SUMMARY_FIELDS, build_failure_row, build_success_row, write_summary_total


class BatchSummaryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='gnss_summary_tests_')
        self.directory = Path(self.temporary.name).resolve()
        self.source = self.directory / '道路边坡,一号.csv'
        self.summary = self.directory / 'summary.csv'
        # 三个样本手算：东向 [-2, 0, 2]，北向 [-1, 3, 1]，沉降 [0, -6, 0]。
        self.records = [
            dict(source_file=self.source.name, segment='overall', direction=axis,
                 count=3, std_mm=std, max_abs_mm=maximum)
            for axis, std, maximum in [('east', 2, 2), ('north', 2, 3),
                                       ('settlement', math.sqrt(12), 6)]
        ]
        self.result = {
            'source_file': str(self.source), 'summary_path': str(self.summary),
            'parameters': {'filter_mode': 'kalman'}, 'alarm_count': 3,
            'results': [{'source_file': str(self.source), 'raw_count': 5, 'cleaned_count': 3,
                         'alarm_count': 3, 'alarm_point_count': 2}],
        }
        self.write_statistics()

    def tearDown(self):
        self.temporary.cleanup()

    def write_statistics(self, records=None, fields=None):
        with self.summary.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields or list(self.records[0]))
            writer.writeheader()
            writer.writerows(self.records if records is None else records)

    def test_01_hand_calculated_original_overall_and_alarm_counts(self):
        # 日分段不应混入全时段汇总；正式模式为卡尔曼仍保持原始统计口径。
        day = {**self.records[0], 'segment': '1D', 'max_abs_mm': 999}
        self.write_statistics([day, *self.records])
        row = build_success_row(self.result)
        self.assertEqual(tuple(row), SUMMARY_FIELDS)
        self.assertEqual(row['statistics_series'], 'original')
        self.assertEqual(row['filter_mode'], 'kalman')
        self.assertEqual([row[f'{axis}_max_abs_mm'] for axis in ('east', 'north', 'settlement')],
                         [2.0, 3.0, 6.0])
        self.assertEqual(row['east_std_mm'], 2.0)
        self.assertEqual(row['north_std_mm'], 2.0)
        self.assertAlmostEqual(row['settlement_std_mm'], math.sqrt(12))
        self.assertEqual((row['raw_count'], row['cleaned_count'], row['alarm_count'],
                          row['alarm_point_count']), (5, 3, 3, 2))

    def test_02_single_sample_std_is_empty(self):
        self.result['results'][0].update(raw_count=1, cleaned_count=1, alarm_count=0, alarm_point_count=0)
        self.result['alarm_count'] = 0
        for index, record in enumerate(self.records):
            record.update(count=1, std_mm=['', 'NaN', 'nan'][index])
        self.write_statistics()
        row = build_success_row(self.result)
        self.assertEqual([row[f'{axis}_std_mm'] for axis in ('east', 'north', 'settlement')], ['', '', ''])
        output = write_summary_total(self.directory / 'single.csv', [row])
        with output.open(encoding='utf-8-sig', newline='') as stream:
            written = next(csv.DictReader(stream))
        self.assertEqual(written['east_std_mm'], '')
        self.records[0]['std_mm'] = 0
        self.write_statistics()
        with self.assertRaisesRegex(ValueError, '单点'):
            build_success_row(self.result)

    def test_03_reject_nonfinite_negative_and_missing_metrics(self):
        for field, value in [('max_abs_mm', 'inf'), ('max_abs_mm', 'nan'),
                             ('max_abs_mm', -1), ('std_mm', 'inf'), ('std_mm', 'nan'),
                             ('std_mm', ''), ('std_mm', -0.1), ('std_mm', 'broken')]:
            with self.subTest(field=field, value=value):
                records = copy.deepcopy(self.records)
                records[0][field] = value
                self.write_statistics(records)
                with self.assertRaises(ValueError):
                    build_success_row(self.result)

    def test_04_reject_duplicate_missing_or_wrong_overall(self):
        bad_inputs = [self.records[:2], [*self.records, self.records[0]],
                      [{**self.records[0], 'direction': 'up'}, *self.records[1:]],
                      [{**self.records[0], 'source_file': 'another.csv'}, *self.records[1:]],
                      [{**self.records[0], 'count': 2}, *self.records[1:]],
                      [{**self.records[0], 'count': '3.5'}, *self.records[1:]]]
        for records in bad_inputs:
            with self.subTest(records=records):
                self.write_statistics(records)
                with self.assertRaises(ValueError):
                    build_success_row(self.result)

    def test_05_reject_malformed_header_and_incomplete_record(self):
        for text in ['source_file,segment,direction\nx,overall,east\n',
                     'source_file,segment,direction,count,std_mm,max_abs_mm,std_mm\n',
                     'source_file,segment,direction,count,std_mm,max_abs_mm\nx,overall,east,3\n']:
            self.summary.write_text(text, encoding='utf-8-sig')
            with self.subTest(text=text), self.assertRaises(ValueError):
                build_success_row(self.result)

    def test_06_failed_file_has_blank_metrics_and_original_error(self):
        error = {'source_file': str(self.source), 'error_type': 'ValueError',
                 'message': '非法坐标，记录第 2 行\n请核查'}
        row = build_failure_row(error, 'moving_average')
        self.assertEqual(row['status'], 'failed')
        self.assertEqual(row['error'], error['message'])
        self.assertTrue(all(row[field] == '' for field in SUMMARY_FIELDS[5:15]))
        target = write_summary_total(self.directory / 'fail.csv', [row])
        with target.open(encoding='utf-8-sig', newline='') as stream:
            saved = next(csv.DictReader(stream))
        self.assertEqual(saved, row)

    def test_07_bom_fixed_precision_and_distinct_same_named_paths(self):
        first = build_success_row(self.result)
        other_source = self.directory / '不同测点' / self.source.name
        second = build_failure_row({'source_file': str(other_source), 'error_type': 'OSError',
                                    'message': '输入不可读'}, 'none')
        target = write_summary_total(self.directory / 'summary_total.csv', [first, second])
        self.assertTrue(target.read_bytes().startswith(b'\xef\xbb\xbf'))
        with target.open(encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream)
            saved = list(reader)
            self.assertEqual(reader.fieldnames, list(SUMMARY_FIELDS))
        self.assertEqual(saved[0]['file_name'], saved[1]['file_name'])
        self.assertNotEqual(saved[0]['source_file'], saved[1]['source_file'])
        self.assertTrue(all(Path(row['source_file']).is_absolute() for row in saved))
        self.assertEqual(saved[0]['east_max_abs_mm'], '2.000000000')
        self.assertEqual(saved[0]['settlement_std_mm'], '3.464101615')

    def test_08_empty_batch_writes_header(self):
        target = write_summary_total(self.directory / 'nested' / 'empty.csv', [])
        with target.open(encoding='utf-8-sig', newline='') as stream:
            self.assertEqual(list(csv.reader(stream)), [list(SUMMARY_FIELDS)])

    def test_09_reject_invalid_result_structure_and_alarm_counts(self):
        for change in [{'cleaned_count': 6}, {'alarm_count': -1}, {'raw_count': True},
                       {'alarm_point_count': 4}, {'alarm_point_count': 0}]:
            with self.subTest(change=change):
                result = copy.deepcopy(self.result)
                result['results'][0].update(change)
                with self.assertRaises(ValueError):
                    build_success_row(result)
        for result in [{}, {**self.result, 'results': []},
                       {**self.result, 'results': self.result['results'] * 2}]:
            with self.subTest(result=result), self.assertRaises(ValueError):
                build_success_row(result)

    def test_10_atomic_write_failure_preserves_previous_summary(self):
        target = self.directory / 'summary_total.csv'
        target.write_bytes(b'previous complete summary')
        before = set(self.directory.iterdir())
        with patch('batch_summary.os.replace', side_effect=OSError('disk failure')):
            with self.assertRaises(OSError):
                write_summary_total(target, [build_success_row(self.result)])
        self.assertEqual(target.read_bytes(), b'previous complete summary')
        self.assertEqual(set(self.directory.iterdir()), before)
        bad_row = build_success_row(self.result)
        bad_row['east_std_mm'] = float('inf')
        with self.assertRaises(ValueError):
            write_summary_total(target, [bad_row])
        self.assertEqual(target.read_bytes(), b'previous complete summary')


if __name__ == '__main__':
    unittest.main(verbosity=2)
