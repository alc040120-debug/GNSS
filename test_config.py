"""集中配置的集成回归；python -m unittest test_config -v。"""

import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from PIL import Image

import config
from alarm import detect_alarms, validate_thresholds
from coord_transform import transform_displacements
from displacement_filter import kalman_filter, moving_average
from main import main as cli_main, run_batch, run_pipeline
from plot_draw import plot_displacements
from stats_calc import calculate_statistics
from test_case import displacement_frame, observation_frame, tiny_plot_displacements


BASE_DIR = Path(__file__).resolve().parent


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='gnss_config_tests_')
        self.directory = Path(self.temporary.name).resolve()
        self.frame = observation_frame(24)
        steps = np.arange(len(self.frame), dtype=float)
        self.frame['y'] = steps / 1000.0
        self.frame['z'] = steps / 2000.0
        self.frame['x'] -= steps / 4000.0
        self.source = self.directory / 'station.csv'
        self.frame.to_csv(self.source, index=False, encoding='utf-8-sig')

    def tearDown(self):
        self.temporary.cleanup()

    def test_01_imported_public_functions_read_updated_configuration(self):
        """函数导入后改配置，滑动平均、卡尔曼、预警和分段立即生效，显式参数仍优先。"""
        data = displacement_frame()
        data['x'] = 6378137.0 + data['up_mm'] / 1000.0
        data['y'] = data['east_mm'] / 1000.0
        data['z'] = data['north_mm'] / 1000.0
        with patch.multiple(config, FILTER_WINDOW=2, KALMAN_PROCESS_NOISE=0.35,
                            KALMAN_MEASUREMENT_NOISE=0.5, KALMAN_INITIAL_VELOCITY_VARIANCE=3.0,
                            EAST_THRESHOLD_MM=5.0, NORTH_THRESHOLD_MM=None,
                            VERTICAL_THRESHOLD_MM=None, STAT_SEGMENT='all'):
            averaged = moving_average(data)
            np.testing.assert_allclose(averaged['east_moving_average_mm'],
                                       data['east_mm'].rolling(2, min_periods=1).mean())
            explicit = moving_average(data, window_size=4)
            np.testing.assert_allclose(explicit['east_moving_average_mm'],
                                       data['east_mm'].rolling(4, min_periods=1).mean())
            pd.testing.assert_frame_equal(kalman_filter(data), kalman_filter(
                data, process_noise=0.35, measurement_noise=0.5, initial_velocity_variance=3.0))
            self.assertEqual(validate_thresholds(), {'east': 5.0, 'north': None, 'vertical': None})
            self.assertEqual(validate_thresholds(east_threshold=None),
                             {'east': None, 'north': None, 'vertical': None})
            self.assertEqual(set(detect_alarms(data)['direction']), {'east'})
            self.assertEqual(len(calculate_statistics(data)), 3)
            self.assertGreater(len(calculate_statistics(data, segment='1D')), 3)

    def test_02_pipeline_configuration_and_explicit_overrides(self):
        """流水线配置进入真实滤波结果及参数记录；明确的API参数覆盖相应配置。"""
        configured = dict(FILTER_MODE='kalman', FILTER_WINDOW=3, KALMAN_PROCESS_NOISE=0.04,
                          KALMAN_MEASUREMENT_NOISE=0.75, KALMAN_INITIAL_VELOCITY_VARIANCE=2.5,
                          STAT_SEGMENT='all', SIGMA=2.8, MAX_ITERATIONS=2, ON_INVALID='drop',
                          MIN_SATELLITES=8, MAX_PDOP=2.0, INPUT_ENCODING='utf-8-sig',
                          EAST_THRESHOLD_MM=0.75, NORTH_THRESHOLD_MM=None, VERTICAL_THRESHOLD_MM=None)
        with patch.multiple(config, **configured), patch('main.plot_displacements', side_effect=tiny_plot_displacements):
            default = run_pipeline([self.source], self.directory / 'configured')
            overridden = run_pipeline([self.source], self.directory / 'overridden',
                                      filter_mode='moving_average', filter_window=2,
                                      kalman_process_noise=0.02, kalman_measurement_noise=1.5,
                                      kalman_initial_velocity_variance=4.0, east_threshold=None,
                                      sigma=3.5, max_iterations=1, segment='1D',
                                      min_satellites=None, max_pdop=None, on_invalid='raise')
        first = default['parameters']
        for key, value in [('filter_mode', 'kalman'), ('filter_window', 3), ('segment', 'all'),
                           ('sigma', 2.8), ('max_iterations', 2), ('on_invalid', 'drop'),
                           ('min_satellites', 8), ('max_pdop', 2.0), ('encoding', 'utf-8-sig'),
                           ('kalman_process_noise', 0.04), ('kalman_measurement_noise', 0.75),
                           ('kalman_initial_velocity_variance', 2.5)]:
            self.assertEqual(first[key], value)
        self.assertGreater(default['alarm_count'], 0)
        self.assertEqual(set(pd.read_csv(default['selected_summary_path'])['series']), {'kalman'})
        second = overridden['parameters']
        for key, value in [('filter_mode', 'moving_average'), ('filter_window', 2), ('segment', '1D'),
                           ('sigma', 3.5), ('max_iterations', 1), ('on_invalid', 'raise'),
                           ('min_satellites', None), ('max_pdop', None), ('kalman_process_noise', 0.02),
                           ('kalman_measurement_noise', 1.5), ('kalman_initial_velocity_variance', 4.0)]:
            self.assertEqual(second[key], value)
        self.assertEqual(overridden['alarm_count'], 0)
        data = pd.read_csv(overridden['results'][0]['displacements_path'])
        np.testing.assert_allclose(data['east_filtered_mm'], data['east_mm'].rolling(2, min_periods=1).mean(),
                                   rtol=0, atol=1e-8)

    def test_03_explicit_none_disables_configured_alarms_and_reference(self):
        """None 表示关闭阈值或自动基准；不能误当成省略而被配置中的非空值替代。"""
        with patch.multiple(config, EAST_THRESHOLD_MM=0.5, NORTH_THRESHOLD_MM=0.2,
                            VERTICAL_THRESHOLD_MM=0.1, REFERENCE_XYZ=(6378137.001, 0.0, 0.0)), \
                patch('main.plot_displacements', side_effect=tiny_plot_displacements):
            configured = run_pipeline([self.source], self.directory / 'with_reference', segment='all')
            disabled = run_pipeline([self.source], self.directory / 'automatic_reference', segment='all',
                                    east_threshold=None, north_threshold=None, vertical_threshold=None,
                                    reference_xyz=None)
            direct, direct_meta = transform_displacements(self.frame, reference_xyz=None)
        self.assertEqual(configured['results'][0]['metadata']['reference_mode'], 'explicit')
        self.assertGreater(configured['alarm_count'], 0)
        self.assertEqual(disabled['results'][0]['metadata']['reference_mode'], 'first_valid')
        self.assertEqual(disabled['parameters']['alarm_thresholds_mm'],
                         {'east': None, 'north': None, 'vertical': None})
        self.assertEqual(disabled['alarm_count'], 0)
        self.assertEqual(direct_meta['reference_mode'], 'first_valid')
        np.testing.assert_allclose(direct.loc[0, ['east_mm', 'north_mm', 'settlement_mm']].astype(float), 0.0)

    def test_04_batch_uses_config_paths_and_reserves_custom_report_directory(self):
        """相对输入/输出按配置项目根解析，自定义报告目录与同名CSV安全隔离。"""
        project = self.directory / 'project'
        incoming = project / 'incoming'
        incoming.mkdir(parents=True)
        original = incoming / 'engineering_docs.csv'
        original.write_bytes(self.source.read_bytes())
        with patch.multiple(config, PROJECT_DIR=project, INPUT_DIR='incoming', OUTPUT_DIR='results',
                            REPORT_SUBDIR='engineering_docs', REPORT_FILENAME='slope_analysis.docx',
                            FILTER_MODE='moving_average', FILTER_WINDOW=2, STAT_SEGMENT='all'), \
                patch('main.plot_displacements', side_effect=tiny_plot_displacements), \
                contextlib.redirect_stdout(io.StringIO()):
            batch = run_batch()
        self.assertEqual(batch['status'], 'success')
        self.assertEqual(batch['report_status'], 'generated', batch['report_error'])
        self.assertEqual(Path(batch['input_dir']), incoming.resolve())
        self.assertEqual(Path(batch['output_dir']), (project / 'results').resolve())
        self.assertEqual(Path(batch['report_path']), project / 'results' / 'engineering_docs' / 'slope_analysis.docx')
        result = batch['results'][0]
        self.assertEqual(result['parameters']['filter_mode'], 'moving_average')
        self.assertEqual(result['parameters']['filter_window'], 2)
        self.assertTrue(Path(result['output_dir']).name.startswith('engineering_docs__'))
        self.assertTrue(Path(result['summary_path']).is_file())
        self.assertTrue(Path(batch['report_path']).is_file())
        self.assertEqual(original.read_bytes(), self.source.read_bytes())

    def test_05_cli_explicit_values_and_alarm_disable_switches_take_priority(self):
        """CLI 覆盖滤波模式、窗口和单向阈值；关闭开关显式取消配置阈值。"""
        output = self.directory / 'cli'
        with patch.multiple(config, FILTER_MODE='kalman', FILTER_WINDOW=7,
                            EAST_THRESHOLD_MM=0.5, NORTH_THRESHOLD_MM=0.5,
                            VERTICAL_THRESHOLD_MM=0.5, REFERENCE_XYZ=(6378137.001, 0.0, 0.0),
                            STAT_SEGMENT='all'), \
                patch('main.plot_displacements', side_effect=tiny_plot_displacements), \
                contextlib.redirect_stdout(io.StringIO()):
            code = cli_main([str(self.source), '--output', str(output), '--filter-mode', 'moving_average',
                             '--filter-window', '2', '--disable-east-alarm', '--north-threshold', '1.75',
                             '--disable-vertical-alarm', '--auto-reference'])
            legacy = self.directory / 'legacy'
            legacy_code = cli_main([str(self.source), '--output', str(legacy), '--disable-filter',
                                    '--disable-east-alarm', '--disable-north-alarm', '--disable-vertical-alarm'])
        self.assertEqual(code, 0)
        batch = json.loads((output / 'batch_report.json').read_text(encoding='utf-8'))
        parameters = batch['results'][0]['parameters']
        self.assertEqual(parameters['filter_mode'], 'moving_average')
        self.assertEqual(parameters['filter_window'], 2)
        self.assertEqual(batch['results'][0]['results'][0]['metadata']['reference_mode'], 'first_valid')
        self.assertEqual(parameters['alarm_thresholds_mm'], {'east': None, 'north': 1.75, 'vertical': None})
        self.assertEqual(set(pd.read_csv(batch['results'][0]['alarm_log_path'])['direction']), {'north'})
        self.assertEqual(legacy_code, 0)
        legacy_batch = json.loads((legacy / 'batch_report.json').read_text(encoding='utf-8'))
        self.assertEqual(legacy_batch['results'][0]['parameters']['filter_mode'], 'none')
        self.assertEqual(legacy_batch['results'][0]['results'][0]['metadata']['reference_mode'], 'explicit')
        self.assertEqual(legacy_batch['results'][0]['alarm_count'], 0)

    def test_06_invalid_configuration_is_rejected_before_output_creation(self):
        """非法窗口、图尺寸/DPI和报告路径在任何批次输出创建之前拒绝。"""
        cases = [('FILTER_WINDOW', 0), ('FILTER_WINDOW', 1.5), ('PLOT_FIGSIZE', (0, 4)),
                 ('PLOT_FIGSIZE', (float('inf'), 4)), ('PLOT_FIGSIZE', (4,)),
                 ('PLOT_FIGSIZE', (0.001, 4)), ('PLOT_FIGSIZE', (4, 0.001)),
                 ('PLOT_DPI', 0), ('PLOT_DPI', float('nan')),
                 ('REPORT_SUBDIR', '../escape'), ('REPORT_SUBDIR', 'nested/reports'),
                 ('REPORT_SUBDIR', '.'), ('REPORT_FILENAME', '../escape.docx'), ('REPORT_FILENAME', '')]
        for index, (field, value) in enumerate(cases):
            with self.subTest(field=field, value=value), patch.object(config, field, value):
                output = self.directory / f'invalid_{index}'
                with self.assertRaises(ValueError):
                    run_batch([self.source], output)
                self.assertFalse(output.exists())

    def test_07_real_plot_pixels_follow_dynamic_size_and_dpi(self):
        """真实 PNG 像素符合配置中的英寸尺寸×DPI，已导入绘图函数无需重新加载。"""
        data = kalman_filter(moving_average(displacement_frame()))
        with patch.multiple(config, PLOT_FIGSIZE=(8.0, 2.5), PLOT_DPI=80):
            paths = plot_displacements(data, self.directory / 'actual_images', filter_mode='kalman')
        self.assertEqual(len(paths), 3)
        for path in paths:
            with Image.open(path) as image:
                self.assertEqual(image.size, (640, 200))
                self.assertEqual(image.format, 'PNG')

    def test_08_modified_config_is_loaded_by_new_cli_from_other_working_directory(self):
        """隔离副本修改配置后，新解释器从其他cwd运行；显式CLI相对路径仍按cwd解析。"""
        project = self.directory / 'copied_project'
        project.mkdir()
        production = ['main.py', 'config.py', 'data_clean.py', 'coord_transform.py', 'displacement_filter.py',
                      'alarm.py', 'stats_calc.py', 'plot_draw.py', 'report_generator.py',
                      'batch_summary.py', 'logging_utils.py', 'FILTER_COMPARISON.txt']
        original_config = (BASE_DIR / 'config.py').read_bytes()
        for name in production:
            shutil.copy2(BASE_DIR / name, project / name)
        amendments = {'INPUT_DIR': 'incoming', 'OUTPUT_DIR': 'results', 'REPORT_SUBDIR': 'engineering_docs',
                      'REPORT_FILENAME': 'site_report.docx', 'FILTER_MODE': 'moving_average', 'FILTER_WINDOW': 2,
                      'STAT_SEGMENT': 'all', 'EAST_THRESHOLD_MM': 0.25, 'NORTH_THRESHOLD_MM': None,
                      'VERTICAL_THRESHOLD_MM': None, 'PLOT_FIGSIZE': (8.0, 2.5), 'PLOT_DPI': 50}
        with (project / 'config.py').open('a', encoding='utf-8') as handle:
            handle.write('\n# 此隔离项目专用于测试，不修改用户项目配置。\n')
            for name, value in amendments.items():
                handle.write(f'{name} = {value!r}\n')
        incoming = project / 'incoming'
        incoming.mkdir()
        (incoming / 'configured_station.csv').write_bytes(self.source.read_bytes())
        caller = self.directory / 'caller'
        caller.mkdir()
        (caller / 'caller.csv').write_bytes(self.source.read_bytes())
        for explicit in [False, True]:
            with self.subTest(explicit=explicit):
                arguments = (['caller.csv', '--output', 'cli_results', '--filter-mode', 'kalman',
                              '--filter-window', '4', '--disable-east-alarm'] if explicit else [])
                completed = subprocess.run([sys.executable, '-X', 'utf8', str(project / 'main.py'), *arguments],
                                           cwd=caller, capture_output=True, timeout=90)
                message = (completed.stdout + completed.stderr).decode('utf-8', errors='replace')
                self.assertEqual(completed.returncode, 0, message)
                output = caller / 'cli_results' if explicit else project / 'results'
                batch = json.loads((output / 'batch_report.json').read_text(encoding='utf-8'))
                self.assertEqual(batch['report_status'], 'generated', batch['report_error'])
                self.assertEqual(Path(batch['report_path']), output / 'engineering_docs' / 'site_report.docx')
                item = batch['results'][0]
                self.assertEqual(Path(item['source_file']).name, 'caller.csv' if explicit else 'configured_station.csv')
                self.assertEqual(item['parameters']['filter_mode'], 'kalman' if explicit else 'moving_average')
                self.assertEqual(item['parameters']['filter_window'], 4 if explicit else 2)
                self.assertEqual(item['parameters']['alarm_thresholds_mm']['east'], None if explicit else 0.25)
                with Image.open(item['results'][0]['plots'][0]) as image:
                    self.assertEqual(image.size, (400, 125))
        self.assertEqual((BASE_DIR / 'config.py').read_bytes(), original_config)
        self.assertFalse((caller / 'results').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)