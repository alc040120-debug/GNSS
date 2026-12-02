"""日志模块的小规模独立测试；不运行监测数据集。"""

import contextlib
import io
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from logging_utils import batch_logger


class BatchLoggerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='gnss_logging_')
        self.directory = Path(self.temporary.name).resolve()

    def tearDown(self):
        self.temporary.cleanup()

    def test_01_levels_unicode_and_console_match(self):
        stream = io.StringIO()
        with batch_logger(self.directory / 'log', stream=stream) as (logger, path):
            logger.debug('不应输出')
            logger.info('开始批量处理')
            logger.warning('发现空缺值')
            logger.error('文件格式损坏')
        content = path.read_text(encoding='utf-8')
        self.assertEqual(content, stream.getvalue())
        self.assertNotIn('不应输出', content)
        for level, message in [('INFO', '开始批量处理'), ('WARNING', '发现空缺值'),
                               ('ERROR', '文件格式损坏')]:
            self.assertIn(f'[{level}] {message}', content)
        self.assertRegex(content, r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[INFO\]')
        self.assertEqual(path.parent, self.directory / 'log')
        self.assertTrue(path.name.startswith('gnss_'))

    def test_02_repeated_runs_are_isolated(self):
        stream = io.StringIO()
        with batch_logger(self.directory, stream) as (first, first_path):
            first.info('first run')
        with batch_logger(self.directory, stream) as (second, second_path):
            second.warning('second run')
        self.assertIsNot(first, second)
        self.assertNotEqual(first_path, second_path)
        self.assertEqual(first.handlers, [])
        self.assertEqual(second.handlers, [])
        self.assertEqual(stream.getvalue().count('first run'), 1)
        self.assertEqual(stream.getvalue().count('second run'), 1)
        self.assertNotIn('second run', first_path.read_text(encoding='utf-8'))
        self.assertNotIn('first run', second_path.read_text(encoding='utf-8'))
        self.assertFalse(stream.closed)

    def test_03_stdout_is_resolved_for_each_run(self):
        first_stream, second_stream = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(first_stream):
            with batch_logger(self.directory) as (logger, _):
                logger.info('第一控制台')
        with contextlib.redirect_stdout(second_stream):
            with batch_logger(self.directory) as (logger, _):
                logger.info('第二控制台')
        self.assertIn('第一控制台', first_stream.getvalue())
        self.assertNotIn('第二控制台', first_stream.getvalue())
        self.assertIn('第二控制台', second_stream.getvalue())
        self.assertNotIn('第一控制台', second_stream.getvalue())

    def test_04_exception_closes_handlers_and_preserves_caller_error(self):
        stream = io.StringIO()
        with self.assertRaisesRegex(ValueError, 'pipeline failure'):
            with batch_logger(self.directory, stream) as (logger, path):
                handlers = tuple(logger.handlers)
                file_stream = handlers[0].stream
                logger.error('处理中断')
                raise ValueError('pipeline failure')
        self.assertEqual(logger.handlers, [])
        self.assertTrue(file_stream.closed)
        self.assertFalse(stream.closed)
        moved = path.with_suffix('.moved.log')
        path.rename(moved)
        self.assertIn('处理中断', moved.read_text(encoding='utf-8'))

    def test_05_existing_filename_is_never_overwritten(self):
        with patch('logging_utils.datetime') as clock, patch('logging_utils.uuid4') as identifier:
            clock.now.return_value.strftime.return_value = 'fixed_time'
            identifier.return_value.hex = 'fixed_identifier'
            with batch_logger(self.directory, io.StringIO()) as (logger, path):
                logger.info('原始日志')
            previous = path.read_bytes()
            with self.assertRaises(FileExistsError):
                with batch_logger(self.directory, io.StringIO()):
                    self.fail('不能打开已有的日志文件')
        self.assertEqual(path.read_bytes(), previous)

    def test_06_creation_failure_is_visible(self):
        blocked = self.directory / 'not_a_directory'
        blocked.write_text('existing content', encoding='utf-8')
        with self.assertRaises(OSError):
            with batch_logger(blocked):
                self.fail('创建失败必须在进入上下文前抛出异常')
        self.assertEqual(blocked.read_text(encoding='utf-8'), 'existing content')

    def test_07_root_logger_is_unchanged_and_no_propagation(self):
        root = logging.getLogger()
        handlers, level = tuple(root.handlers), root.level
        root_stream = io.StringIO()
        capture = logging.StreamHandler(root_stream)
        root.addHandler(capture)
        try:
            expected_handlers = tuple(root.handlers)
            with batch_logger(self.directory, io.StringIO()) as (logger, _):
                logger.error('只属于本次运行')
                self.assertFalse(logger.propagate)
                self.assertEqual(tuple(root.handlers), expected_handlers)
                self.assertEqual(root.level, level)
            self.assertEqual(root_stream.getvalue(), '')
        finally:
            root.removeHandler(capture)
            capture.close()
        self.assertEqual(tuple(root.handlers), handlers)
        self.assertEqual(root.level, level)


if __name__ == '__main__':
    unittest.main(verbosity=2)
