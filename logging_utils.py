"""批处理专用日志上下文：独立文件、控制台同步及确定性的句柄回收。"""

from contextlib import contextmanager
from datetime import datetime
import logging
from pathlib import Path
import sys
from typing import Iterator, TextIO
from uuid import uuid4


@contextmanager
def batch_logger(log_dir: str | Path, stream: TextIO | None = None) -> Iterator[tuple[logging.Logger, Path]]:
    """为一次运行建立日志，返回 ``(logger, log_path)``，退出时关闭全部句柄。

    目录创建、文件排他创建等错误直接向调用方抛出。默认控制台在进入上下文时
    读取 sys.stdout，因此 redirect_stdout 和命令行重定向均能捕获日志。
    """
    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    identifier = uuid4().hex
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    log_path = directory / f'gnss_{stamp}_{identifier}.log'
    # 每次使用独立 Logger，避免 getLogger 注册表持续增长或重复追加 handler。
    logger = logging.Logger(f'gnss.batch.{identifier}', level=logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter('%(asctime)s [%(levelname)s] %(message)s',
                                  datefmt='%Y-%m-%d %H:%M:%S')
    try:
        # x 模式拒绝同名文件（包括已有链接），不会截断上次运行的日志。
        file_handler = logging.FileHandler(log_path, mode='x', encoding='utf-8')
        logger.addHandler(file_handler)
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        console_handler = logging.StreamHandler(sys.stdout if stream is None else stream)
        logger.addHandler(console_handler)
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(formatter)
        yield logger, log_path
    finally:
        # 含异常退出路径；释放 Windows 文件句柄，允许立即移动/读取运行日志。
        for handler in tuple(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
