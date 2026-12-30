"""Opt-in public bibliographic enrichment (ISBN only, privacy-minimal).

Supported providers: Open Library and Google Books.  No API key is needed.
The service only sends the ISBN, validates that any returned record belongs to
that ISBN, and never overwrites conflicting local metadata.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, Optional, Tuple

from .models import BookMetadata

FetchFn = Callable[[str, Dict[str, str], int], Tuple[int, str, bytes]]


def default_http_get(url: str, headers: Dict[str, str], timeout: int) -> Tuple[int, str, bytes]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type", "")
            return int(getattr(resp, "status", 200)), ctype, resp.read(2_000_000)
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.headers.get("Content-Type", "") if exc.headers else "", b""
    except Exception:
        return 0, "", b""


def _norm_isbn(v: str) -> str:
    return re.sub(r"[^0-9Xx]", "", v or "").upper()


def _clean_date(text: str) -> str:
    text = (text or "").strip()
    m = re.search(r"(1[5-9]\d{2}|20\d{2})(?:[-/](\d{1,2})(?:[-/](\d{1,2}))?)?", text)
    if not m:
        return text[:40]
    y, mo, d = m.group(1), m.group(2), m.group(3)
    if mo and d:
        return f"{y}-{int(mo):02d}-{int(d):02d}"
    if mo:
        return f"{y}-{int(mo):02d}"
    return y


def _valid_image(data: bytes) -> bool:
    if len(data) < 2000:
        return False
    return (
        data[:3] == b"\xff\xd8\xff"
        or data[:8] == b"\x89PNG\r\n\x1a\n"
        or data[:6] in (b"GIF87a", b"GIF89a")
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )


class EnrichmentService:
    def __init__(self, cfg: Optional[Dict[str, Any]] = None, http_get: Optional[FetchFn] = None):
        mcfg = (cfg or {}).get("metadata", cfg or {})
        self.enabled = bool(mcfg.get("online_lookup", False))
        self.cover_lookup = bool(mcfg.get("cover_lookup", True))
        self.timeout = int(mcfg.get("timeout_seconds", 8))
        self.sources = list(mcfg.get("sources", ["openlibrary", "googlebooks"]))
        self.http_get = http_get or default_http_get
        self.warnings: list = []

    # -- public API -------------------------------------------------------- #
    def lookup(self, isbn: str) -> Optional[Dict[str, Any]]:
        isbn = _norm_isbn(isbn)
        if not self.enabled or len(isbn) != 13:
            return None
        record = None
        if "openlibrary" in self.sources:
            record = self._openlibrary(isbn)
        if record is None and "googlebooks" in self.sources:
            record = self._googlebooks(isbn)
        if record is not None and _norm_isbn(record.get("isbn", "")) != isbn:
            self.warnings.append("外部书目记录 ISBN 与查询 ISBN 不一致，已丢弃。")
            return None
        return record

    def fetch_cover(self, isbn: str) -> Optional[Tuple[bytes, str, str]]:
        """Return (bytes, ext, source) for a verified ISBN cover, or None."""
        isbn = _norm_isbn(isbn)
        if not (self.enabled and self.cover_lookup) or len(isbn) != 13:
            return None
        if "openlibrary" in self.sources:
            url = f"https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg?default=false"
            code, ctype, data = self.http_get(url, {"User-Agent": "UniversalEbookSplitter/0.1"}, self.timeout)
            if code == 200 and _valid_image(data):
                ext = "png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "jpg"
                return data, ext, "openlibrary_cover"
        if "googlebooks" in self.sources:
            url = "https://www.googleapis.com/books/v1/volumes?q=isbn:" + urllib.parse.quote(isbn)
            code, ctype, data = self.http_get(url, {"User-Agent": "UniversalEbookSplitter/0.1"}, self.timeout)
            if code == 200 and data:
                try:
                    payload = json.loads(data.decode("utf-8", "replace"))
                except ValueError:
                    payload = {}
                for item in payload.get("items", [])[:3]:
                    vi = item.get("volumeInfo", {}) or {}
                    ids = {_norm_isbn(x.get("identifier", "")) for x in vi.get("industryIdentifiers", []) or []}
                    if isbn not in ids:
                        continue
                    links = vi.get("imageLinks", {}) or {}
                    img_url = links.get("extraLarge") or links.get("large") or links.get("medium") or links.get("thumbnail")
                    if not img_url:
                        continue
                    img_url = img_url.replace("http://", "https://")
                    c2, ct2, d2 = self.http_get(img_url, {"User-Agent": "UniversalEbookSplitter/0.1"}, self.timeout)
                    if c2 == 200 and _valid_image(d2):
                        ext = "png" if d2[:8] == b"\x89PNG\r\n\x1a\n" else "jpg"
                        return d2, ext, "googlebooks_cover"
        return None

    # -- providers --------------------------------------------------------- #
    def _openlibrary(self, isbn: str) -> Optional[Dict[str, Any]]:
        url = f"https://openlibrary.org/api/books?bibkeys=ISBN:{isbn}&format=json&jscmd=data"
        code, ctype, data = self.http_get(url, {"User-Agent": "UniversalEbookSplitter/0.1"}, self.timeout)
        if code != 200 or not data:
            return None
        try:
            payload = json.loads(data.decode("utf-8", "replace"))
        except ValueError:
            return None
        rec = payload.get(f"ISBN:{isbn}")
        if not isinstance(rec, dict):
            return None
        return {
            "source": "openlibrary",
            "isbn": isbn,
            "title": (rec.get("title") or "").strip(),
            "authors": [a.get("name", "").strip() for a in rec.get("authors", []) if a.get("name")],
            "publisher": (rec.get("publishers") or [{}])[0].get("name", "") if rec.get("publishers") else "",
            "published_date": _clean_date(rec.get("publish_date", "")),
            "tags": [s.get("name", "").strip() for s in (rec.get("subjects") or [])[:8] if s.get("name")],
            "comments": (rec.get("notes") or "") if isinstance(rec.get("notes"), str) else "",
        }

    def _googlebooks(self, isbn: str) -> Optional[Dict[str, Any]]:
        url = "https://www.googleapis.com/books/v1/volumes?q=isbn:" + urllib.parse.quote(isbn)
        code, ctype, data = self.http_get(url, {"User-Agent": "UniversalEbookSplitter/0.1"}, self.timeout)
        if code != 200 or not data:
            return None
        try:
            payload = json.loads(data.decode("utf-8", "replace"))
        except ValueError:
            return None
        for item in payload.get("items", [])[:3]:
            vi = item.get("volumeInfo", {}) or {}
            ids = {_norm_isbn(x.get("identifier", "")) for x in vi.get("industryIdentifiers", []) or []}
            if isbn not in ids:
                continue
            return {
                "source": "googlebooks",
                "isbn": isbn,
                "title": (vi.get("title") or "").strip(),
                "authors": [a.strip() for a in vi.get("authors", []) or [] if a],
                "publisher": (vi.get("publisher") or "").strip(),
                "published_date": _clean_date(vi.get("publishedDate", "")),
                "tags": [c.strip() for c in (vi.get("categories") or [])[:8]],
                "comments": (vi.get("description") or "").strip(),
            }
        return None

    # -- merging with cross-check ----------------------------------------- #
    def apply(self, meta: BookMetadata, record: Optional[Dict[str, Any]]) -> BookMetadata:
        if not record:
            return meta
        if meta.isbn and _norm_isbn(record.get("isbn", "")) != _norm_isbn(meta.isbn):
            return meta
        source = record.get("source", "external")

        def similar(a: str, b: str) -> float:
            ca = re.sub(r"[\W_]+", "", (a or "").lower())
            cb = re.sub(r"[\W_]+", "", (b or "").lower())
            if not ca or not cb:
                return 0.0
            return SequenceMatcher(None, ca, cb).ratio()

        # Title
        if record.get("title"):
            title_placeholder = (not meta.title) or meta.title.startswith("待确认书名") or meta.title.lower() in {"untitled", "unknown"}
            if title_placeholder:
                meta.title = record["title"]
                meta.field_sources["title"] = source
            elif similar(meta.title, record["title"]) < 0.55:
                note = f"title：外部书目「{record['title']}」与本地标题「{meta.title}」不一致，保留本地标题"
                if note not in meta.pending_confirmation:
                    meta.pending_confirmation.append(note)
        # Authors
        if not meta.authors and record.get("authors"):
            meta.authors = list(record["authors"])
            meta.field_sources["authors"] = source
        # Fill-only-below fields
        for field, key in (("publisher", "publisher"), ("published_date", "published_date"), ("comments", "comments")):
            if not getattr(meta, field) and record.get(key):
                setattr(meta, field, record[key])
                meta.field_sources[field] = source
        if not meta.tags and record.get("tags"):
            meta.tags = list(record["tags"])
            meta.field_sources["tags"] = source
        if not meta.language and record.get("language"):
            meta.language = record["language"]
            meta.field_sources["language"] = source
        return meta
