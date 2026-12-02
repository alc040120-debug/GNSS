"""日志、批次总表与保留名称的轻量集成回归。"""
import contextlib
import csv
import io
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import config
from main import main as cli_main, run_batch
from test_case import observation_frame, tiny_plot_displacements


class BatchFeatureTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='gnss_batch_features_')
        self.directory = Path(self.temporary.name).resolve()
        self.log_patch = patch.object(config, 'LOG_DIR', self.directory / 'log')
        self.log_patch.start()
        self.addCleanup(self.log_patch.stop)
        self.addCleanup(self.temporary.cleanup)

    def source(self, name='station.csv'):
        frame = observation_frame(12)
        steps = np.arange(12, dtype=float)
        frame['y'] = steps / 1000
        frame['z'] = steps / 2000
        frame['x'] -= steps / 4000
        path = self.directory / name
        frame.to_csv(path, index=False, encoding='utf-8-sig')
        return path

    @staticmethod
    def rows(path):
        with Path(path).open(encoding='utf-8-sig', newline='') as stream:
            return list(csv.DictReader(stream))

    def test_reserved_names_summary_metrics_and_all_log_levels(self):
        sources = [self.source(name) for name in
                   ('batch_report.json.csv', 'BATCH_ERRORS.CSV.csv', 'summary_total.csv.csv')]
        original = {path: path.read_bytes() for path in sources}
        bad = self.directory / 'zz_broken.csv'
        bad.write_text('wrong,columns\n1,2\n', encoding='utf-8')
        console = io.StringIO()
        with patch('main.plot_displacements', side_effect=tiny_plot_displacements), contextlib.redirect_stdout(console):
            batch = run_batch([*sources, bad], self.directory / 'out', filter_mode='kalman',
                              segment='all', east_threshold=5.5, north_threshold=2.1)
        self.assertEqual((batch['success_count'], batch['failed_count']), (3, 1))
        self.assertEqual(batch['summary_total_status'], 'generated')
        self.assertEqual(batch['report_status'], 'generated', batch['report_error'])
        rows = self.rows(batch['summary_total_path'])
        self.assertEqual(len(rows), 4)
        for row in rows[:3]:
            self.assertEqual(row['status'], 'success')
            self.assertEqual(row['filter_mode'], 'kalman')
            self.assertEqual(row['statistics_series'], 'original')
            self.assertAlmostEqual(float(row['east_max_abs_mm']), 11, places=6)
            self.assertAlmostEqual(float(row['east_std_mm']), math.sqrt(13), places=6)
            self.assertAlmostEqual(float(row['north_max_abs_mm']), 5.5, places=6)
            self.assertAlmostEqual(float(row['settlement_max_abs_mm']), 2.75, places=5)
            self.assertEqual(int(row['alarm_count']), 13)
            self.assertEqual(int(row['alarm_point_count']), 7)
        self.assertEqual(rows[-1]['status'], 'failed')
        self.assertEqual(rows[-1]['east_max_abs_mm'], '')
        self.assertEqual(rows[-1]['alarm_count'], '')
        self.assertTrue(rows[-1]['error'])
        for item in batch['results']:
            self.assertIn('__', Path(item['output_dir']).name)
        for path, data in original.items():
            self.assertEqual(path.read_bytes(), data)
        log = Path(batch['log_path']).read_text(encoding='utf-8')
        for level in ('INFO', 'WARNING', 'ERROR'):
            self.assertIn(level, log)
        self.assertIn('[处理 4/4]', console.getvalue())
        self.assertIn('zz_broken.csv', log)
        saved = json.loads(Path(batch['batch_report_path']).read_text(encoding='utf-8'))
        self.assertEqual(saved, batch)

    def test_empty_batch_replaces_old_total_with_header_only(self):
        output = self.directory / 'empty_output'
        output.mkdir()
        (output / 'summary_total.csv').write_text('old,content\n1,2\n', encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()):
            batch = run_batch([], output)
        self.assertEqual(batch['status'], 'empty')
        self.assertEqual(batch['summary_total_status'], 'generated')
        self.assertEqual(self.rows(batch['summary_total_path']), [])
        self.assertTrue(Path(batch['summary_total_path']).read_bytes().startswith(b'\xef\xbb\xbf'))
        self.assertIn('WARNING', Path(batch['log_path']).read_text(encoding='utf-8'))

    def test_total_hardlink_to_input_rejected_before_output_writes(self):
        source = self.source()
        original = source.read_bytes()
        output = self.directory / 'protected'
        output.mkdir()
        target = output / 'summary_total.csv'
        os.link(source, target)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
            run_batch([source], output)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(list(output.iterdir()), [target])

    def test_total_write_failure_returns_nonzero_and_preserves_file_results(self):
        source = self.source()
        output = self.directory / 'summary_io_error'
        with patch('main.plot_displacements', side_effect=tiny_plot_displacements), \
                patch('main.write_summary_total', side_effect=PermissionError('总表测试写入失败')), \
                contextlib.redirect_stdout(io.StringIO()):
            code = cli_main([str(source), '--output', str(output)])
        self.assertEqual(code, 1)
        batch = json.loads((output / 'batch_report.json').read_text(encoding='utf-8'))
        self.assertEqual(batch['status'], 'success')
        self.assertEqual(batch['summary_total_status'], 'failed')
        self.assertEqual(batch['report_status'], 'generated')
        self.assertTrue(Path(batch['results'][0]['summary_path']).is_file())
        self.assertIn('PermissionError', batch['summary_total_error'])
        self.assertIn('ERROR', Path(batch['log_path']).read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
