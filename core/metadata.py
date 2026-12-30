"""Per-book metadata construction, local evidence extraction and cover selection.

Priority order (never fabricated):
  1. copyright / title pages inside the book's own section
  2. source package metadata (only authoritative for single-book inputs)
  3. source filename (single-book fallback)
  4. optional external bibliographic databases keyed by a locally found ISBN
Every field records where it came from in `field_sources`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.enrichment import EnrichmentService
from core.epub_package import parse_isbn_from_text, sort_author_name
from core.models import BookMetadata, BookSpan, SourceDocument, Unit
from core.utils import image_extension, normalize_ws, sha256_bytes

from engines.detector import clean_title, extract_author, is_book_marker, is_chapter_marker, is_part_marker

CONTENTS_RE = re.compile(r"^\s*(?:table\s+of\s+contents|contents|目录|目次)\s*$", re.IGNORECASE)
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
PUBLISHER_EN_RE = re.compile(
    r"(?:published\s+by|publisher\s*[:\-]|first\s+published\s+by|an\s+imprint\s+of)\s+([^.;\n]{2,80})",
    re.IGNORECASE,
)
PUBLISHER_CN_RE = re.compile(r"(?:出版社|出版发行)\s*[:：]\s*([^\s，。;；]{2,30})")
YEAR_RE_COPY = re.compile(r"(?:copyright\s*(?:©|\(c\))?|©|\(c\))\s*((?:19|20)\d{2})", re.IGNORECASE)
YEAR_RE_PUB = re.compile(r"(?:first\s+published|published)\D{0,24}((?:19|20)\d{2})", re.IGNORECASE)
RIGHTS_RE = re.compile(r"(All\s+rights\s+reserved[^.]{0,180}\.?|版权所有[^。]{0,80}。?)", re.IGNORECASE)


def detect_language(text: str) -> str:
    sample = (text or "")[:8000]
    cjk = len(CJK_RE.findall(sample))
    latin = len(re.findall(r"[A-Za-z]", sample))
    if cjk == 0 and latin == 0:
        return ""
    if cjk / max(1, cjk + latin / 2) > 0.35:
        return "zh"
    return "en"


def extract_publisher(text: str) -> str:
    head = (text or "")[:6000]
    m = PUBLISHER_EN_RE.search(head) or PUBLISHER_CN_RE.search(head)
    if not m:
        return ""
    val = m.group(1)
    val = re.split(r"\b(?:Copyright|All rights|ISBN|Printed|First published)\b", val, maxsplit=1, flags=re.I)[0]
    val = val.strip(" .,;:，。；：")
    return val[:80] if len(val) >= 2 else ""


def extract_year(text: str) -> str:
    head = (text or "")[:5000]
    m = YEAR_RE_COPY.search(head) or YEAR_RE_PUB.search(head)
    return m.group(1) if m else ""


def extract_rights(text: str) -> str:
    m = RIGHTS_RE.search((text or "")[:5000])
    return normalize_ws(m.group(1))[:240] if m else ""


def title_from_front(units: List[Unit], limit: int = 3) -> str:
    for u in units[:limit]:
        t = normalize_ws(u.title)
        if not t or CONTENTS_RE.match(t):
            continue
        if is_chapter_marker(t) or is_part_marker(t) or is_book_marker(t):
            continue
        if u.word_count <= 220:
            return clean_title(t)
    return ""


def _front_text(units: List[Unit], max_units: int = 4, max_chars: int = 8000) -> str:
    return "\n".join(u.text for u in units[:max_units])[:max_chars]


def _is_placeholder_title(title: str) -> bool:
    return (not title) or title.startswith("待确认书名")


class MetadataManager:
    def __init__(self, cfg: Optional[Dict[str, Any]] = None, enricher: Optional[EnrichmentService] = None):
        self.cfg = cfg or {}
        self.enricher = enricher or EnrichmentService(self.cfg)

    # ------------------------------------------------------------------ #
    def build(
        self,
        source: SourceDocument,
        span: BookSpan,
        index: int,
        book_count: int,
        *,
        used_cover_hashes: Optional[set] = None,
        allow_external: bool = True,
    ) -> Tuple[BookMetadata, Optional[bytes], str, List[str]]:
        units = source.units[span.start_unit:span.end_unit]
        single = book_count == 1
        global_meta = source.metadata
        front = _front_text(units)
        warnings: List[str] = []
        meta = BookMetadata()
        used_cover_hashes = used_cover_hashes if used_cover_hashes is not None else set()

        # ---------------- title ---------------- #
        local_title = title_from_front(units)
        if single:
            prefer_local = source.input_format == "pdf" and bool(local_title)
            if prefer_local:
                meta.title = local_title
                meta.field_sources["title"] = "title_page"
                if global_meta.title and not self._similar(meta.title, global_meta.title) > 0.45:
                    warnings.append(f"PDF 转换器标题「{global_meta.title}」与书名页标题「{meta.title}」不一致，已采用书名页。")
            elif global_meta.title:
                meta.title = global_meta.title
                meta.field_sources["title"] = "source_metadata"
                if local_title and not self._similar(meta.title, local_title) > 0.45:
                    warnings.append(f"源元数据标题「{meta.title}」与书名页标题「{local_title}」不完全一致，已采用源元数据。")
            elif local_title:
                meta.title = local_title
                meta.field_sources["title"] = "title_page"
            else:
                fallback = self._filename_title(source)
                meta.title = fallback
                meta.field_sources["title"] = "source_filename"
        else:
            hint = clean_title(span.title_hint) if span.title_hint else ""
            if not hint or hint.lower().startswith("book "):
                hint = local_title or hint
            if hint:
                meta.title = hint
                meta.field_sources["title"] = "title_page" if local_title and self._similar(hint, local_title) > 0.45 else "toc"
            else:
                meta.title = f"待确认书名 {index + 1:02d}"
                meta.field_sources["title"] = "placeholder_pending_confirmation"
                meta.pending_confirmation.append("title：未能从目录/书名页确认，已使用占位标题")

        # ---------------- authors ---------------- #
        local_author = span.author_hint or extract_author(front)
        if single:
            pdf_author_ok = not (source.input_format == "pdf" and global_meta.authors == ["Unknown"])
            if local_author and (source.input_format == "pdf" or not global_meta.authors):
                meta.authors = [local_author]
                meta.field_sources["authors"] = "title_or_copyright_page"
            elif global_meta.authors and pdf_author_ok:
                meta.authors = list(global_meta.authors)
                meta.field_sources["authors"] = "source_metadata"
            elif local_author:
                meta.authors = [local_author]
                meta.field_sources["authors"] = "title_or_copyright_page"
            else:
                auth = extract_author(front)
                if auth:
                    meta.authors = [auth]
                    meta.field_sources["authors"] = "text_heuristic"
        else:
            if local_author:
                meta.authors = [local_author]
                found = extract_author(front[:1200]) or extract_author(front)
                meta.field_sources["authors"] = "title_or_copyright_page" if span.author_hint else "text_heuristic"

        # ---------------- ISBN (priority: copyright page) ---------------- #
        local_isbn = parse_isbn_from_text(front[:6000])
        source_isbn = global_meta.isbn if single else ""
        if local_isbn:
            meta.isbn = local_isbn
            meta.field_sources["isbn"] = "copyright_page"
            if source_isbn and source_isbn != local_isbn:
                meta.pending_confirmation.append(
                    f"isbn：版权页 {local_isbn} 与源元数据 {source_isbn} 不一致，已采用版权页"
                )
        elif source_isbn:
            meta.isbn = source_isbn
            meta.field_sources["isbn"] = "source_metadata"

        # ---------------- publisher / date / rights ---------------- #
        local_pub = extract_publisher(front)
        if single and global_meta.publisher:
            meta.publisher = global_meta.publisher
            meta.field_sources["publisher"] = "source_metadata"
        elif local_pub:
            meta.publisher = local_pub
            meta.field_sources["publisher"] = "copyright_page"

        local_year = extract_year(front)
        if single and global_meta.published_date:
            meta.published_date = global_meta.published_date
            meta.field_sources["published_date"] = "source_metadata"
        elif local_year:
            meta.published_date = local_year
            meta.field_sources["published_date"] = "copyright_page"

        local_rights = extract_rights(front)
        if single and global_meta.rights:
            meta.rights = global_meta.rights
            meta.field_sources["rights"] = "source_metadata"
        elif local_rights:
            meta.rights = local_rights
            meta.field_sources["rights"] = "copyright_page"

        # ---------------- language ---------------- #
        if single and global_meta.language:
            meta.language = global_meta.language
            meta.field_sources["language"] = "source_metadata"
        elif global_meta.language:
            meta.language = global_meta.language
            meta.field_sources["language"] = "source_metadata_shared"
        else:
            lang = detect_language(front or "\n".join(u.text for u in units[:1]))
            if lang:
                meta.language = lang
                meta.field_sources["language"] = "heuristic_text_language"
                meta.pending_confirmation.append("language：根据文字特征启发式推断，待确认")

        # ---------------- fields only meaningful for a single book ------- #
        if single:
            meta.tags = list(global_meta.tags)
            if meta.tags:
                meta.field_sources["tags"] = "source_metadata"
            meta.series = global_meta.series
            meta.series_index = global_meta.series_index
            if meta.series:
                meta.field_sources["series"] = "source_metadata"
            meta.comments = global_meta.comments
            if meta.comments:
                meta.field_sources["comments"] = "source_metadata"
            meta.contributors = list(global_meta.contributors)
            if meta.contributors:
                meta.field_sources["contributors"] = "source_metadata"
            meta.identifiers = {k: v for k, v in global_meta.identifiers.items() if k.upper() != "ISBN"}
        if meta.isbn:
            meta.identifiers["ISBN"] = meta.isbn
        meta.author_sort = global_meta.author_sort if (single and global_meta.author_sort and meta.authors == global_meta.authors) else (
            sort_author_name(meta.authors[0]) if meta.authors else ""
        )
        meta.source = f"{source.input_format}:{Path(source.origin_path).name}"
        meta.field_sources["source"] = "input_file"

        # ---------------- optional online enrichment -------------------- #
        if allow_external and self.enricher.enabled and meta.isbn:
            try:
                record = self.enricher.lookup(meta.isbn)
                if record:
                    self.enricher.apply(meta, record)
                for w in self.enricher.warnings:
                    if w not in warnings:
                        warnings.append(w)
            except Exception as exc:  # network errors must never break local processing
                warnings.append(f"外部书目查询失败，已忽略：{exc}")
        elif allow_external and not self.enricher.enabled and meta.isbn:
            meta.pending_confirmation.append("external_lookup_disabled：如需补全出版信息，可用 --online 重新运行")

        # ---------------- cover ---------------------------------------- #
        cover_bytes: Optional[bytes] = None
        cover_status = "missing"
        cover_source = ""
        if single and source.cover_bytes:
            cover_bytes = source.cover_bytes
            cover_status = "original"
            cover_source = f"embedded source cover ({source.cover_zip_path})"
        elif not single:
            found = self._section_cover(source, span, used_cover_hashes)
            if found:
                cover_bytes, ext, cover_source, chash = found
                cover_status = "extracted_from_section"
                used_cover_hashes.add(chash)
                meta.cover_ext = ext
        # external cover only when a verified ISBN exists and no local cover was found
        if cover_bytes is None and allow_external and self.enricher.enabled and self.enricher.cover_lookup and meta.isbn:
            if not (source.cover_bytes and sha256_bytes(source.cover_bytes) in used_cover_hashes):
                try:
                    got = self.enricher.fetch_cover(meta.isbn)
                    if got:
                        cover_bytes, ext, cover_source = got
                        cover_status = "external"
                        meta.cover_ext = ext
                        used_cover_hashes.add(sha256_bytes(cover_bytes))
                except Exception as exc:
                    warnings.append(f"外部封面查询失败，已忽略：{exc}")
        meta.cover_status = cover_status
        meta.cover_source = cover_source
        if cover_bytes:
            meta.cover_ext = image_extension(cover_bytes, meta.cover_ext or "jpg")

        meta.refresh_missing()
        if not cover_bytes:
            meta.pending_confirmation.append("cover：未找到可确认的独立封面，保持缺失状态")
        return meta, cover_bytes, cover_status, warnings

    # ------------------------------------------------------------------ #
    def _section_cover(self, source: SourceDocument, span: BookSpan,
                       used_hashes: set) -> Optional[Tuple[bytes, str, str, str]]:
        """Pick an embedded per-book cover from the first units of this book.

        The collection-level cover is never reused for an individual book.
        """
        pkg = getattr(source, "_epub", None)
        if pkg is None:
            return None
        global_hash = sha256_bytes(source.cover_bytes) if source.cover_bytes else ""
        cover_path = source.cover_zip_path or ""
        candidates: List[Tuple[int, int, bytes, str, str, str]] = []  # (priority, -size, ...)
        section_units = [
            u for u in source.units[span.start_unit:span.end_unit]
            if not getattr(u, "is_collection_cover", False)
        ][:3]
        for offset, u in enumerate(section_units):
            if not u.image_refs or u.word_count > 80:
                continue
            for ref in u.image_refs:
                if not pkg.has(ref) or (cover_path and ref == cover_path):
                    continue
                mi = pkg.manifest_by_path.get(ref)
                mt = (mi.media_type if mi else "") or ""
                if "html" in mt or ref.lower().endswith((".xhtml", ".html", ".htm", ".svg")):
                    continue
                try:
                    data = pkg.read_bytes(ref)
                except Exception:
                    continue
                if len(data) < 2000:
                    continue
                h = sha256_bytes(data)
                if global_hash and h == global_hash:
                    continue
                if h in used_hashes:
                    continue
                prio = 0 if u.word_count <= 15 else (1 if u.word_count <= 45 else 2)
                candidates.append((prio, offset, -len(data), data, ref, h, image_extension(data, "jpg")))
        if not candidates:
            return None
        candidates.sort(key=lambda c: (c[0], c[1], c[2]))
        _, offset, _, data, ref, h, ext = candidates[0]
        unit_index = span.start_unit + offset
        return data, ext, f"embedded image from section unit {unit_index} ({ref})", h

    @staticmethod
    def _similar(a: str, b: str) -> float:
        from difflib import SequenceMatcher

        ca = re.sub(r"[\W_]+", "", (a or "").lower())
        cb = re.sub(r"[\W_]+", "", (b or "").lower())
        if not ca or not cb:
            return 0.0
        return SequenceMatcher(None, ca, cb).ratio()

    @staticmethod
    def _filename_title(source: SourceDocument) -> str:
        stem = Path(source.origin_path).stem
        stem = re.sub(r"[_\-]+", " ", stem).strip()
        return stem or "Untitled"
