"""Input normalisation: every supported format becomes a working EPUB.

EPUB is used directly.  AZW3/MOBI/AZW/PDF/DOCX/HTML are decoded by Calibre.
TXT has a deterministic stdlib normaliser so chapter/book headings survive.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core import calibre
from core.epub_package import build_epub
from core.models import (
    BookMetadata,
    CorruptFileError,
    DRMProtectedError,
    EbookSplitterError,
    TocNode,
    UnsupportedFormatError,
)
from core.utils import normalize_ws

from .detector import BOOK_RE, CHAPTER_RE, CN_BOOK_RE, CN_CHAPTER_RE, CN_PART_RE, PART_RE

SUPPORTED_INPUTS = {"epub", "azw3", "mobi", "azw", "pdf", "docx", "html", "htm", "txt"}
CALIBRE_NORMALISED = {"azw3", "mobi", "azw", "pdf", "docx", "html", "htm"}

LIMITATIONS = {
    "azw3": ["AZW3 由 Calibre 解码为工作用 EPUB 后再做真实拆分，成品按目标格式重新封装；转换可能规范化 CSS/字体。"],
    "mobi": ["MOBI 为旧式 Kindle 格式，由 Calibre 解码为工作用 EPUB 后再拆分；KF8 特性可能被规范化。"],
    "azw": ["AZW 由 Calibre 解码为工作用 EPUB 后再拆分；Calibre 不支持写回旧式 AZW，默认输出 AZW3；DRM 文件会被拒绝。"],
    "pdf": ["PDF 经 Calibre 重排为 EPUB 后拆分，复杂版式、分栏、页眉页脚与精确分页不会保留；扫描版 PDF（无文本层）可能无法拆分。"],
    "docx": ["DOCX 经 Calibre 结构化转换为工作用 EPUB 后拆分；复杂分页、文本框和精确版式可能被重排。"],
    "html": ["HTML 经 Calibre 规范化并补全为 EPUB 后拆分；外部资源若不在本地将无法保留。"],
    "htm": ["HTML 经 Calibre 规范化并补全为 EPUB 后拆分；外部资源若不在本地将无法保留。"],
}
DEFAULT_NORMALIZATION = {
    "azw3": "calibre_decode_to_epub", "mobi": "calibre_decode_to_epub", "azw": "calibre_decode_to_epub",
    "pdf": "calibre_reflow_to_epub", "docx": "calibre_structure_to_epub", "html": "calibre_normalize_to_epub",
    "htm": "calibre_normalize_to_epub", "txt": "native_txt_to_epub", "epub": "native",
}


@dataclass
class NormalizedSource:
    working_epub: Path
    input_format: str
    normalization: str
    limitations: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# TXT normaliser
# --------------------------------------------------------------------------- #
_TXT_HEADING_EXTRA = re.compile(
    r"^\s*(?:prologue|epilogue|preface|introduction|foreword|afterword|appendix|"
    r"acknowledg(?:e)?ments?|also\s+by|about\s+the\s+author|序言|序章|前言|后记|尾声|楔子|附录|引言)\b.{0,50}$",
    re.IGNORECASE,
)


def decode_text_file(path: Path) -> Tuple[str, str]:
    raw = path.read_bytes()
    if not raw:
        raise CorruptFileError("TXT 文件为空。")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    # binary check after UTF-16 BOM handling
    if raw.count(b"\x00") > max(8, len(raw) * 0.02):
        raise CorruptFileError("文件包含大量 NUL 字节，疑似二进制或损坏的 TXT。")
    for enc in ("utf-8", "gb18030", "big5", "cp1252"):
        try:
            text = raw.decode(enc)
            if "\ufffd" not in text:
                return text, enc
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1"), "latin-1"


def _txt_heading(line: str) -> bool:
    t = line.strip()
    if not t or len(t) > 90:
        return False
    if BOOK_RE.match(t) or CN_BOOK_RE.match(t) or PART_RE.match(t) or CN_PART_RE.match(t):
        return len(t) <= 80
    if CHAPTER_RE.match(t) or CN_CHAPTER_RE.match(t):
        return True
    if _TXT_HEADING_EXTRA.match(t):
        return True
    return False


def _txt_paragraphs(lines: List[str]) -> str:
    paras: List[List[str]] = []
    buf: List[str] = []
    for line in lines:
        if line.strip():
            buf.append(line.strip())
        else:
            if buf:
                paras.append(buf)
                buf = []
    if buf:
        paras.append(buf)
    out = []
    for para_lines in paras:
        inner = "<br/>".join(html.escape(x, quote=False) for x in para_lines)
        out.append(f"<p>{inner}</p>")
    return "\n".join(out)


def _txt_document(heading: str, heading_id: str, paragraph_html: str) -> str:
    h = f'<h1 id="{heading_id}">{html.escape(heading, quote=False)}</h1>\n' if heading else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="en" xml:lang="en">\n'
        f"<head><title>{html.escape(heading or 'Text', quote=False)}</title></head>\n"
        f"<body>\n{h}{paragraph_html}\n</body>\n</html>\n"
    )


def txt_to_epub(source: Path, dest: Path, cfg: Optional[Dict[str, Any]] = None) -> Path:
    text, encoding = decode_text_file(source)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    sections: List[Tuple[str, List[str]]] = []   # (heading or "", lines)
    current_heading = ""
    current_lines: List[str] = []
    saw_heading = False
    for line in lines:
        if _txt_heading(line):
            if saw_heading or any(x.strip() for x in current_lines):
                sections.append((current_heading, current_lines))
            current_heading = line.strip()
            current_lines = []
            saw_heading = True
        else:
            current_lines.append(line)
    if saw_heading or any(x.strip() for x in current_lines):
        sections.append((current_heading, current_lines))

    # If no section heading was found, keep the whole text as a single document.
    if not saw_heading:
        sections = [("", lines)]

    has_preamble = bool(sections) and sections[0][0] == "" and any(x.strip() for x in sections[0][1])
    docs: List[Tuple[str, bytes]] = []
    toc: List[TocNode] = []
    seq = 0
    for sec_idx, (heading, sec_lines) in enumerate(sections):
        seq += 1
        href = f"OEBPS/text/sec{seq:04d}.xhtml"
        if sec_idx == 0 and heading == "" and has_preamble:
            nonblank = [x.strip() for x in sec_lines if x.strip()]
            if len(nonblank) <= 3 and len(nonblank[0]) <= 100:
                # title page: first line becomes the title heading
                title_line = nonblank[0]
                rest = "\n".join(sec_lines)
                rest = rest.replace(title_line, "", 1)
                # keep remaining lines after the title line instead of re-parsing
                idx = sec_lines.index(nonblank[0])
                rest_lines = sec_lines[idx + 1:]
                body = (f'<h1 id="title">{html.escape(title_line, quote=False)}</h1>\n'
                        + _txt_paragraphs(rest_lines))
                docs.append((href, _txt_document("", "", body).encode("utf-8")))
                toc.append(TocNode(label=title_line, href=href, depth=0, fragment="title"))
                continue
            body = _txt_paragraphs(sec_lines)
            docs.append((href, _txt_document("", "", body).encode("utf-8")))
            # no toc entry for untitled prose front matter
            continue
        body = _txt_paragraphs(sec_lines)
        doc_text = _txt_document(heading or f"Section {seq}", f"sec{seq}", body)
        docs.append((href, doc_text.encode("utf-8")))
        toc.append(TocNode(label=heading or f"Section {seq}", href=href, depth=0, fragment=f"sec{seq}"))

    if not docs:
        href = "OEBPS/text/sec0001.xhtml"
        docs.append((href, _txt_document("", "", "<p></p>").encode("utf-8")))

    # Global metadata: title from preamble/title line if confidently present, else filename
    title = re.sub(r"[_\-]+", " ", source.stem).strip() or "Untitled"
    author = ""
    if has_preamble:
        nonblank = [x.strip() for x in sections[0][1] if x.strip()]
        if nonblank and len(nonblank[0]) <= 100:
            if len(nonblank) <= 3:
                title = nonblank[0][:150]
            for line in nonblank[:4]:
                m = re.match(r"^\s*(?:by|written by|作者[:：]?)\s+(.{2,60})$", line, re.IGNORECASE)
                if m:
                    author = m.group(1).strip()
                    break
    lang = "zh" if len(re.findall(r"[\u4e00-\u9fff]", text[:4000])) > 40 else "en"
    meta = BookMetadata(title=title, authors=[author] if author else [], language=lang,
                        source=f"txt:{source.name}", field_sources={"title": "txt_front_matter" if title != source.stem else "filename"})
    # Make document language attribute match content
    docs = [(h, d.replace(b'lang="en" xml:lang="en"', f'lang="{lang}" xml:lang="{lang}"'.encode("utf-8"))) for h, d in docs]
    build_epub(dest, docs, {}, meta, toc, opf_dir="OEBPS", language=lang)
    return dest


# --------------------------------------------------------------------------- #
# Public normaliser
# --------------------------------------------------------------------------- #
def detect_input_format(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    return "html" if ext == "htm" else ext


def is_supported(path: Path) -> bool:
    return path.suffix.lower().lstrip(".") in SUPPORTED_INPUTS


def normalize_source(path: Path, staging_dir: Path, cfg: Dict[str, Any], log_path: Optional[Path] = None) -> NormalizedSource:
    path = Path(path)
    fmt = detect_input_format(path)
    if fmt not in SUPPORTED_INPUTS:
        raise UnsupportedFormatError(f"不支持的输入格式：.{fmt or '(无扩展名)'}。支持：{', '.join(sorted(SUPPORTED_INPUTS))}")
    if not path.is_file():
        raise CorruptFileError(f"输入文件不存在：{path}")
    if path.stat().st_size == 0:
        raise CorruptFileError("输入文件为空（0 字节）。")
    staging_dir.mkdir(parents=True, exist_ok=True)
    norm = NormalizedSource(working_epub=path, input_format=fmt, normalization=DEFAULT_NORMALIZATION[fmt],
                            limitations=list(LIMITATIONS.get(fmt, [])))
    if fmt == "epub":
        return norm
    dest = staging_dir / f"normalized_{path.stem}.epub"
    if fmt == "txt":
        txt_to_epub(path, dest, cfg)
        return NormalizedSource(dest, fmt, norm.normalization, norm.limitations, norm.warnings)
    timeout = int(cfg.get("formats", {}).get("calibre_timeout_seconds", 300))
    try:
        calibre.convert_to_epub(path, dest, fmt, timeout=timeout, log_path=log_path)
    except DRMProtectedError:
        raise
    except EbookSplitterError:
        raise
    return NormalizedSource(dest, fmt, norm.normalization, norm.limitations, norm.warnings)
