"""EPUB engine: parse spine into virtual units, detect TOC targets, rebuild per-book EPUB."""

from __future__ import annotations

import copy
import posixpath
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import unquote

from core import htmldom
from core.epub_package import (
    EpubPackage,
    MEDIA_TYPES,
    build_epub,
    media_type_for,
    resolve_href,
    zip_dir,
)
from core.models import (
    BookMetadata,
    CorruptFileError,
    SourceDocument,
    TocNode,
    Unit,
)
from core.utils import (
    count_words,
    image_extension,
    normalize_ws,
    sha256_bytes,
)

from .detector import COPYRIGHT_RE, flatten_toc, heading_level_for_line

ATTR_URL_RE = re.compile(r"""(?:href|src|poster)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
SRCSET_RE = re.compile(r"""srcset\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
CSS_URL_RE = re.compile(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)'"\s]+))\s*\)""", re.IGNORECASE)
CSS_IMPORT_RE = re.compile(r"""@import\s+(?:url\(\s*)?(?:"([^"]*)"|'([^']*)'|([^)'"\s;]+))""", re.IGNORECASE)
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:")
COVER_REF_TAG_RE = re.compile(r"<(?:img|image|object|source|iframe|embed)\b[^>]*>", re.IGNORECASE)


def _clean_url(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw or raw.startswith("#") or raw.startswith("//"):
        return ""
    if SCHEME_RE.match(raw) and not re.match(r"^[a-zA-Z]:[\\/]", raw):
        return ""
    raw = raw.split("#", 1)[0].split("?", 1)[0]
    return raw.strip()


def extract_attr_urls(html_text: str) -> List[str]:
    out: List[str] = []
    for m in ATTR_URL_RE.finditer(html_text or ""):
        out.append(m.group(1) if m.group(1) is not None else m.group(2) or "")
    for m in SRCSET_RE.finditer(html_text or ""):
        val = m.group(1) if m.group(1) is not None else m.group(2) or ""
        for part in val.split(","):
            cand = part.strip().split(" ")[0].strip()
            if cand:
                out.append(cand)
    return [c for c in (_clean_url(x) for x in out) if c]


def extract_css_urls(css_text: str) -> List[str]:
    out: List[str] = []
    for regex in (CSS_IMPORT_RE, CSS_URL_RE):
        for m in regex.finditer(css_text or ""):
            raw = next((g for g in m.groups() if g), "")
            cleaned = _clean_url(raw)
            if cleaned:
                out.append(cleaned)
    return out


def strip_collection_cover_refs(html_text: str, base_dir: str, cover_refs: Set[str]) -> str:
    """Remove elements in an XHTML document that point at the collection cover."""
    if not cover_refs or not html_text:
        return html_text

    def repl(match: "re.Match[str]") -> str:
        tag = match.group(0)
        for raw in extract_attr_urls(tag):
            try:
                zp = resolve_href(base_dir, raw)
            except CorruptFileError:
                continue
            if zp in cover_refs:
                return ""
        return tag

    return COVER_REF_TAG_RE.sub(repl, html_text)


def _head_inner(dom: htmldom.Node) -> str:
    head = htmldom.find_first(dom, ["head"])
    return htmldom.serialize_children(head.children) if head else "<title></title>"


def _doc_shell(head_inner: str, body_html: str, lang: str) -> str:
    lang_attr = htmldom._esc_attr(lang or "en")
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        f'lang="{lang_attr}" xml:lang="{lang_attr}">\n'
        f"<head>{head_inner}</head>\n<body>{body_html}</body>\n</html>\n"
    )


def _element_heading_list(scope: htmldom.Node) -> List[Dict[str, str]]:
    out = []
    for el in htmldom.iter_elements(scope, htmldom.HEADING_TAGS):
        text = normalize_ws(htmldom.text_content(el))
        if not text:
            continue
        out.append({"tag": el.tag, "text": text, "id": el.attr("id")})
    return out


def _collect_ids(scope: htmldom.Node) -> List[str]:
    ids: List[str] = []
    for el in htmldom.iter_elements(scope):
        idv = el.attr("id") or el.attr("name")
        if idv and idv not in ids:
            ids.append(idv)
    return ids


def _collect_image_refs(scope: htmldom.Node, base_dir: str) -> List[str]:
    refs: List[str] = []
    for el in htmldom.iter_elements(scope, {"img", "image", "object", "source"}):
        raw = ""
        if el.tag == "img":
            raw = el.attr("src")
        elif el.tag == "image":
            raw = el.attr("xlink:href") or el.attr("href")
        elif el.tag == "object":
            raw = el.attr("data")
        elif el.tag == "source":
            raw = el.attr("src")
        cleaned = _clean_url(raw)
        if not cleaned:
            continue
        try:
            zp = resolve_href(base_dir, cleaned)
        except CorruptFileError:
            continue
        if zp and zp not in refs:
            refs.append(zp)
    return refs


def unit_from_chunk(chunk: List[htmldom.Node], *, index: int, href: str, source_href: str,
                    part: int, parts: int, content: bytes, synthetic: bool, doc_title: str) -> Unit:
    body = htmldom.Node("body")
    for n in chunk:
        body.children.append(n)  # temporary view only; parent links unchanged
    text = normalize_ws(htmldom.text_content(body))
    headings = _element_heading_list(body)
    ids = _collect_ids(body)
    title = headings[0]["text"] if headings else doc_title
    return Unit(
        index=index,
        href=href,
        source_href=source_href,
        part=part,
        parts=parts,
        title=title,
        text=text,
        headings=headings,
        ids=ids,
        image_refs=_collect_image_refs(body, zip_dir(source_href)),
        word_count=count_words(text),
        synthetic_html=None,
        is_original_whole=not synthetic,
        content_bytes=content,
    )


def unique_doc_href(source_href: str, part_no: int, used: Set[str]) -> str:
    d = zip_dir(source_href)
    stem = posixpath.splitext(posixpath.basename(source_href))[0]
    ext = posixpath.splitext(source_href)[1] or ".xhtml"
    cand = f"{stem}__ebs{part_no:03d}{ext}"
    full = posixpath.join(d, cand) if d else cand
    n = 2
    while full in used:
        cand = f"{stem}__ebs{part_no:03d}_{n}{ext}"
        full = posixpath.join(d, cand) if d else cand
        n += 1
    used.add(full)
    return full


def promote_flat_headings(dom: htmldom.Node) -> int:
    """Promote heading-like paragraphs to h1/h2 in a document with no headings.

    Calibre's PDF reflow output (pdftohtml) contains only <p> elements, with
    "Book 1: ..." / "Chapter 1: ..." as plain paragraphs.  Promoting those
    lines lets the normal unit splitter and detector work unchanged.  Only
    documents with no h1-h6 at all are touched.
    """
    body = htmldom.find_first(dom, ["body"])
    if body is None:
        return 0
    if any(True for _ in htmldom.iter_elements(body, htmldom.HEADING_TAGS)):
        return 0
    blocks: List[htmldom.Node] = []
    for el in htmldom.iter_elements(body, {"p", "div"}):
        if any(c.tag in {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6"} for c in el.children):
            continue
        text = htmldom.normalized_text(el)
        if text:
            blocks.append(el)
    if not blocks:
        return 0
    promoted = 0
    for idx, el in enumerate(blocks):
        text = htmldom.normalized_text(el)
        level = heading_level_for_line(text)
        if level:
            el.tag = "h1" if level == 1 else "h2"
            promoted += 1
            continue
        # first standalone short line acts as the title when nothing else marked it
        if idx == 0 and promoted == 0 and len(text) <= 120 and not text.endswith(".") and not COPYRIGHT_RE.search(text):
            el.tag = "h1"
            promoted += 1
    return promoted


def fallback_toc(units: List[Unit]) -> List[TocNode]:
    """Build a readable TOC from headings when the source package had none."""
    nodes: List[TocNode] = []
    for u in units:
        hs = [h for h in u.headings if h["tag"] in ("h1", "h2", "h3")]
        if hs:
            for h in hs[:12]:
                nodes.append(TocNode(label=h["text"], href=u.href, depth=0, fragment=h.get("id", "")))
        elif u.title:
            nodes.append(TocNode(label=u.title, href=u.href, depth=0))
    if not nodes and units:
        first = units[0]
        # find first non-empty heading or use title
        label = first.title or "Start"
        nodes.append(TocNode(label=label, href=first.href, depth=0))
    return nodes


class EpubEngine:
    def __init__(self, cfg: Optional[Dict[str, Any]] = None):
        self.cfg = cfg or {}

    # ------------------------------------------------------------------ #
    # Load
    # ------------------------------------------------------------------ #
    def load(self, epub_path: Path, *, origin_path: Optional[Path] = None, input_format: str = "epub",
             limitations: Optional[List[str]] = None, normalization: str = "native") -> SourceDocument:
        pkg = EpubPackage(Path(epub_path))
        units: List[Unit] = []
        used: Set[str] = set(pkg.names)
        spine = pkg.spine_items()
        for mi in spine:
            try:
                raw = pkg.read_bytes(mi.href)
            except CorruptFileError:
                continue
            is_html = ("html" in (mi.media_type or "").lower()) or mi.href.lower().endswith((".xhtml", ".html", ".htm"))
            if not is_html:
                # non-XHTML spine item (e.g. SVG cover): keep opaque, no text
                u = Unit(index=len(units), href=mi.href, source_href=mi.href, title="", text="",
                         word_count=0, is_original_whole=True, content_bytes=raw, image_refs=[mi.href])
                units.append(u)
                continue
            text = raw.decode("utf-8", "replace")
            dom = htmldom.parse_html(text)
            promote_flat_headings(dom)
            doc_title = htmldom.document_title(dom)
            lang = htmldom.document_language(dom)
            chunks = htmldom.split_body_into_chunks(dom)
            # An empty body: keep as one empty unit
            chunks = [c for c in chunks if c]
            if not chunks:
                chunks = []
            if len(chunks) <= 1:
                chunk = chunks[0] if chunks else []
                # For a whole document we still need a body view for text extraction;
                # parsing the whole DOM is more faithful than a partial chunk.
                whole_scope = htmldom.find_first(dom, ["body"]) or dom
                u = Unit(
                    index=len(units), href=mi.href, source_href=mi.href, part=0, parts=1,
                    title=(_element_heading_list(whole_scope)[0]["text"] if _element_heading_list(whole_scope) else doc_title),
                    text=normalize_ws(htmldom.text_content(whole_scope)),
                    headings=_element_heading_list(whole_scope), ids=_collect_ids(whole_scope),
                    image_refs=_collect_image_refs(whole_scope, zip_dir(mi.href)),
                    word_count=count_words(htmldom.text_content(whole_scope)),
                    is_original_whole=True, content_bytes=raw,
                )
                units.append(u)
                continue

            head_inner = _head_inner(dom)
            lang_use = lang or "en"
            parts_total = len(chunks)
            new_hrefs: List[str] = []
            for part_no, chunk in enumerate(chunks, 1):
                new_hrefs.append(unique_doc_href(mi.href, part_no, used))
            # language from the first chunk with text (for minimal shell only)
            for part_no, chunk in enumerate(chunks, 1):
                body_html = htmldom.serialize_children(chunk)
                shell = _doc_shell(head_inner, body_html, lang_use)
                content = shell.encode("utf-8")
                href = new_hrefs[part_no - 1]
                u = unit_from_chunk(chunk, index=len(units), href=href, source_href=mi.href,
                                    part=part_no, parts=parts_total, content=content, synthetic=True,
                                    doc_title=doc_title)
                if not u.text.strip() and not u.image_refs:
                    # completely empty chunk - skip it
                    continue
                u.synthetic_html = shell
                units.append(u)
            # If every chunk was empty, preserve original doc as one unit
            if not any(u.source_href == mi.href for u in units):
                whole_scope = htmldom.find_first(dom, ["body"]) or dom
                units.append(Unit(index=len(units), href=mi.href, source_href=mi.href, title=doc_title,
                                  text=normalize_ws(htmldom.text_content(whole_scope)),
                                  word_count=count_words(htmldom.text_content(whole_scope)),
                                  is_original_whole=True, content_bytes=raw))
        # re-index
        for i, u in enumerate(units):
            u.index = i

        toc: List[TocNode] = copy.deepcopy(pkg.toc)
        meta = pkg.metadata
        cover_bytes = None
        if pkg.cover_zip_path and pkg.has(pkg.cover_zip_path):
            try:
                cover_bytes = pkg.read_bytes(pkg.cover_zip_path)
            except CorruptFileError:
                cover_bytes = None
        src = SourceDocument(
            origin_path=str(origin_path or epub_path),
            input_format=input_format,
            working_epub=str(epub_path),
            units=units,
            toc=toc,
            metadata=meta,
            cover_zip_path=pkg.cover_zip_path if cover_bytes else None,
            cover_bytes=cover_bytes,
            limitations=list(limitations or []),
            normalization=normalization,
            hijacked_units=any(u.parts > 1 for u in units),
        )
        src._epub = pkg
        # Mark image-only pages that carry the collection-level cover so that
        # detection and per-book materialisation never leak it into a split book.
        for u in src.units:
            u.is_collection_cover = self.is_collection_cover_unit(src, u)
        if not src.toc:
            src.toc = fallback_toc(units)
            src.limitations.append("源文件没有可用的 nav/NCX 目录，已根据正文标题生成目录。")
        return src

    def close(self, source: SourceDocument) -> None:
        pkg = getattr(source, "_epub", None)
        if pkg is not None:
            pkg.close()

    # ------------------------------------------------------------------ #
    # Collection-level cover handling
    # ------------------------------------------------------------------ #
    def collection_cover_refs(self, source: SourceDocument) -> Set[str]:
        """Return every zip path that carries the collection's own cover image."""
        cached = getattr(source, "_collection_cover_refs", None)
        if cached is not None:
            return cached
        refs: Set[str] = set()
        pkg: Optional[EpubPackage] = getattr(source, "_epub", None)
        if source.cover_zip_path:
            refs.add(source.cover_zip_path)
            if pkg is not None and pkg.has(source.cover_zip_path):
                refs.add(pkg._actual_name(source.cover_zip_path))
        if source.cover_bytes and pkg is not None:
            target_hash = sha256_bytes(source.cover_bytes)
            for u in source.units:
                for ref in u.image_refs:
                    if ref in refs or not pkg.has(ref):
                        continue
                    if ref.lower().endswith((".xhtml", ".html", ".htm", ".css", ".svg")):
                        continue
                    try:
                        data = pkg.read_bytes(ref)
                    except CorruptFileError:
                        continue
                    if sha256_bytes(data) == target_hash:
                        refs.add(ref)
                        refs.add(pkg._actual_name(ref))
        source._collection_cover_refs = refs  # type: ignore[attr-defined]
        return refs

    def is_collection_cover_unit(self, source: SourceDocument, unit: Unit) -> bool:
        """True for an image-only page that only displays the collection cover."""
        if getattr(unit, "is_collection_cover", False):
            return True
        if unit.word_count > 5 or not unit.image_refs:
            return False
        refs = self.collection_cover_refs(source)
        return any(ref in refs for ref in unit.image_refs)

    # ------------------------------------------------------------------ #
    # Resource collection
    # ------------------------------------------------------------------ #
    def _collect_resources(self, source: SourceDocument, selected: List[Unit]) -> Tuple[Dict[str, bytes], List[str]]:
        pkg: EpubPackage = source._epub
        res: Dict[str, bytes] = {}
        missing: List[str] = []
        visited_css: Set[str] = set()
        # XHTML documents are never resources; they are either selected docs or external links
        xhtml_paths = {
            mi.href for mi in pkg.manifest.values()
            if ("html" in (mi.media_type or "").lower() or mi.href.lower().endswith((".xhtml", ".html", ".htm")))
        }
        excluded = set(xhtml_paths) | {pkg.opf_path}

        def add_resource(zpath: str, base_dir: str, raw_ref: str) -> None:
            cleaned = _clean_url(raw_ref)
            if not cleaned:
                return
            try:
                zp = resolve_href(base_dir, cleaned)
            except CorruptFileError:
                return
            if not zp or zp in excluded or zp in res:
                if zp and zp not in excluded and zp not in res and not pkg.has(zp):
                    if zp not in missing:
                        missing.append(zp)
                return
            if not pkg.has(zp):
                if zp not in missing:
                    missing.append(zp)
                return
            actual = pkg._actual_name(zp)
            if actual in excluded or actual in res:
                return
            try:
                data = pkg.read_bytes(actual)
            except CorruptFileError:
                if actual not in missing:
                    missing.append(actual)
                return
            res[actual] = data
            low = actual.lower()
            if low.endswith(".css"):
                self._scan_css(actual, data, add_resource, visited_css)

        for u in selected:
            html_text = (u.content_bytes or b"").decode("utf-8", "replace")
            for ref in extract_attr_urls(html_text):
                add_resource("", zip_dir(u.href), ref)
        return res, missing

    def _scan_css(self, css_path: str, data: bytes, add_resource, visited: Set[str]) -> None:
        if css_path in visited:
            return
        visited.add(css_path)
        text = data.decode("utf-8", "replace")
        for ref in extract_css_urls(text):
            add_resource("", zip_dir(css_path), ref)

    # ------------------------------------------------------------------ #
    # TOC filtering for a book span
    # ------------------------------------------------------------------ #
    def filter_toc(self, source: SourceDocument, start: int, end: int,
                   excluded_units: Optional[Set[int]] = None) -> List[TocNode]:
        units = source.units
        excluded_units = excluded_units or set()
        # Ensure unit indices are resolved
        from .detector import annotate_toc

        annotate_toc(units, source.toc)

        def clean_node(n: TocNode) -> TocNode:
            href = n.href
            frag = n.fragment
            idx = n.unit_index
            if idx is not None and 0 <= idx < len(units):
                href = units[idx].href
                if frag and frag not in units[idx].ids:
                    frag = ""
            return TocNode(label=n.label, href=href, depth=n.depth, unit_index=idx,
                           fragment=frag, children=[])

        def filt(nodes: List[TocNode]) -> List[TocNode]:
            out: List[TocNode] = []
            for n in nodes:
                kids = filt(n.children)
                inside = (
                    n.unit_index is not None and start <= n.unit_index < end
                    and n.unit_index not in excluded_units
                )
                if inside:
                    nn = clean_node(n)
                    nn.children = kids
                    out.append(nn)
                elif kids:
                    out.extend(kids)
            return out

        result = filt(source.toc)
        # Drop a leading entry with the exact same href as its only child? Keep: TOC hierarchy is useful.
        if result:
            for node in result:
                node.depth = 0
                for c in node.children:
                    c.depth = 1
        return result

    # ------------------------------------------------------------------ #
    # Materialise one book
    # ------------------------------------------------------------------ #
    def materialize_book(
        self,
        source: SourceDocument,
        start: int,
        end: int,
        metadata: BookMetadata,
        cover_bytes: Optional[bytes],
        dest: Path,
        *,
        strip_collection_cover: bool = False,
    ) -> Dict[str, Any]:
        pkg: EpubPackage = source._epub
        selected = source.units[start:end]
        if not selected:
            raise ValueError(f"Empty span {start}:{end}")
        cover_refs: Set[str] = self.collection_cover_refs(source) if strip_collection_cover else set()
        skipped_units: Set[int] = set()
        kept: List[Unit] = []
        for u in selected:
            if strip_collection_cover and self.is_collection_cover_unit(source, u):
                skipped_units.add(u.index)
                continue
            kept.append(u)
        if not kept:
            raise ValueError("书籍段仅包含合集封面页，已过滤后无正文内容。")
        docs: List[Tuple[str, bytes]] = []
        for u in kept:
            data = u.content_bytes
            if data is None:
                data = pkg.read_bytes(u.href)
            if cover_refs:
                html_text = data.decode("utf-8", "replace")
                cleaned = strip_collection_cover_refs(html_text, zip_dir(u.href), cover_refs)
                if cleaned != html_text:
                    data = cleaned.encode("utf-8")
            docs.append((u.href, data))
        resources, missing = self._collect_resources(source, kept)
        # The collection cover must never travel with an individual book, even
        # when referenced from CSS or another indirect resource.
        for ref in cover_refs:
            resources.pop(ref, None)

        cover_path = None
        if cover_bytes:
            ext = metadata.cover_ext or image_extension(cover_bytes, "jpg")
            cover_path = f"OEBPS/images/cover_ebs_{sha256_bytes(cover_bytes)[:10]}.{ext}"
            if any(p == cover_path for p, _ in docs):
                cover_path = f"OEBPS/images/cover_ebs_{sha256_bytes(cover_bytes)[:10]}_c.{ext}"
            resources[cover_path] = cover_bytes
            metadata.cover = cover_path

        toc = self.filter_toc(source, start, end, excluded_units=skipped_units)
        if not toc:
            toc = fallback_toc(kept)
        opf_dir = pkg.opf_dir or "OEBPS"
        lang = metadata.language or source.metadata.language or "en"
        build_epub(
            dest, docs, resources, metadata, toc,
            opf_dir=opf_dir, cover_zip_path=cover_path, cover_bytes=cover_bytes, language=lang,
        )
        return {
            "docs": len(docs),
            "resources": len(resources),
            "missing_resources": missing,
            "cover_path": cover_path,
            "toc_entries": len(flatten_toc(toc)),
            "stripped_collection_cover_units": len(skipped_units),
        }


# --------------------------------------------------------------------------- #
# Standalone content extraction (validator)
# --------------------------------------------------------------------------- #
def read_epub_content(path: Path) -> Dict[str, Any]:
    """Open an EPUB and extract structural facts + visible text for validation."""
    pkg = EpubPackage(Path(path))
    try:
        docs: List[Dict[str, Any]] = []
        for mi in pkg.spine_items():
            is_html = ("html" in (mi.media_type or "").lower()) or mi.href.lower().endswith((".xhtml", ".html", ".htm"))
            if not is_html:
                docs.append({"href": mi.href, "text": "", "headings": [], "images": [], "ids": [], "exists": pkg.has(mi.href)})
                continue
            raw = pkg.read_bytes(mi.href)
            dom = htmldom.parse_html(raw.decode("utf-8", "replace"))
            body = htmldom.find_first(dom, ["body"]) or dom
            text = normalize_ws(htmldom.text_content(body))
            headings = _element_heading_list(body)
            images: List[str] = []
            image_targets: List[str] = []
            for img in htmldom.iter_elements(body, {"img", "image"}):
                src = img.attr("src") or img.attr("xlink:href") or img.attr("href")
                if not src:
                    continue
                images.append(src)
                cleaned = _clean_url(src)
                if not cleaned:
                    continue
                try:
                    zp = resolve_href(zip_dir(mi.href), cleaned)
                except CorruptFileError:
                    zp = ""
                if zp:
                    image_targets.append(zp)
            docs.append({
                "href": mi.href, "text": text, "headings": headings, "images": images,
                "image_targets": image_targets, "ids": _collect_ids(body), "exists": True,
            })
        # manifest files missing on disk
        missing_manifest = [mi.href for mi in pkg.manifest.values() if not pkg.has(mi.href)]
        images_in_manifest = [mi.href for mi in pkg.manifest.values() if (mi.media_type or "").startswith("image/")]
        images_present = [p for p in images_in_manifest if pkg.has(p)]
        # all internal links in content documents
        broken_links: List[str] = []
        for d in docs:
            if not d["exists"]:
                continue
            dom = htmldom.parse_html(pkg.read_text(d["href"]))
            for el in htmldom.iter_elements(dom, {"a", "link", "img", "image"}):
                rawref = el.attr("href") or el.attr("src") or el.attr("xlink:href")
                cleaned = _clean_url(rawref or "")
                if not cleaned:
                    continue
                try:
                    zp = resolve_href(zip_dir(d["href"]), cleaned)
                except CorruptFileError:
                    broken_links.append(f"{d['href']} -> {rawref}")
                    continue
                if zp and not pkg.has(zp):
                    broken_links.append(f"{d['href']} -> {rawref}")
        toc = flatten_toc(pkg.toc)
        ncx_links_ok = True
        # verify nav and NCX targets
        for n in toc:
            if n.href and not pkg.has(n.href):
                ncx_links_ok = False
        image_refs_present = [t for d in docs for t in d.get("image_targets", []) if pkg.has(t)]
        image_refs_missing = sorted({t for d in docs for t in d.get("image_targets", []) if not pkg.has(t)})
        cover_zip = pkg.cover_zip_path if (pkg.cover_zip_path and pkg.has(pkg.cover_zip_path)) else None
        cover_bytes = pkg.read_bytes(cover_zip) if cover_zip else None
        image_refs_present = [t for d in docs for t in d.get("image_targets", []) if pkg.has(t)]
        image_refs_missing = sorted({t for d in docs for t in d.get("image_targets", []) if not pkg.has(t)})
        return {
            "pkg": pkg,
            "metadata": pkg.metadata,
            "cover": cover_zip,
            "cover_bytes": cover_bytes,
            "image_refs_present": image_refs_present,
            "image_refs_missing": image_refs_missing,
            "docs": docs,
            "text": "\n".join(d["text"] for d in docs),
            "headings": [h for d in docs for h in d["headings"]],
            "toc": pkg.toc,
            "toc_flat": toc,
            "missing_manifest": missing_manifest,
            "image_manifest": images_in_manifest,
            "image_present": images_present,
            "broken_links": broken_links,
            "toc_links_ok": ncx_links_ok,
            "spine_count": len(docs),
        }
    finally:
        pkg.close()
