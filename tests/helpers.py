"""Synthetic, fully legal ebook fixtures used by the automated tests.

No copyrighted or DRM-protected material is required.  EPUB fixtures are built
with an independent minimal writer (not the production builder) so tests do
not merely validate the builder against itself.
"""

from __future__ import annotations

import html
import random
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence
from xml.sax.saxutils import escape as xml_escape

NAMES = ["Alice Example", "Bob Sample", "Cara Test", "Dorian Mock", "Elena Fixture"]
WORDS = ["lantern", "harbor", "compass", "orchard", "cipher", "meadow", "signal", "archive", "river", "tower", "garden", "vessel"]
ADJECTIVES = ["quiet", "ancient", "copper", "hidden", "restless", "silver", "distant", "patient", "clever", "wandering"]
_VERBS = ["discovered", "sketched", "questioned", "remembered", "abandoned", "repaired", "measured", "followed",
          "described", "collected", "imagined", "polished", "delivered", "concealed", "translated", "compared"]
_PLACES = ["observatory", "marketplace", "boathouse", "courtyard", "footbridge", "greenhouse", "railway", "quarry",
           "library", "lighthouse", "workshop", "station", "terrace", "cellar", "pier", "meadow"]
_THINGS = ["notebook", "key", "blueprint", "photograph", "parcel", "compass", "violin", "ledger", "map", "bicycle",
           "clock", "bottle", "letter", "painting", "carpet", "telescope"]
_PEOPLE = ["miller", "cartographer", "botanist", "watchmaker", "librarian", "sailor", "archivist", "painter",
           "engineer", "gardener", "merchant", "teacher", "pilot", "carpenter"]
_QUALITIES = ["meticulous", "stubborn", "cheerful", "suspicious", "generous", "absent-minded", "practical",
              "imaginative", "cautious", "energetic"]
_TIMES = ["before dawn", "after lunch", "at midnight", "on Tuesday", "during the storm", "in October",
          "after the ceremony", "before the tide turned", "at noon", "near the end of winter"]
_OPENERS = ["Nobody expected that", "It happened that", "A neighbour mentioned that", "The record shows that",
            "Somebody whispered that", "We later learned that", "The children insisted that", "The old map claimed that"]


def isbn13(prefix12: str) -> str:
    total = sum((1 if i % 2 == 0 else 3) * int(d) for i, d in enumerate(prefix12[:12]))
    return prefix12[:12] + str((10 - total % 10) % 10)


def make_png(width: int = 60, height: int = 90, rgb=(40, 90, 140), noise: bool = False) -> bytes:
    """Create a valid PNG using only the standard library.

    noise=True gives incompressible pixel data so covers exceed image-size
    thresholds, mimicking real artwork.
    """
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    rng = random.Random(sum(rgb) * 131 + width * 17 + height)
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            if noise:
                # deterministic pseudo-random colour with a smooth gradient bias
                row += bytes(((rgb[0] + (x * 3 + rng.randrange(80)) % 256) % 256,
                              (rgb[1] + (y * 5 + rng.randrange(80)) % 256) % 256,
                              (rgb[2] + rng.randrange(120)) % 256))
            else:
                row += bytes(rgb)
        rows.append(bytes(row))
    raw = b"".join(rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def _paragraphs(book_no: int, chapter_no: int, title: str, seed: int, n_para: int = 3, n_sent: int = 5) -> List[str]:
    """Generate varied, deterministic filler prose with unique per-chapter markers.

    Sentences are assembled from large random word pools (not one repeated
    template) so different books do not share long n-grams and trip duplicate
    or cross-contamination checks.
    """
    rng = random.Random(seed)
    out: List[str] = []
    for p in range(n_para):
        sentences = []
        for s in range(n_sent):
            token = f"marker{book_no}x{chapter_no}y{p}z{s}"
            who = rng.choice(_PEOPLE)
            verb = rng.choice(_VERBS)
            thing = rng.choice(_THINGS)
            place = rng.choice(_PLACES)
            adj = rng.choice(_QUALITIES)
            when = rng.choice(_TIMES)
            opener = rng.choice(_OPENERS)
            sentences.append(
                f"{opener} {token}, {when} the {adj} {who} {verb} the {thing} {place}."
            )
        out.append(" ".join(sentences))
    return out


def default_books(n: int = 2) -> List[Dict[str, Any]]:
    books: List[Dict[str, Any]] = []
    for i in range(1, n + 1):
        title = f"The Example Book {i}" if n > 1 else "The Lone Example"
        author = NAMES[(i - 1) % len(NAMES)]
        chapters = [
            {"title": f"Chapter 1: Opening of Book {i}", "paragraphs": _paragraphs(i, 1, title, 100 * i + 1)},
            {"title": f"Chapter 2: Journey of Book {i}", "paragraphs": _paragraphs(i, 2, title, 100 * i + 2)},
        ]
        books.append({
            "title": title, "author": author, "isbn": isbn13(f"97800000{i:04d}"), "publisher": "Example Press",
            "year": str(2010 + i), "chapters": chapters, "cover": True, "seed": i, "book_no": i,
        })
    return books


def _xhtml(title: str, body: str, lang: str = "en") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="{lang}" xml:lang="{lang}">'
        f"<head><title>{html.escape(title)}</title></head><body>{body}</body></html>"
    )


def build_fixture_epub(
    path: Path,
    books: Optional[List[Dict[str, Any]]] = None,
    *,
    single: bool = False,
    collection_cover: bool = True,
    same_file: bool = False,
    encrypt_algorithm: Optional[str] = None,
    toc: bool = True,
    include_copyright: bool = True,
) -> Path:
    """Write an independent EPUB fixture and return its path."""
    path = Path(path)
    books = books if books is not None else default_books(1 if single else 2)
    n = len(books)
    isbn_counter = 0
    for b in books:
        if not b.get("isbn"):
            isbn_counter += 1
            b["isbn"] = isbn13(f"97800001{isbn_counter:05d}")
    cover_global = make_png(80, 120, (120, 30, 30))
    file_map: Dict[str, bytes] = {}
    book_docs: List[List[Dict[str, Any]]] = []
    cover_img_names: Dict[int, str] = {}

    for bi, b in enumerate(books, 1):
        docs: List[Dict[str, Any]] = []
        title = b["title"]
        author = b["author"]
        if b.get("cover", True):
            cname = f"images/book{bi}_cover.png"
            cbytes = make_png(95 + bi * 3, 140, (30 * bi % 255, 80 + 20 * bi, 160 - 15 * bi), noise=True)
            file_map[cname] = cbytes
            cover_img_names[bi] = cname
            img_tag = f'<div class="cover"><img src="../{cname}" alt="{html.escape(title)} cover"/></div>'
        else:
            img_tag = ""
        copyright_html = ""
        if b.get("copyright", include_copyright):
            copyright_html = (
                f'<p class="copyright">Copyright © {b.get("year", "2020")} {html.escape(author)}. All rights reserved.</p>'
                f'<p class="isbn">ISBN {b["isbn"]}</p>'
                f'<p class="publisher">Published by {b.get("publisher", "Example Press")}</p>'
            )
        if same_file:
            body_parts = [f'<section class="book" id="b{bi}">{img_tag}<h1>{html.escape(title)}</h1>'
                          f'<p class="author">by {html.escape(author)}</p>{copyright_html}']
            for ci, ch in enumerate(b["chapters"], 1):
                paras = "".join(f"<p>{html.escape(p)}</p>" for p in ch["paragraphs"])
                body_parts.append(f'<section class="chapter" id="b{bi}c{ci}"><h2>{html.escape(ch["title"])}</h2>{paras}</section>')
            body_parts.append("</section>")
            href = f"text/book{bi}.xhtml"
            file_map[f"OEBPS/{href}"] = _xhtml(title, "".join(body_parts)).encode("utf-8")
            docs.append({"type": "bookfile", "href": href, "frag": f"b{bi}", "title": title})
            for ci, ch in enumerate(b["chapters"], 1):
                docs.append({"type": "chapter", "href": href, "frag": f"b{bi}c{ci}", "title": ch["title"]})
        else:
            title_href = f"text/book{bi}_title.xhtml"
            tbody = f'{img_tag}<h1>{html.escape(title)}</h1><p class="author">by {html.escape(author)}</p>{copyright_html}'
            file_map[f"OEBPS/{title_href}"] = _xhtml(title + " - Title Page", tbody).encode("utf-8")
            docs.append({"type": "title", "href": title_href, "frag": "", "title": title})
            for ci, ch in enumerate(b["chapters"], 1):
                ch_href = f"text/book{bi}_ch{ci}.xhtml"
                paras = "".join(f"<p>{html.escape(p)}</p>" for p in ch["paragraphs"])
                cbody = f'<h2 id="ch{ci}">{html.escape(ch["title"])}</h2>{paras}'
                file_map[f"OEBPS/{ch_href}"] = _xhtml(ch["title"], cbody).encode("utf-8")
                docs.append({"type": "chapter", "href": ch_href, "frag": "", "title": ch["title"]})
        book_docs.append(docs)

    # CSS
    file_map["OEBPS/styles/style.css"] = b"body{font-family:serif;line-height:1.5}h1,h2{text-align:center}.author{text-align:center}\n"

    # Navigation (only if toc enabled)
    book_titles = []
    if toc:
        nav_items = []
        ncx_points = []
        order = 0
        for bi, docs in enumerate(book_docs, 1):
            top = docs[0]
            top_href = top["href"] + (("#" + top["frag"]) if top.get("frag") else "")
            top_label = books[bi - 1]["title"]
            book_titles.append(top_label)
            ch_items = []
            for d in docs[1:]:
                if d["type"] != "chapter":
                    continue
                ch_href = d["href"] + (("#" + d["frag"]) if d.get("frag") else "")
                ch_items.append(f'<li><a href="{html.escape(ch_href)}">{html.escape(d["title"])}</a></li>')
                order += 1
                ncx_points.append(
                    (order, d["title"], ch_href)
                )
            nested = ("<ol>" + "".join(ch_items) + "</ol>") if ch_items else ""
            nav_items.append(f'<li><a href="{html.escape(top_href)}">{html.escape(top_label)}</a>{nested}</li>')
            order += 1
            ncx_points.append((order, top_label, top_href))
        nav_body = '<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>' + "".join(nav_items) + "</ol></nav>"
        file_map["OEBPS/nav.xhtml"] = _xhtml("Contents", nav_body).encode("utf-8")
        # proper hierarchy NCX
        nav_play = [0]
        ncx_children = []
        for bi, docs in enumerate(book_docs, 1):
            top = docs[0]
            top_href = top["href"] + (("#" + top["frag"]) if top.get("frag") else "")
            nav_play[0] += 1
            top_order = nav_play[0]
            kid_xml = []
            for d in docs[1:]:
                if d["type"] != "chapter":
                    continue
                ch_href = d["href"] + (("#" + d["frag"]) if d.get("frag") else "")
                nav_play[0] += 1
                kid_xml.append(
                    f'<navPoint id="np{nav_play[0]}" playOrder="{nav_play[0]}"><navLabel><text>{xml_escape(d["title"])}</text></navLabel>'
                    f'<content src="{xml_escape(ch_href)}"/></navPoint>'
                )
            ncx_children.append(
                f'<navPoint id="np{top_order}" playOrder="{top_order}"><navLabel><text>{xml_escape(books[bi - 1]["title"])}</text></navLabel>'
                f'<content src="{xml_escape(top_href)}"/>{"".join(kid_xml)}</navPoint>'
            )
        ncx = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            '<head><meta name="dtb:uid" content="urn:uuid:fixture"/></head>'
            f'<docTitle><text>Fixture</text></docTitle><navMap>{"".join(ncx_children)}</navMap></ncx>'
        )
        file_map["OEBPS/toc.ncx"] = ncx.encode("utf-8")

    # OPF
    uid = "urn:uuid:fixture-" + str(abs(hash((tuple(b["title"] for b in books), n))))[:12]
    meta_title = books[0]["title"] if single else "Omnibus Collection"
    meta_author = books[0]["author"] if single else "Various Authors"
    manifest = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>' if toc else "",
        '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>' if toc else "",
        '<item id="css" href="styles/style.css" media-type="text/css"/>',
    ]
    manifest_items = [m for m in manifest if m]
    if collection_cover:
        file_map["OEBPS/images/cover.png"] = cover_global
        manifest_items.append('<item id="cover-img" href="images/cover.png" media-type="image/png" properties="cover-image"/>')
    doc_no = 0
    seen_hrefs = set()
    for docs in book_docs:
        for d in docs:
            if d["href"] in seen_hrefs:
                continue
            seen_hrefs.add(d["href"])
            doc_no += 1
            manifest_items.append(f'<item id="doc{doc_no}" href="{d["href"]}" media-type="application/xhtml+xml"/>')
    for bi, cname in cover_img_names.items():
        manifest_items.append(f'<item id="bookcover{bi}" href="{cname}" media-type="image/png"/>')

    def _href_from_opf(zpath: str) -> str:
        return zpath[len("OEBPS/"):] if zpath.startswith("OEBPS/") else zpath

    # above cover entries were written without OEBPS prefix in file_map but hrefs inside OPF are relative to OEBPS
    # fix: all manifest h refs are already relative to OEBPS; cover files live under OEBPS/images
    spine = "".join(f'<itemref idref="doc{i}"/>' for i in range(1, doc_no + 1))
    cover_meta = '<meta name="cover" content="cover-img"/>' if collection_cover else ""
    series_meta = "" if not single else '<meta name="calibre:series" content="Example Series"/><meta name="calibre:series_index" content="2"/>'
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:identifier id="pub-id">{uid}</dc:identifier>'
        f'<dc:title>{xml_escape(meta_title)}</dc:title>'
        f'<dc:creator>{xml_escape(meta_author)}</dc:creator>'
        f'<dc:language>en</dc:language>'
        f'<dc:publisher>{xml_escape(books[0].get("publisher", "Example Press") if single else "Test House")}</dc:publisher>'
        f'<dc:date>{books[0].get("year", "2020") if single else "2024"}</dc:date>'
        '<dc:description>A synthetic test fixture.</dc:description>'
        '<dc:subject>Fiction</dc:subject><dc:subject>Testing</dc:subject>'
        '<dc:rights>Sample rights text.</dc:rights>'
        + (f'<dc:identifier id="isbn">urn:isbn:{books[0]["isbn"]}</dc:identifier>' if single else "")
        + series_meta
        + '<meta property="dcterms:modified">2024-01-01T00:00:00Z</meta>'
        + cover_meta + '</metadata>'
        f'<manifest>{"".join(manifest_items)}</manifest>'
        f'<spine toc="ncx">{spine}</spine>'
        '</package>'
    )
    file_map["OEBPS/content.opf"] = opf.encode("utf-8")
    # NOTE: for cover_img_names the href is "images/bookN_cover.png" relative to OEBPS
    # and file_map key currently lacks OEBPS/ prefix; normalise below.
    fixed: Dict[str, bytes] = {}
    for k, v in file_map.items():
        if k.startswith("OEBPS/") or k == "mimetype":
            fixed[k] = v
        else:
            fixed["OEBPS/" + k] = v

    container = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    fixed["META-INF/container.xml"] = container.encode("utf-8")
    if encrypt_algorithm:
        fixed["META-INF/encryption.xml"] = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
            'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
            f'<enc:EncryptedData><enc:EncryptionMethod Algorithm="{xml_escape(encrypt_algorithm)}"/>'
            '<enc:CipherData><enc:CipherReference URI="OEBPS/text/book1_title.xhtml"/></enc:CipherData>'
            '</enc:EncryptedData></encryption>'
        ).encode("utf-8")

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, "application/epub+zip")
        for name, data in fixed.items():
            if name == "mimetype":
                continue
            zf.writestr(name, data)
    return path


def build_fixture_txt(path: Path, books: Optional[List[Dict[str, Any]]] = None) -> Path:
    books = books if books is not None else default_books(2)
    parts: List[str] = ["The Omnibus Text Collection", "by Various Authors", ""]
    for b in books:
        parts += [f"Book {b.get('book_no', 1)}: {b['title']}", f"by {b['author']}", ""]
        parts += [f"Copyright © {b.get('year', '2020')} {b['author']}", f"ISBN {b['isbn']}",
                  f"Published by {b.get('publisher', 'Example Press')}", ""]
        for ch in b["chapters"]:
            parts.append(ch["title"])
            parts.append("")
            for para in ch["paragraphs"]:
                parts.append(para)
                parts.append("")
    path = Path(path)
    path.write_text("\n".join(parts), encoding="utf-8")
    return path


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_fixture_pdf(path: Path, books: Optional[List[Dict[str, Any]]] = None, single: bool = False) -> Path:
    """Write a simple text-layer PDF with one page per title/chapter block.

    Used to test the PDF -> Calibre reflow -> EPUB -> split path.  ASCII only.
    """
    books = books if books is not None else default_books(1 if single else 2)
    pages: List[List[str]] = []
    for bi, b in enumerate(books, 1):
        prefix = "" if single else f"Book {bi}: "
        pages.append([
            f"{prefix}{b['title']}",
            f"by {b['author']}",
            f"Copyright {b.get('year', '2020')} {b['author']}. All rights reserved.",
            f"ISBN {b['isbn']}",
            f"Published by {b.get('publisher', 'Example Press')}",
        ])
        for ch in b["chapters"]:
            lines = [ch["title"], ""]
            for para in ch["paragraphs"]:
                # wrap long paragraphs into short PDF lines
                words = para.split()
                line = ""
                for w in words:
                    if len(line) + len(w) + 1 > 88:
                        lines.append(line)
                        line = w
                    else:
                        line = (line + " " + w).strip()
                if line:
                    lines.append(line)
                lines.append("")
            pages.append(lines)

    objects: List[bytes] = []

    def add(obj: str) -> int:
        objects.append(obj.encode("latin-1", "replace"))
        return len(objects)

    font_id = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_id_placeholder = add("")  # reserve; filled later
    page_ids: List[int] = []
    for lines in pages:
        y = 760
        parts = ["BT", "/F1 9 Tf", f"50 {y} Td"]
        for line in lines[:75]:
            parts.append(f"({_pdf_escape(line)}) Tj")
            parts.append("0 -11 Td")
        parts.append("ET")
        stream = "\n".join(parts).encode("latin-1", "replace")
        content_id = add(f"<< /Length {len(stream)} >>\nstream\n" + stream.decode("latin-1") + "\nendstream")
        page_id = add(
            f"<< /Type /Page /Parent {pages_id_placeholder} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>"
        )
        page_ids.append(page_id)
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_id_placeholder - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("latin-1")
    catalog_id = add(f"<< /Type /Catalog /Pages {pages_id_placeholder} 0 R >>")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode("latin-1") + obj + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("latin-1")
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode("latin-1")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode("latin-1")
    path = Path(path)
    path.write_bytes(bytes(out))
    return path


def build_fixture_html(path: Path, books: Optional[List[Dict[str, Any]]] = None) -> Path:
    books = books if books is not None else default_books(2)
    body = []
    for b in books:
        body.append(f"<h1>Book {b.get('book_no', 1)}: {html.escape(b['title'])}</h1>")
        body.append(f"<p>by {html.escape(b['author'])}</p>")
        body.append(f"<p>Copyright © {b.get('year', '2020')} {html.escape(b['author'])}. All rights reserved.</p>")
        body.append(f"<p>ISBN {b['isbn']}</p><p>Published by {html.escape(b.get('publisher', 'Example Press'))}</p>")
        for ch in b["chapters"]:
            body.append(f"<h2>{html.escape(ch['title'])}</h2>")
            for para in ch["paragraphs"]:
                body.append(f"<p>{html.escape(para)}</p>")
    doc = ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>Omnibus HTML</title></head><body>"
           + "\n".join(body) + "</body></html>")
    path = Path(path)
    path.write_text(doc, encoding="utf-8")
    return path


def build_comic_collection_epub(path: Path, books: Optional[List[Dict[str, Any]]] = None) -> Path:
    """Write a comic-like collection EPUB whose first spine page is the collection cover.

    Each book has its own image-only cover page followed by a text title page
    and an extra image page, mirroring image-heavy comic EPUBs.  Collection
    metadata (title/creator/publisher/description/subject/rights) and the
    collection cover image are deliberately distinct from every book's own data
    so tests can prove none of them leak into split books.
    """
    path = Path(path)
    books = books if books is not None else default_books(2)
    n = len(books)
    files: Dict[str, bytes] = {}
    coll_cover = make_png(90, 130, (210, 20, 20), noise=True)
    files["OEBPS/images/collection_cover.png"] = coll_cover
    files["OEBPS/text/collection_cover.xhtml"] = _xhtml(
        "Collection Cover",
        '<div class="cover"><img src="../images/collection_cover.png" alt="collection cover"/></div>',
    ).encode("utf-8")
    manifest_items = [
        '<item id="coll-cover" href="text/collection_cover.xhtml" media-type="application/xhtml+xml"/>',
        '<item id="coll-cover-img" href="images/collection_cover.png" media-type="image/png" properties="cover-image"/>',
    ]
    spine_items = ['<itemref idref="coll-cover"/>']
    nav_items: List[str] = []
    ncx_points: List[str] = []
    order = 0
    for bi, b in enumerate(books, 1):
        title = b["title"]
        author = b["author"]
        cname = f"images/book{bi}_cover.png"
        files[f"OEBPS/{cname}"] = make_png(88 + bi * 2, 132, (25 * bi % 255, 90 + 15 * bi, 170 - 12 * bi), noise=True)
        p2name = f"images/book{bi}_page2.png"
        files[f"OEBPS/{p2name}"] = make_png(92 + bi, 134, (60 + 10 * bi, 30 * bi % 255, 120), noise=True)
        cover_href = f"text/book{bi}_cover.xhtml"
        files[f"OEBPS/{cover_href}"] = _xhtml(
            f"{title} cover",
            f'<div class="cover"><img src="../{cname}" alt="{html.escape(title)} cover"/></div>',
        ).encode("utf-8")
        p2_href = f"text/book{bi}_page2.xhtml"
        files[f"OEBPS/{p2_href}"] = _xhtml(
            f"{title} page 2",
            f'<div class="page"><img src="../{p2name}" alt="page 2"/></div>',
        ).encode("utf-8")
        label = f"Book {bi}: {title}"
        body = (
            f"<h1>{html.escape(label)}</h1><p class=\"author\">by {html.escape(author)}</p>"
            f"<p class=\"copyright\">Copyright © {b.get('year', '2020')} {html.escape(author)}. All rights reserved.</p>"
            f"<p class=\"isbn\">ISBN {b['isbn']}</p>"
            f"<p class=\"publisher\">Published by {html.escape(b.get('publisher', 'Example Press'))}.</p>"
            + "".join(
                f"<p>Comic {bi} panel {k} has enough narration words for reliable boundary detection and coverage checks.</p>"
                for k in range(1, 26)
            )
        )
        title_href = f"text/book{bi}_text.xhtml"
        files[f"OEBPS/{title_href}"] = _xhtml(label, body).encode("utf-8")
        manifest_items.append(f'<item id="b{bi}-cover" href="{cover_href}" media-type="application/xhtml+xml"/>')
        manifest_items.append(f'<item id="b{bi}-text" href="{title_href}" media-type="application/xhtml+xml"/>')
        manifest_items.append(f'<item id="b{bi}-page2" href="{p2_href}" media-type="application/xhtml+xml"/>')
        manifest_items.append(f'<item id="b{bi}-cover-img" href="{cname}" media-type="image/png"/>')
        manifest_items.append(f'<item id="b{bi}-page2-img" href="{p2name}" media-type="image/png"/>')
        spine_items.append(f'<itemref idref="b{bi}-cover"/>')
        spine_items.append(f'<itemref idref="b{bi}-text"/>')
        spine_items.append(f'<itemref idref="b{bi}-page2"/>')
        nav_items.append(f'<li><a href="{title_href}">{html.escape(label)}</a></li>')
        order += 1
        ncx_points.append(
            f'<navPoint id="np{order}" playOrder="{order}"><navLabel><text>{xml_escape(label)}</text></navLabel>'
            f'<content src="{title_href}"/></navPoint>'
        )
    files["OEBPS/nav.xhtml"] = _xhtml(
        "Contents",
        f'<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>{"".join(nav_items)}</ol></nav>',
    ).encode("utf-8")
    manifest_items.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
    files["OEBPS/toc.ncx"] = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        '<head><meta name="dtb:uid" content="urn:uuid:comic-fixture"/></head>'
        f'<docTitle><text>Comic Collection</text></docTitle><navMap>{"".join(ncx_points)}</navMap></ncx>'
    ).encode("utf-8")
    manifest_items.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="pub-id">urn:uuid:comic-collection-0001</dc:identifier>'
        '<dc:title>Omnibus Comics Collection</dc:title>'
        '<dc:creator>Various Comic Artists</dc:creator>'
        '<dc:language>en</dc:language>'
        '<dc:publisher>Comic House</dc:publisher>'
        '<dc:date>2024</dc:date>'
        '<dc:description>Collection level description must not leak.</dc:description>'
        '<dc:subject>Comics</dc:subject>'
        '<dc:rights>Collection rights must not leak.</dc:rights>'
        '<meta name="cover" content="coll-cover-img"/>'
        '</metadata>'
        f'<manifest>{"".join(manifest_items)}</manifest>'
        f'<spine toc="ncx">{"".join(spine_items)}</spine>'
        '</package>'
    )
    files["OEBPS/content.opf"] = opf.encode("utf-8")
    files["META-INF/container.xml"] = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        '</container>'
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, "application/epub+zip")
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def build_image_only_volume_collection_epub(
    path: Path,
    volumes: int = 3,
    pages_per_volume: int = 6,
    prefix: str = "名侦探柯南",
) -> Path:
    """Write an image-only manga-style omnibus with prefixed volume TOC labels.

    Every body page is a zero-word image page (as in real comic EPUBs) and the
    top-level NCX entries are ``<prefix> 卷1`` .. ``<prefix> 卷N``, each with a
    child entry.  This mirrors image-only collections whose volumes cannot be
    found by word-count or by leading ``第N卷``/``Book N`` TOC labels.
    """
    path = Path(path)
    files: Dict[str, bytes] = {}
    coll_cover = make_png(84, 120, (205, 15, 25), noise=True)
    files["OEBPS/images/collection_cover.png"] = coll_cover
    files["OEBPS/text/collection_cover.xhtml"] = _xhtml(
        "Collection Cover",
        '<div class="cover"><img src="../images/collection_cover.png" alt="collection cover"/></div>',
    ).encode("utf-8")
    manifest_items = [
        '<item id="coll-cover" href="text/collection_cover.xhtml" media-type="application/xhtml+xml"/>',
        '<item id="coll-cover-img" href="images/collection_cover.png" media-type="image/png" properties="cover-image"/>',
    ]
    spine_items = ['<itemref idref="coll-cover"/>']
    nav_items: List[str] = []
    ncx_points: List[str] = []
    order = 0
    for vi in range(1, volumes + 1):
        volume_label = f"{prefix} 卷{vi}"
        first_page_href = ""
        for pi in range(1, pages_per_volume + 1):
            img_name = f"images/v{vi}_p{pi}.png"
            files[f"OEBPS/{img_name}"] = make_png(
                78 + vi * 2, 112, ((vi * 53 + pi * 7) % 256, (vi * 29 + 80) % 256, (vi * 17 + pi * 11) % 256), noise=True,
            )
            page_href = f"text/v{vi}_p{pi}.xhtml"
            if not first_page_href:
                first_page_href = page_href
            files[f"OEBPS/{page_href}"] = _xhtml(
                f"{vi}-{pi}",
                f'<div class="page"><img src="../{img_name}" alt="page {pi}"/></div>',
            ).encode("utf-8")
            manifest_items.append(f'<item id="v{vi}-p{pi}" href="{page_href}" media-type="application/xhtml+xml"/>')
            manifest_items.append(f'<item id="v{vi}-i{pi}" href="{img_name}" media-type="image/png"/>')
            spine_items.append(f'<itemref idref="v{vi}-p{pi}"/>')
        order += 1
        parent_order = order
        order += 1
        ncx_points.append(
            f'<navPoint id="np{parent_order}" playOrder="{parent_order}"><navLabel><text>{xml_escape(volume_label)}</text></navLabel>'
            f'<content src="{first_page_href}"/>'
            f'<navPoint id="np{order}" playOrder="{order}"><navLabel><text>扉页</text></navLabel>'
            f'<content src="{first_page_href}"/></navPoint></navPoint>'
        )
        nav_items.append(
            f'<li><a href="{first_page_href}">{html.escape(volume_label)}</a>'
            f'<ol><li><a href="{first_page_href}">扉页</a></li></ol></li>'
        )
    files["OEBPS/nav.xhtml"] = _xhtml(
        "Contents",
        f'<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>{"".join(nav_items)}</ol></nav>',
    ).encode("utf-8")
    manifest_items.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
    files["OEBPS/toc.ncx"] = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        '<head><meta name="dtb:uid" content="urn:uuid:image-only-volume-fixture"/></head>'
        f'<docTitle><text>{xml_escape(prefix)}</text></docTitle><navMap>{"".join(ncx_points)}</navMap></ncx>'
    ).encode("utf-8")
    manifest_items.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        '<dc:identifier id="pub-id">urn:uuid:image-only-collection-0001</dc:identifier>'
        f'<dc:title>{xml_escape(prefix)}（第1部：卷1~卷{volumes}）</dc:title>'
        '<dc:creator>合集作者</dc:creator>'
        '<dc:language>zh</dc:language>'
        '<dc:publisher>合集出版社</dc:publisher>'
        '<dc:date>2019</dc:date>'
        '<dc:description>合集简介不得泄漏。</dc:description>'
        '<dc:subject>漫画</dc:subject>'
        '<dc:rights>合集版权不得泄漏。</dc:rights>'
        '<meta name="cover" content="coll-cover-img"/>'
        '</metadata>'
        f'<manifest>{"".join(manifest_items)}</manifest>'
        f'<spine toc="ncx">{"".join(spine_items)}</spine>'
        '</package>'
    )
    files["OEBPS/content.opf"] = opf.encode("utf-8")
    files["META-INF/container.xml"] = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        '</container>'
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, "application/epub+zip")
        for name, data in files.items():
            zf.writestr(name, data)
    return path
