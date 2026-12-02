"""极端数据与整套处理稳定性回归：python -m unittest test_extreme_data -v。

绘图在批处理测试中替换为有效小 PNG；清洗、统计、三模式、告警与 DOCX 均实际执行。
真实大图与优化前后计时由 performance 下的独立基准运行覆盖。
"""

import contextlib
import csv
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zlib

from docx import Document
import numpy as np
import pandas as pd

from coord_transform import transform_displacements
from data_clean import DataValidationError, read_gnss_csv, sigma_clip
from displacement_filter import kalman_filter, moving_average
from generate_extreme_data import SEED, build_extreme_dataset, generate_extreme_data
from main import FILTER_MODES, run_batch
from stats_calc import calculate_statistics


BASE_DIR = Path(__file__).resolve().parent


def tiny_plots(data, output_dir, prefix='gnss', **_options):
    """标准库生成有效 RGB PNG；只替代图像渲染成本，真实报告仍读取并嵌入图像。"""
    def chunk(kind, payload):
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload))
    paths = []
    for direction in ['east', 'north', 'settlement']:
        color = hashlib.sha256(f'{prefix}/{direction}'.encode()).digest()[:3]
        image = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 64, 32, 8, 2, 0, 0, 0))
                 + chunk(b'IDAT', zlib.compress((b'\x00' + color * 64) * 32)) + chunk(b'IEND', b''))
        path = Path(output_dir) / f'{prefix}_{direction}.png'
        path.write_bytes(image)
        paths.append(path)
    return paths


class ExtremeDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='gnss_extreme_tests_')
        cls.directory = Path(cls.temporary.name)
        cls.inputs = cls.directory / 'inputs'
        with contextlib.redirect_stdout(io.StringIO()):
            cls.manifest = generate_extreme_data(cls.inputs)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_01_manifest_hashes_row_counts_and_injection_indices(self):
        """已保存与重新生成数据逐字节相同，文件计数、行数、摘要和注入索引完整一致。"""
        payloads, expected = build_extreme_dataset()
        self.assertEqual(expected, self.manifest)
        self.assertEqual(expected['file_count'], 10)
        self.assertEqual(expected['total_data_rows'], 18473)
        for name, metadata in expected['files'].items():
            with self.subTest(file=name):
                content = (self.inputs / name).read_bytes()
                self.assertEqual(content, payloads[name])
                self.assertEqual((BASE_DIR / 'extreme_data' / name).read_bytes(), content)
                self.assertEqual(hashlib.sha256(content).hexdigest(), metadata['sha256'])
                self.assertEqual(len(content), metadata['bytes'])
                rows = list(csv.reader(io.StringIO(content.decode('utf-8-sig'))))
                self.assertEqual(max(0, len(rows) - 1), metadata['row_count'])
                for injection in metadata['injections']:
                    indices = injection['indices_zero_based']
                    self.assertEqual(len(indices), injection['count'])
                    self.assertEqual(injection['source_rows'], [index + 2 for index in indices])
                    self.assertEqual(indices, sorted(set(indices)))
                    self.assertTrue(all(0 <= index < metadata['row_count'] for index in indices))
        self.assertEqual((BASE_DIR / 'extreme_data' / 'manifest.json').read_bytes(), payloads['manifest.json'])

    def test_02_repeat_is_reproducible_and_preserves_existing_files(self):
        """相同种子字节一致，重复调用不重写；混入用户文件或改动种子时拒绝覆盖。"""
        directory = self.directory / 'reproduction'
        with contextlib.redirect_stdout(io.StringIO()):
            repeated = generate_extreme_data(directory)
        snapshots = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in directory.iterdir()}
        console = io.StringIO()
        with contextlib.redirect_stdout(console):
            self.assertEqual(generate_extreme_data(directory), repeated)
        self.assertIn('逐字节一致', console.getvalue())
        for path in directory.iterdir():
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), snapshots[path.name])
        with self.assertRaises(ValueError):
            generate_extreme_data(directory, seed=SEED + 1)
        user_file = directory / 'user_notes.txt'
        user_file.write_text('用户原始资料不得覆盖', encoding='utf-8')
        with self.assertRaises(ValueError):
            generate_extreme_data(directory)
        self.assertEqual(user_file.read_text(encoding='utf-8'), '用户原始资料不得覆盖')
        for name, (content, timestamp) in snapshots.items():
            self.assertEqual((directory / name).read_bytes(), content)
            self.assertEqual((directory / name).stat().st_mtime_ns, timestamp)

    def test_03_heavy_injections_match_independent_synthetic_truth(self):
        """从独立真值公式和种子复算坐标，确保 30% 污染位置与注入幅度可追溯。"""
        name = '01_heavy_outliers.csv'
        metadata = self.manifest['files'][name]
        frame = pd.read_csv(self.inputs / name)
        days = np.arange(len(frame), dtype=float) / 1440.0
        noise = np.random.default_rng(SEED).normal(0.0, 0.08, (len(frame), 3))
        noise[0] = 0
        truth = np.column_stack([6378137.0 - (0.4 * days + noise[:, 2]) / 1000.0,
                                 (1.5 * days + noise[:, 0]) / 1000.0,
                                 (-0.8 * days + noise[:, 1]) / 1000.0])
        injected = set()
        for group in metadata['injections']:
            indices = group['indices_zero_based']
            self.assertTrue(injected.isdisjoint(indices))
            injected.update(indices)
            truth[indices] += group['delta_xyz_m']
        self.assertEqual(len(injected), metadata['expected']['known_outlier_count'])
        self.assertEqual(len(injected) / len(frame), metadata['expected']['outlier_fraction'])
        np.testing.assert_allclose(frame[['x', 'y', 'z']].to_numpy(), truth, rtol=0, atol=2e-9)

    def test_04_mixed_invalid_raise_drop_exact_sources(self):
        """raise 拒绝混合损坏行，drop 拒绝的 650 条与 manifest 的精确源记录完全相同。"""
        name = '02_mixed_invalid.csv'
        with self.assertRaises(DataValidationError):
            read_gnss_csv(self.inputs / name, on_invalid='raise')
        valid, rejected = read_gnss_csv(self.inputs / name, on_invalid='drop')
        expected = self.manifest['files'][name]['expected']
        self.assertEqual(len(valid), expected['validation_valid_count'])
        self.assertEqual(len(rejected), expected['validation_invalid_count'])
        self.assertEqual(rejected['source_row'].tolist(), expected['validation_invalid_source_rows'])
        self.assertTrue(np.isfinite(valid[['x', 'y', 'z', 'satellites', 'pdop']]).all().all())
        self.assertFalse(valid['time'].duplicated().any())
        self.assertTrue(rejected['reason'].str.len().gt(0).all())

    def test_05_empty_malformed_all_invalid_and_numeric_overflow(self):
        """空文件、坏行宽、全无效均可控拒绝；1e300 在字段校验之后仍须被数值防护拒绝。"""
        for name in ['05_all_invalid.csv', '06_empty.csv', '07_malformed_width.csv']:
            for policy in ['raise', 'drop']:
                with self.subTest(file=name, policy=policy), self.assertRaises(DataValidationError):
                    read_gnss_csv(self.inputs / name, on_invalid=policy)
        huge, invalid = read_gnss_csv(self.inputs / '03_extreme_magnitude.csv')
        self.assertTrue(invalid.empty)
        self.assertTrue(np.isfinite(huge[['x', 'y', 'z']]).all().all())
        with warnings.catch_warnings(), self.assertRaises(ValueError):
            warnings.simplefilter('ignore', RuntimeWarning)
            cleaned, _ = sigma_clip(huge)
            transform_displacements(cleaned)

    def test_06_outlier_accounting_does_not_assume_complete_detection(self):
        """大量粗差的检出量作为观测值，测试仅约束不丢记录、不重复归类及来源可追溯。"""
        name = '01_heavy_outliers.csv'
        data, _ = read_gnss_csv(self.inputs / name)
        for rounds in [1, 3]:
            with self.subTest(rounds=rounds):
                cleaned, outliers = sigma_clip(data, max_iterations=rounds)
                kept = set(cleaned['source_row'])
                rejected = set(outliers['source_row'])
                self.assertTrue(kept.isdisjoint(rejected))
                self.assertEqual(kept | rejected, set(data['source_row']))
                self.assertEqual(len(cleaned) + len(outliers), len(data))
                if len(outliers):
                    self.assertTrue(outliers['reason'].str.contains('粗差').all())
                pd.testing.assert_frame_equal(cleaned[data.columns].set_index('source_row'),
                                              data.set_index('source_row').loc[cleaned['source_row']])

    def test_07_sparse_and_single_epoch_have_finite_filter_outputs(self):
        """长缺测按实际时间转换与滤波，单点统计不伪造标准差/速率。"""
        for name in ['08_gaps_short.csv', '09_single_epoch.csv']:
            with self.subTest(file=name), warnings.catch_warnings():
                warnings.simplefilter('ignore', RuntimeWarning)
                data, _ = read_gnss_csv(self.inputs / name)
                cleaned, _ = sigma_clip(data)
                displacement, _ = transform_displacements(cleaned)
                filtered = kalman_filter(moving_average(displacement))
                numeric = filtered.select_dtypes(include=[np.number])
                self.assertTrue(np.isfinite(numeric).all().all())
                if name.startswith('08'):
                    expected_days = self.manifest['files'][name]['synthetic_truth']['elapsed_days']
                    np.testing.assert_allclose(displacement['east_mm'], np.array(expected_days) * 1.5,
                                               rtol=0, atol=1e-8)
                else:
                    statistics = calculate_statistics(displacement, segment='all')
                    self.assertTrue(statistics['std_mm'].isna().all())
                    self.assertTrue(statistics['rate_mm_per_day'].isna().all())

    def test_08_all_three_modes_complete_batch_and_real_word_report(self):
        """每个模式均真实处理全套数据、统计、告警并生成含图 DOCX；坏文件不影响末尾有效文件。"""
        mandatory_success = {'01_heavy_outliers.csv', '02_mixed_invalid.csv', '08_gaps_short.csv',
                             '09_single_epoch.csv', '10_valid_tail.csv'}
        mandatory_failures = {'03_extreme_magnitude.csv', '05_all_invalid.csv',
                              '06_empty.csv', '07_malformed_width.csv'}
        for mode in FILTER_MODES:
            with self.subTest(mode=mode), warnings.catch_warnings(), \
                    contextlib.redirect_stdout(io.StringIO()) as console, \
                    patch('main.plot_displacements', side_effect=tiny_plots):
                warnings.simplefilter('ignore', RuntimeWarning)
                output = self.directory / f'complete_{mode}'
                batch = run_batch(input_dir=self.inputs, output_dir=output, filter_mode=mode,
                                  **self.manifest['recommended_options'])
                self.assertEqual(batch['status'], 'partial')
                self.assertEqual(batch['report_status'], 'generated', batch['report_error'])
                self.assertEqual(batch['total_files'], 10)
                successful = {Path(item['source_file']).name: item for item in batch['results']}
                failures = {Path(item['source_file']).name: item for item in batch['errors']}
                self.assertTrue(mandatory_success.issubset(successful))
                self.assertTrue(mandatory_failures.issubset(failures))
                self.assertEqual(set(successful) | set(failures), set(self.manifest['files']))
                self.assertIn('[处理 10/10]', console.getvalue())
                self.assertEqual(successful['10_valid_tail.csv']['index'], 10)
                for name, result in successful.items():
                    detail = result['results'][0]
                    self.assertEqual(detail['raw_count'], self.manifest['files'][name]['row_count'])
                    self.assertEqual(sum(detail[key] for key in ['cleaned_count', 'invalid_count',
                                                               'quality_count', 'outlier_count']), detail['raw_count'])
                    selected = pd.read_csv(result['selected_summary_path'])
                    self.assertEqual(set(selected['series']), {'original' if mode == 'none' else mode})
                    for field in ['summary_path', 'selected_summary_path', 'filter_comparison_path',
                                  'alarm_log_path', 'processing_report_path']:
                        self.assertTrue(Path(result[field]).is_file())
                    self.assertTrue(all(Path(path).is_file() for path in detail['plots']))
                self.assertEqual(successful['02_mixed_invalid.csv']['results'][0]['invalid_count'], 650)
                self.assertEqual(len(pd.read_csv(batch['error_log_path'])), len(failures))
                document = Document(batch['report_path'])
                self.assertEqual(len(document.inline_shapes), 3 * len(successful))
                body = '\n'.join([*(paragraph.text for paragraph in document.paragraphs),
                                   *(cell.text for table in document.tables for row in table.rows for cell in row.cells)])
                for section in ['数据概况', '监测统计', '位移时序', '告警汇总', '工程分析']:
                    self.assertIn(section, body)
                self.assertIn('10_valid_tail.csv', body)
                saved = json.loads(Path(batch['batch_report_path']).read_text(encoding='utf-8'))
                self.assertEqual(saved['success_count'] + saved['failed_count'], 10)

    def test_09_raise_policy_skips_mixed_input_and_continues_valid_tail(self):
        """默认 raise 策略拒绝混合非法文件后，末尾有效数据和监测报告仍完成。"""
        with patch('main.plot_displacements', side_effect=tiny_plots), contextlib.redirect_stdout(io.StringIO()):
            batch = run_batch([self.inputs / '02_mixed_invalid.csv', self.inputs / '10_valid_tail.csv'],
                              self.directory / 'strict', segment='all', on_invalid='raise')
        self.assertEqual((batch['success_count'], batch['failed_count']), (1, 1))
        self.assertEqual(batch['status'], 'partial')
        self.assertEqual(batch['report_status'], 'generated', batch['report_error'])
        self.assertEqual(Path(batch['results'][0]['source_file']).name, '10_valid_tail.csv')


if __name__ == '__main__':
    unittest.main(verbosity=2)