"""EPUB container/OPF/NCX/nav reading and EPUB 3 package writing.

Everything here uses only the Python standard library (zipfile + ElementTree
+ the project's tolerant HTML DOM), so the core works on a bare interpreter.
"""

from __future__ import annotations

import posixpath
import re
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from . import htmldom
from .models import (
    BookMetadata,
    CorruptFileError,
    DRMProtectedError,
    TocNode,
    Unit,
)
from .utils import atomic_write_bytes, image_extension, normalize_ws, now_iso

OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
NCX_NS = "http://www.daisy.org/z3986/2005/ncx/"
XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"
CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"

MEDIA_TYPES = {
    ".xhtml": "application/xhtml+xml", ".html": "application/xhtml+xml", ".htm": "application/xhtml+xml",
    ".css": "text/css", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml", ".bmp": "image/bmp",
    ".ttf": "font/ttf", ".otf": "font/otf", ".woff": "font/woff", ".woff2": "font/woff2",
    ".js": "application/javascript", ".ncx": "application/x-dtbncx+xml", ".xml": "application/xml",
    ".opf": "application/oebps-package+xml", ".txt": "text/plain", ".json": "application/json",
}

TAG_RE = re.compile(r"<[^>]+>")
ISBN_RE = re.compile(r"(?:97[89][-\s]?)?(?:\d[-\s]?){9}[\dXx]")


def ln(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag.split(":")[-1]


def media_type_for(path: str) -> str:
    return MEDIA_TYPES.get(posixpath.splitext(path.lower())[1], "application/octet-stream")


def strip_tags(text: str) -> str:
    return normalize_ws(TAG_RE.sub(" ", text or ""))


def normalize_isbn(value: str) -> str:
    raw = re.sub(r"[^0-9Xx]", "", value or "").upper()
    if len(raw) == 10:
        # convert ISBN-10 to ISBN-13 when checksum is valid
        if is_valid_isbn10(raw):
            core = "978" + raw[:9]
            total = sum((1 if i % 2 == 0 else 3) * int(d) for i, d in enumerate(core))
            return core + str((10 - total % 10) % 10)
        return raw
    if len(raw) == 13 and raw.isdigit():
        return raw
    return raw if raw else ""


def is_valid_isbn10(isbn: str) -> bool:
    if len(isbn) != 10 or not isbn[:9].isdigit():
        return False
    total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(isbn))
    return total % 11 == 0


def is_valid_isbn13(isbn: str) -> bool:
    if len(isbn) != 13 or not isbn.isdigit():
        return False
    total = sum((1 if i % 2 == 0 else 3) * int(c) for i, c in enumerate(isbn[:12]))
    return (10 - total % 10) % 10 == int(isbn[12])


def parse_isbn_from_text(text: str) -> str:
    """Find a checksum-valid ISBN in visible text; returns ISBN-13 when possible."""
    for m in ISBN_RE.finditer(text or ""):
        raw = re.sub(r"[^0-9Xx]", "", m.group(0)).upper()
        if len(raw) == 13 and is_valid_isbn13(raw):
            return raw
        if len(raw) == 10 and is_valid_isbn10(raw):
            return normalize_isbn(raw)
    return ""


def resolve_href(base_dir: str, href: str) -> str:
    """Resolve an OPF-relative href to a normalised zip path."""
    href = (href or "").split("#", 1)[0].split("?", 1)[0]
    href = unquote(href)
    if href.startswith("/"):
        joined = href.lstrip("/")
    else:
        joined = posixpath.join(base_dir, href) if base_dir and base_dir != "." else href
    norm = posixpath.normpath(joined)
    if norm.startswith("../") or norm == "..":
        raise CorruptFileError(f"非法资源路径：{href}")
    return "" if norm == "." else norm


def zip_dir(path: str) -> str:
    d = posixpath.dirname(path)
    return "" if d in (".", "/") else d


# --------------------------------------------------------------------------- #
# EPUB reading
# --------------------------------------------------------------------------- #
@dataclass
class ManifestItem:
    id: str
    href: str            # zip path
    media_type: str
    properties: str = ""


class EpubPackage:
    """Read-only view over an EPUB archive."""

    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            self.zf = zipfile.ZipFile(self.path, "r")
        except (zipfile.BadZipFile, OSError) as exc:
            raise CorruptFileError(f"无法作为 ZIP/EPUB 打开：{exc}") from exc
        self.names = self.zf.namelist()
        self._lower = {n.lower(): n for n in self.names}
        if "mimetype" not in self.names:
            raise CorruptFileError("缺少 mimetype 文件，不是有效的 EPUB。")
        mt = self.read_bytes("mimetype").decode("ascii", "replace").strip()
        if mt != "application/epub+zip":
            raise CorruptFileError(f"mimetype 内容不是 application/epub+zip：{mt[:60]}")
        self._check_encryption()

        container = self.read_bytes("META-INF/container.xml")
        try:
            croot = ET.fromstring(container)
        except ET.ParseError as exc:
            raise CorruptFileError(f"META-INF/container.xml 无法解析：{exc}") from exc
        rootfile = None
        for el in croot.iter():
            if ln(el.tag) == "rootfile":
                rootfile = el
                break
        if rootfile is None or not rootfile.attrib.get("full-path"):
            raise CorruptFileError("container.xml 中未找到 rootfile。")
        self.opf_path = rootfile.attrib["full-path"].replace("\\", "/").lstrip("/")
        self.opf_dir = zip_dir(self.opf_path)
        try:
            self.opf_root = ET.fromstring(self.read_bytes(self.opf_path))
        except ET.ParseError as exc:
            raise CorruptFileError(f"OPF 无法解析：{exc}") from exc
        self.opf_version = self.opf_root.attrib.get("version", "")
        self.manifest: Dict[str, ManifestItem] = {}
        self.manifest_by_path: Dict[str, ManifestItem] = {}
        self.spine_ids: List[str] = []
        self.spine_toc_id: Optional[str] = None
        self._parse_opf_structure()
        self.metadata = self._parse_metadata()
        self.cover_zip_path = self._find_cover()
        self.toc = self._load_toc()

    # -- zip helpers ------------------------------------------------------- #
    def has(self, name: str) -> bool:
        return name in self.names or name.lower() in self._lower

    def _actual_name(self, name: str) -> str:
        if name in self.names:
            return name
        return self._lower.get(name.lower(), name)

    def read_bytes(self, name: str) -> bytes:
        actual = self._actual_name(name)
        if actual not in self.names:
            raise CorruptFileError(f"EPUB 缺少文件：{name}")
        try:
            return self.zf.read(actual)
        except (KeyError, zipfile.BadZipFile, OSError) as exc:
            raise CorruptFileError(f"读取 EPUB 条目失败 {name}：{exc}") from exc

    def read_text(self, name: str) -> str:
        return self.read_bytes(name).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self.zf.close()
        except Exception:
            pass

    def _check_encryption(self) -> None:
        enc_name = next((n for n in self.names if n.lower() == "meta-inf/encryption.xml"), None)
        if not enc_name:
            return
        try:
            root = ET.fromstring(self.read_bytes(enc_name))
        except ET.ParseError:
            return
        for el in root.iter():
            if ln(el.tag) != "EncryptionMethod":
                continue
            alg = (el.attrib.get("Algorithm") or "").lower()
            # IDPF/Adobe font obfuscation is not DRM; everything else blocks reading
            if any(tok in alg for tok in ("embedding", "obfuscation", "ns.adobe.com/pdf/enc")):
                continue
            raise DRMProtectedError(
                "该 EPUB 带有加密/DRM 保护（META-INF/encryption.xml），本项目不尝试绕过。"
            )

    # -- OPF parsing ------------------------------------------------------- #
    def _parse_opf_structure(self) -> None:
        for el in self.opf_root:
            name = ln(el.tag)
            if name == "manifest":
                for item in el:
                    if ln(item.tag) != "item":
                        continue
                    iid = item.attrib.get("id", "")
                    href = item.attrib.get("href", "")
                    if not iid or not href:
                        continue
                    try:
                        zpath = resolve_href(self.opf_dir, href)
                    except CorruptFileError:
                        continue
                    mi = ManifestItem(iid, zpath, item.attrib.get("media-type", ""), item.attrib.get("properties", ""))
                    self.manifest[iid] = mi
                    self.manifest_by_path[zpath] = mi
            elif name == "spine":
                self.spine_toc_id = el.attrib.get("toc")
                for ref in el:
                    if ln(ref.tag) == "itemref" and ref.attrib.get("idref"):
                        self.spine_ids.append(ref.attrib["idref"])

    def spine_items(self) -> List[ManifestItem]:
        out: List[ManifestItem] = []
        for sid in self.spine_ids:
            mi = self.manifest.get(sid)
            if mi and mi.href not in [x.href for x in out]:
                out.append(mi)
        if not out:
            raise CorruptFileError("EPUB spine 为空或没有有效内容文档。")
        return out

    def _parse_metadata(self) -> BookMetadata:
        meta = BookMetadata()
        meta_el = None
        for child in self.opf_root:
            if ln(child.tag) == "metadata":
                meta_el = child
                break
        if meta_el is None:
            return meta
        creator_refines: Dict[str, Dict[str, str]] = {}
        creators: List[Tuple[str, str, str]] = []  # id, name, role
        series = ""
        series_index = ""
        cover_id = ""
        for el in meta_el.iter():
            name = ln(el.tag)
            text = (el.text or "").strip()
            if el.tag.startswith("{" + DC_NS + "}") or name in {"title", "creator", "contributor", "publisher", "date", "description", "subject", "identifier", "language", "rights", "source"}:
                if name == "title" and text and not meta.title:
                    meta.title = normalize_ws(text)
                elif name == "creator" and text:
                    role = None
                    for k, v in el.attrib.items():
                        if ln(k) == "role":
                            role = v
                    creators.append((el.attrib.get("id", ""), normalize_ws(text), role or ""))
                elif name == "contributor" and text:
                    meta.contributors.append(normalize_ws(text))
                elif name == "publisher" and text and not meta.publisher:
                    meta.publisher = normalize_ws(text)
                elif name == "date" and text and not meta.published_date:
                    meta.published_date = normalize_ws(text)
                elif name == "description" and text and not meta.comments:
                    meta.comments = normalize_ws(strip_tags(text))
                elif name == "subject" and text and text not in meta.tags:
                    meta.tags.append(normalize_ws(text))
                elif name == "identifier" and text:
                    self._ingest_identifier(meta, el.attrib, text)
                elif name == "language" and text and not meta.language:
                    meta.language = normalize_ws(text)
                elif name == "rights" and text and not meta.rights:
                    meta.rights = normalize_ws(text)
                elif name == "source" and text and not meta.source:
                    meta.source = normalize_ws(text)
                continue
            # OPF <meta> elements
            if name == "meta":
                if el.attrib.get("name") == "cover":
                    cover_id = el.attrib.get("content", "")
                elif el.attrib.get("name") == "calibre:series":
                    series = el.attrib.get("content", "") or text
                elif el.attrib.get("name") == "calibre:series_index":
                    series_index = el.attrib.get("content", "") or text
                prop = el.attrib.get("property", "")
                refines = el.attrib.get("refines", "").lstrip("#")
                if prop in {"role", "file-as", "title-type"} and refines:
                    creator_refines.setdefault(refines, {})[prop] = (el.attrib.get("content", "") or text).strip()
                if prop == "belongs-to-collection" and not series:
                    series = el.attrib.get("content", "") or text
                if prop == "group-position" and not series_index:
                    series_index = el.attrib.get("content", "") or text
        authors = []
        for cid, cname, role in creators:
            if role in ("", "aut", "author"):
                if cname not in authors:
                    authors.append(cname)
        if not authors and creators:
            authors = [c[1] for c in creators]
        meta.authors = authors
        for cid, cname, _ in creators:
            file_as = creator_refines.get(cid, {}).get("file-as")
            if file_as and cname == (authors[0] if authors else None):
                meta.author_sort = file_as
                break
        if not meta.author_sort and meta.authors:
            meta.author_sort = sort_author_name(meta.authors[0])
        meta.series = normalize_ws(series)
        meta.series_index = normalize_ws(str(series_index))
        self._cover_id_in_opf = cover_id
        if cover_id and cover_id in self.manifest and not meta.cover:
            meta.cover = self.manifest[cover_id].href
        return meta

    def _ingest_identifier(self, meta: BookMetadata, attrib: Dict[str, str], text: str) -> None:
        scheme = ""
        for k, v in attrib.items():
            if ln(k) in ("scheme", "id"):
                scheme = (v or "").strip()
        up = text.strip()
        candidate = up
        for prefix in ("urn:isbn:", "isbn:", "ISBN:"):
            if candidate.lower().startswith(prefix.lower()):
                candidate = candidate[len(prefix):]
                break
        norm = normalize_isbn(candidate)
        if len(norm) in (10, 13) and re.fullmatch(r"\d{9}[\dX]|\d{13}", norm):
            if is_valid_isbn13(norm) or is_valid_isbn10(norm):
                if not meta.isbn:
                    meta.isbn = norm
                meta.identifiers.setdefault("ISBN", norm)
                return
        key = scheme or "id"
        if key and up:
            meta.identifiers.setdefault(key, up)

    def _find_cover(self) -> Optional[str]:
        # 1) EPUB3 cover-image manifest property
        for mi in self.manifest.values():
            if "cover-image" in (mi.properties or "").split() and mi.href in self.names:
                return mi.href
        # 2) EPUB2 <meta name="cover">
        cid = getattr(self, "_cover_id_in_opf", "")
        if cid and cid in self.manifest:
            mi = self.manifest[cid]
            if mi.href in self.names and not mi.media_type.endswith("xhtml+xml"):
                return mi.href
        # 3) guide <reference type="cover">
        for el in self.opf_root.iter():
            if ln(el.tag) == "reference" and (el.attrib.get("type", "").lower() == "cover"):
                href = el.attrib.get("href", "")
                if not href:
                    continue
                try:
                    zp = resolve_href(self.opf_dir, href)
                except CorruptFileError:
                    continue
                if zp in self.names and not zp.lower().endswith((".xhtml", ".html", ".htm")):
                    return zp
                if zp in self.names:
                    try:
                        dom = htmldom.parse_html(self.read_text(zp))
                        for img in htmldom.iter_elements(dom, {"img", "image"}):
                            src = img.attr("src") or img.attr("xlink:href") or img.attr("href")
                            if src:
                                cand = resolve_href(zip_dir(zp), src)
                                if cand in self.names:
                                    return cand
                    except Exception:
                        pass
        return None

    # -- navigation -------------------------------------------------------- #
    def _load_toc(self) -> List[TocNode]:
        nav = None
        for mi in self.manifest.values():
            if "nav" in (mi.properties or "").split():
                nav = mi
                break
        if nav and nav.href in self.names:
            try:
                toc = parse_nav_document(self.read_text(nav.href), zip_dir(nav.href))
                if toc:
                    return toc
            except Exception:
                pass
        ncx = None
        if self.spine_toc_id and self.spine_toc_id in self.manifest:
            ncx = self.manifest[self.spine_toc_id]
        if ncx is None:
            for mi in self.manifest.values():
                if mi.media_type == "application/x-dtbncx+xml":
                    ncx = mi
                    break
        if ncx and ncx.href in self.names:
            try:
                return parse_ncx(self.read_text(ncx.href), zip_dir(ncx.href))
            except Exception:
                return []
        return []


def sort_author_name(name: str) -> str:
    """Heuristic author sort: 'First Last' -> 'Last, First'; CJK names unchanged."""
    name = normalize_ws(name)
    if not name:
        return ""
    if re.search(r"[\u3400-\u9fff]", name):
        return name
    if "," in name:
        return name
    parts = name.split()
    if len(parts) >= 2:
        return parts[-1] + ", " + " ".join(parts[:-1])
    return name


def parse_nav_document(html: str, base_dir: str) -> List[TocNode]:
    dom = htmldom.parse_html(html)
    nav_node = None
    for el in htmldom.iter_elements(dom, {"nav"}):
        etype = (el.attr("epub:type") + " " + el.attr("role")).lower()
        if "toc" in etype or "doc-toc" in etype:
            nav_node = el
            break
    if nav_node is None:
        return []
    ol = None
    for c in nav_node.children:
        if c.tag == "ol":
            ol = c
            break
    if ol is None:
        ol = htmldom.find_first(nav_node, ["ol"])
    if ol is None:
        return []

    def walk_ol(node, depth: int, parent_dir: str) -> List[TocNode]:
        out: List[TocNode] = []
        for li in [c for c in node.children if c.tag == "li"]:
            a = None
            child_ol = None
            for c in li.children:
                if c.tag == "ol" and child_ol is None:
                    child_ol = c
                elif a is None and c.tag in ("a", "span"):
                    # first anchor/span before nested list
                    if child_ol is None:
                        a = c
            if a is None:
                # anchor may be wrapped in a div
                for c in li.children:
                    if c.tag == "ol":
                        break
                    found = htmldom.find_first(c, ["a"])
                    if found is not None:
                        a = found
                        break
            label = normalize_ws(htmldom.text_content(a)) if a is not None else ""
            href = a.attr("href") if a is not None else ""
            if not label and not href and child_ol is None:
                continue
            if href:
                frag = href.split("#", 1)[1] if "#" in href else ""
                try:
                    target = resolve_href(parent_dir, href)
                except CorruptFileError:
                    target = ""
            else:
                frag, target = "", ""
            node_out = TocNode(label=label, href=target, depth=depth, fragment=frag)
            if child_ol is not None:
                # every href in the nav document is relative to that document
                node_out.children = walk_ol(child_ol, depth + 1, parent_dir)
            out.append(node_out)
        return out

    return walk_ol(ol, 0, base_dir)


def parse_ncx(xml_text: str, base_dir: str) -> List[TocNode]:
    root = ET.fromstring(xml_text.encode("utf-8"))
    nav_map = None
    for el in root.iter():
        if ln(el.tag) == "navMap":
            nav_map = el
            break
    if nav_map is None:
        return []

    def walk(parent, depth: int, parent_dir: str) -> List[TocNode]:
        out: List[TocNode] = []
        for np in parent:
            if ln(np.tag) != "navPoint":
                continue
            label = ""
            src = ""
            for c in np:
                if ln(c.tag) == "navLabel":
                    for t in c:
                        if ln(t.tag) == "text":
                            label = normalize_ws("".join(t.itertext()))
                elif ln(c.tag) == "content":
                    src = c.attrib.get("src", "")
            frag = src.split("#", 1)[1] if "#" in src else ""
            try:
                target = resolve_href(parent_dir, src) if src else ""
            except CorruptFileError:
                target = ""
            node = TocNode(label=label, href=target, depth=depth, fragment=frag)
            # NCX content srcs are all relative to the NCX document directory
            node.children = walk(np, depth + 1, parent_dir)
            out.append(node)
        return out

    return walk(nav_map, 0, base_dir)


# --------------------------------------------------------------------------- #
# EPUB writing
# --------------------------------------------------------------------------- #
def _opf_href(zpath: str, opf_dir: str) -> str:
    if not opf_dir or opf_dir == ".":
        return zpath
    return posixpath.relpath(zpath, opf_dir)


def _xml_attr(value: str) -> str:
    return xml_escape(value or "", {'"': "&quot;"})


def _manifest_id(prefix: str, index: int) -> str:
    return f"{prefix}{index:04d}"


def _toc_to_html_nodes(nodes: List[TocNode], nav_dir: str) -> str:
    if not nodes:
        return ""
    parts = ["<ol>"]
    for n in nodes:
        label = xml_escape(n.label or "Untitled")
        if n.href:
            href = _opf_href(n.href, nav_dir)
            if n.fragment:
                href += "#" + n.fragment
            head = f'<a href="{_xml_attr(href)}">{label}</a>'
        else:
            head = f"<span>{label}</span>"
        parts.append("<li>" + head)
        if n.children:
            parts.append(_toc_to_html_nodes(n.children, nav_dir))
        parts.append("</li>")
    parts.append("</ol>")
    return "".join(parts)


def _toc_to_ncx(nodes: List[TocNode], nav_dir: str, counter: List[int], depth: int = 1) -> str:
    out: List[str] = []
    for n in nodes:
        counter[0] += 1
        order = counter[0]
        src = ""
        if n.href:
            src = _opf_href(n.href, nav_dir) + ("#" + n.fragment if n.fragment else "")
        out.append(
            f'<navPoint id="navPoint-{order}" playOrder="{order}">'
            f"<navLabel><text>{xml_escape(n.label or 'Untitled')}</text></navLabel>"
            f'<content src="{_xml_attr(src)}"/>'
        )
        if n.children:
            out.append(_toc_to_ncx(n.children, nav_dir, counter, depth + 1))
        out.append("</navPoint>")
    return "".join(out)


def _toc_depth(nodes: List[TocNode]) -> int:
    return max((1 + _toc_depth(n.children) for n in nodes), default=1)


def _cover_nav_placeholder() -> str:
    return ""


def build_epub(
    dest: Path,
    docs: List[Tuple[str, bytes]],
    resources: Dict[str, bytes],
    metadata: BookMetadata,
    toc: List[TocNode],
    *,
    opf_dir: str = "OEBPS",
    cover_zip_path: Optional[str] = None,
    cover_bytes: Optional[bytes] = None,
    language: str = "zh",
) -> Path:
    """Write a fresh, reflowable EPUB 3 package with an NCX compatibility TOC.

    docs: [(zip_path, xhtml_bytes)] in spine order, hrefs must be inside zip root.
    resources: {zip_path: bytes} excluding docs and navigation files.
    toc: nodes whose hrefs are final zip paths (or empty for unlinked groups).
    """
    if not docs:
        raise ValueError("build_epub requires at least one document")
    opf_dir = (opf_dir or "OEBPS").strip("/").replace("\\", "/") or "OEBPS"
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)

    uid_src = f"ebs:{metadata.title}|{metadata.isbn}|{metadata.source}|{len(docs)}"
    book_uuid = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, uid_src))
    lang = language or metadata.language or "zh"
    title = metadata.title or "Untitled"

    # Pick collision-free navigation paths inside opf_dir
    used = {d[0] for d in docs} | set(resources.keys())
    nav_path = f"{opf_dir}/nav.xhtml"
    ncx_path = f"{opf_dir}/toc.ncx"
    n = 2
    while nav_path in used:
        nav_path = f"{opf_dir}/nav_ebs_{n}.xhtml"
        n += 1
    used.add(nav_path)
    n = 2
    while ncx_path in used:
        ncx_path = f"{opf_dir}/toc_ebs_{n}.ncx"
        n += 1
    used.add(ncx_path)

    res = dict(resources)
    if cover_zip_path and cover_bytes and cover_zip_path not in res:
        res[cover_zip_path] = cover_bytes
    if cover_zip_path and cover_zip_path not in res:
        cover_zip_path = None  # cover bytes unavailable -> do not claim a cover

    # ---- manifest ------------------------------------------------------- #
    manifest_lines: List[str] = []
    # cover image first (so its id is stable and easy to reference)
    if cover_zip_path:
        manifest_lines.append(
            f'<item id="cover-image" href="{_xml_attr(_opf_href(cover_zip_path, opf_dir))}" '
            f'media-type="{media_type_for(cover_zip_path)}" properties="cover-image"/>'
        )
    manifest_lines.append(
        f'<item id="nav" href="{_xml_attr(_opf_href(nav_path, opf_dir))}" '
        f'media-type="application/xhtml+xml" properties="nav"/>'
    )
    manifest_lines.append(
        f'<item id="ncx" href="{_xml_attr(_opf_href(ncx_path, opf_dir))}" media-type="application/x-dtbncx+xml"/>'
    )
    doc_ids: List[str] = []
    for i, (zpath, _) in enumerate(docs, 1):
        mid = _manifest_id("doc", i)
        doc_ids.append(mid)
        manifest_lines.append(
            f'<item id="{mid}" href="{_xml_attr(_opf_href(zpath, opf_dir))}" media-type="application/xhtml+xml"/>'
        )
    for i, zpath in enumerate(sorted(res.keys()), 1):
        if cover_zip_path and zpath == cover_zip_path:
            continue
        manifest_lines.append(
            f'<item id="{_manifest_id("res", i)}" href="{_xml_attr(_opf_href(zpath, opf_dir))}" '
            f'media-type="{media_type_for(zpath)}"/>'
        )

    # ---- navigation documents ------------------------------------------ #
    toc_html = _toc_to_html_nodes(toc, opf_dir)
    nav_doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" lang="{_xml_attr(lang)}" xml:lang="{_xml_attr(lang)}">\n'
        '<head><meta charset="utf-8"/><title>目录</title>'
        "<style>nav ol{list-style:none;padding-left:1em}nav a{text-decoration:none}</style></head>\n"
        f'<body><nav epub:type="toc" id="toc"><h1>目录</h1>{toc_html or "<ol></ol>"}</nav></body>\n</html>\n'
    )
    nav_toc = toc or [TocNode(label=title, href=docs[0][0])]
    counter = [0]
    ncx = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<ncx xmlns="{NCX_NS}" version="2005-1">\n'
        f'<head><meta name="dtb:uid" content="{_xml_attr(book_uuid)}"/>'
        f'<meta name="dtb:depth" content="{_toc_depth(nav_toc)}"/>'
        '<meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head>\n'
        f"<docTitle><text>{xml_escape(title)}</text></docTitle>\n"
        f"<navMap>{_toc_to_ncx(nav_toc, opf_dir, counter)}</navMap>\n</ncx>\n"
    )

    # ---- metadata ------------------------------------------------------- #
    md: List[str] = [f'<dc:identifier id="pub-id">{book_uuid}</dc:identifier>']
    md.append(f'<dc:title id="title-main">{xml_escape(title)}</dc:title>')
    md.append('<meta refines="#title-main" property="title-type">main</meta>')
    if metadata.isbn:
        isbn_val = "urn:isbn:" + metadata.isbn
        md.append(f'<dc:identifier id="isbn">{xml_escape(isbn_val)}</dc:identifier>')
    for key, val in metadata.identifiers.items():
        if key.upper() == "ISBN" or not val or val == metadata.isbn:
            continue
        md.append(f'<dc:identifier id="id-{xml_escape(re.sub(r"[^A-Za-z0-9_-]", "-", key))}">{xml_escape(str(val))}</dc:identifier>')
    authors = metadata.authors or []
    for i, author in enumerate(authors, 1):
        md.append(f'<dc:creator id="creator{i:02d}">{xml_escape(author)}</dc:creator>')
        md.append(f'<meta refines="#creator{i:02d}" property="role" scheme="marc:relators">aut</meta>')
        sort_name = metadata.author_sort if i == 1 and metadata.author_sort else sort_author_name(author)
        if sort_name:
            md.append(f'<meta refines="#creator{i:02d}" property="file-as">{xml_escape(sort_name)}</meta>')
    for name in metadata.contributors:
        md.append(f"<dc:contributor>{xml_escape(name)}</dc:contributor>")
    md.append(f"<dc:language>{xml_escape(lang)}</dc:language>")
    if metadata.publisher:
        md.append(f"<dc:publisher>{xml_escape(metadata.publisher)}</dc:publisher>")
    if metadata.published_date:
        md.append(f"<dc:date>{xml_escape(metadata.published_date)}</dc:date>")
    if metadata.comments:
        md.append(f"<dc:description>{xml_escape(metadata.comments)}</dc:description>")
    for tag in metadata.tags:
        md.append(f"<dc:subject>{xml_escape(tag)}</dc:subject>")
    if metadata.rights:
        md.append(f"<dc:rights>{xml_escape(metadata.rights)}</dc:rights>")
    if metadata.source:
        md.append(f"<dc:source>{xml_escape(metadata.source)}</dc:source>")
    if metadata.series:
        md.append(f'<meta name="calibre:series" content="{_xml_attr(metadata.series)}"/>')
        if metadata.series_index:
            md.append(f'<meta name="calibre:series_index" content="{_xml_attr(metadata.series_index)}"/>')
    from datetime import datetime, timezone as _tz

    modified = datetime.now(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    md.append(f'<meta property="dcterms:modified">{modified}</meta>')
    if cover_zip_path:
        md.append('<meta name="cover" content="cover-image"/>')

    spine = "".join(f'<itemref idref="{mid}"/>' for mid in doc_ids)
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<package xmlns="{OPF_NS}" version="3.0" unique-identifier="pub-id" xml:lang="{_xml_attr(lang)}">\n'
        f'<metadata xmlns:dc="{DC_NS}">\n' + "\n".join(md) + "\n</metadata>\n"
        "<manifest>\n" + "\n".join(manifest_lines) + "\n</manifest>\n"
        f'<spine toc="ncx">{spine}</spine>\n'
        "</package>\n"
    )
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<container version="1.0" xmlns="{CONTAINER_NS}"><rootfiles>'
        f'<rootfile full-path="{_xml_attr(opf_dir + "/content.opf")}" media-type="application/oebps-package+xml"/>'
        "</rootfiles></container>\n"
    )

    # ---- zip ------------------------------------------------------------ #
    # Do not overwrite anything outside our staging: dest is a staging path,
    # final copies always use unique names.
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    if tmp.exists():
        tmp.unlink()
    fixed_date = (2020, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zi = zipfile.ZipInfo("mimetype", fixed_date)
        zi.compress_type = zipfile.ZIP_STORED
        zi.external_attr = 0o644 << 16
        zf.writestr(zi, b"application/epub+zip")

        def put(name: str, data: bytes) -> None:
            info = zipfile.ZipInfo(name, fixed_date)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)

        put("META-INF/container.xml", container.encode("utf-8"))
        put(f"{opf_dir}/content.opf", opf.encode("utf-8"))
        put(nav_path, nav_doc.encode("utf-8"))
        put(ncx_path, ncx.encode("utf-8"))
        for zpath, data in docs:
            put(zpath, data)
        for zpath, data in sorted(res.items()):
            put(zpath, data)
    if dest.exists():
        dest.unlink()
    tmp.replace(dest)
    return dest


def validate_epub_structure(path: Path) -> Dict[str, Any]:
    """Minimal structural read used by validator/tests; raises on corruption."""
    pkg = EpubPackage(Path(path))
    try:
        spine = pkg.spine_items()
        return {
            "opf_path": pkg.opf_path,
            "nav_count": len(pkg.toc),
            "spine_count": len(spine),
            "cover": pkg.cover_zip_path,
            "title": pkg.metadata.title,
            "authors": pkg.metadata.authors,
        }
    finally:
        pkg.close()
