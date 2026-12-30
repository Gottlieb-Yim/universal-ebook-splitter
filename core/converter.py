"""Output format selection and conversion through Calibre."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import calibre
from .models import CalibreError, EbookSplitterError

CONVERTIBLE_TARGETS = {"epub", "azw3", "mobi", "pdf", "docx", "txt"}
TARGET_ALIASES = {"htmlz": None, "azw": None, "html": None, "htm": None}


class UnsupportedOutputFormat(EbookSplitterError):
    code = "UNSUPPORTED_OUTPUT_FORMAT"


def choose_target_format(source_format: str, requested: Optional[str], cfg: Dict[str, Any]) -> Tuple[str, List[str]]:
    """Return (target, notes).  Raises UnsupportedOutputFormat with a clear reason."""
    fmt_cfg = cfg.get("formats", {})
    notes: List[str] = []
    if requested:
        t = requested.strip().lower().lstrip(".")
        if t in TARGET_ALIASES:
            if t == "azw":
                raise UnsupportedOutputFormat(
                    "不支持直接输出旧式 AZW。请使用 --format azw3（或 mobi）。", code="UNSUPPORTED_OUTPUT_FORMAT"
                )
            raise UnsupportedOutputFormat(
                f"不支持输出格式 {t}。当前可转换目标：{', '.join(sorted(fmt_cfg.get('convertible_targets', CONVERTIBLE_TARGETS)))}",
                code="UNSUPPORTED_OUTPUT_FORMAT",
            )
        allowed = set(fmt_cfg.get("convertible_targets", CONVERTIBLE_TARGETS)) | {"epub"}
        if t not in allowed:
            raise UnsupportedOutputFormat(
                f"不支持输出格式 {t}。当前可转换目标：{', '.join(sorted(allowed))}",
                code="UNSUPPORTED_OUTPUT_FORMAT",
            )
        target = t
    else:
        mapping = fmt_cfg.get("default_output", {})
        target = mapping.get(source_format, "epub")
        if source_format == "azw":
            notes.append("旧式 AZW 不支持作为输出容器，默认输出已映射为 AZW3。")
    return target, notes


def conversion_warnings(target: str) -> List[str]:
    if target == "txt":
        return ["TXT 输出不保留封面、目录、图片和版式，仅保留文字与元数据（尽力而为）。"]
    if target == "docx":
        return ["DOCX 输出由 Calibre 重新排版，复杂样式、脚注样式和分页可能变化。"]
    if target == "pdf":
        return ["PDF 输出为 Calibre 重排结果，不保留原 PDF 版式；当前环境若 Calibre PDF 引擎不可用会明确失败。"]
    if target in ("azw3", "mobi"):
        return []
    return []


def produce_output(
    raw_epub: Path,
    final_path: Path,
    target: str,
    cfg: Dict[str, Any],
    log_path: Optional[Path] = None,
) -> Path:
    """Create the final book file from the split working EPUB.

    The final path must not already exist; existing files are never overwritten.
    """
    raw_epub = Path(raw_epub)
    final_path = Path(final_path)
    if final_path.exists():
        raise FileExistsError(f"拒绝覆盖已有输出：{final_path}")
    final_path.parent.mkdir(parents=True, exist_ok=True)
    if target == "epub":
        shutil.copyfile(raw_epub, final_path)
        return final_path
    if target not in CONVERTIBLE_TARGETS:
        raise UnsupportedOutputFormat(f"不支持的目标格式：{target}", code="UNSUPPORTED_OUTPUT_FORMAT")
    timeout = int(cfg.get("formats", {}).get("calibre_timeout_seconds", 300))
    try:
        calibre.convert_ebook(raw_epub, final_path, target, timeout=timeout, log_path=log_path)
    except EbookSplitterError:
        # Calibre may leave a broken partial file when its PDF/Qt engine aborts
        try:
            if final_path.exists():
                final_path.unlink()
        except OSError:
            pass
        raise
    if not final_path.exists() or final_path.stat().st_size == 0:
        raise CalibreError(f"转换器未生成有效的 {target} 文件。")
    return final_path
