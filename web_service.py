"""Web-facing adapter for the existing GNSS batch pipeline.

The calculation code remains in ``main.py``.  This module only validates uploaded
files, gives each request an isolated temporary workspace, and packages generated
artifacts for browser download.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import io
from pathlib import Path
import tempfile
import threading
import zipfile

import config
from main import run_batch


MAX_UPLOAD_FILES = 20
MAX_TOTAL_UPLOAD_BYTES = 30 * 1024 * 1024
_PROCESS_LOCK = threading.Lock()


class WebInputError(ValueError):
    """An upload cannot be processed safely by the web interface."""


def _safe_upload_name(name: str) -> str:
    """Return a basename that is safe to place below a temporary directory."""
    normalized = str(name).replace("\\", "/")
    basename = Path(normalized).name.strip()
    if not basename or basename in {".", ".."}:
        raise WebInputError("上传文件必须有有效的文件名。")
    if Path(basename).suffix.casefold() != ".csv":
        raise WebInputError(f"{basename} 不是 CSV 文件。")
    return basename[:180]


def validate_uploads(uploaded_files: Sequence[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """Validate count, total size, type, and filenames before creating files."""
    if not uploaded_files:
        raise WebInputError("请至少上传一个 CSV 文件。")
    if len(uploaded_files) > MAX_UPLOAD_FILES:
        raise WebInputError(f"一次最多处理 {MAX_UPLOAD_FILES} 个 CSV 文件。")

    validated: list[tuple[str, bytes]] = []
    total_size = 0
    for name, content in uploaded_files:
        if not isinstance(content, bytes):
            raise WebInputError("上传内容格式无效，请重新选择文件。")
        total_size += len(content)
        validated.append((_safe_upload_name(name), content))
    if total_size > MAX_TOTAL_UPLOAD_BYTES:
        limit_mb = MAX_TOTAL_UPLOAD_BYTES // (1024 * 1024)
        raise WebInputError(f"本次上传总大小不能超过 {limit_mb} MB。")
    return validated


def _read_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _build_zip(output_files: Mapping[str, bytes], log_files: Mapping[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in output_files.items():
            archive.writestr(f"results/{name}", content)
        for name, content in log_files.items():
            archive.writestr(f"logs/{name}", content)
    return stream.getvalue()


def run_web_batch(
    uploaded_files: Sequence[tuple[str, bytes]],
    options: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Run one isolated web request and retain only downloadable in-memory data."""
    validated = validate_uploads(uploaded_files)
    pipeline_options = dict(options or {})

    with tempfile.TemporaryDirectory(prefix="gnss-web-") as temporary:
        workspace = Path(temporary)
        input_root = workspace / "input"
        output_root = workspace / "output"
        log_root = workspace / "log"
        input_paths: list[Path] = []

        # A separate child directory prevents duplicate uploaded names from
        # overwriting each other while retaining their original basenames.
        for index, (name, content) in enumerate(validated, start=1):
            destination = input_root / str(index) / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
            input_paths.append(destination)

        # The legacy pipeline reads LOG_DIR from module configuration and
        # Matplotlib also has process-global state.  Serialize runs so concurrent
        # sessions cannot exchange paths, logs, or plotting state.
        with _PROCESS_LOCK:
            previous_log_dir = config.LOG_DIR
            config.LOG_DIR = log_root
            try:
                report = run_batch(
                    input_files=input_paths,
                    output_dir=output_root,
                    **pipeline_options,
                )
            finally:
                config.LOG_DIR = previous_log_dir

        output_files = _read_tree(output_root)
        log_files = _read_tree(log_root)
        document_name = next(
            (name for name in output_files if name.casefold().endswith(".docx")), None
        )
        summary_name = "summary_total.csv" if "summary_total.csv" in output_files else None
        plot_files = {
            name: content
            for name, content in output_files.items()
            if name.casefold().endswith(".png")
        }

        return {
            "report": report,
            "archive": _build_zip(output_files, log_files),
            "summary_name": summary_name,
            "summary": output_files.get(summary_name) if summary_name else None,
            "document_name": document_name,
            "document": output_files.get(document_name) if document_name else None,
            "plots": plot_files,
            "file_manifest": sorted(output_files),
        }
