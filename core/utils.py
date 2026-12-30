"""Small shared helpers: hashing, naming, text normalisation, atomic IO."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, List, Optional

INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")
COMPACT_STRIP_RE = re.compile(r"[^0-9a-zA-Z\u3400-\u4dbf\u4e00-\u9fff]+")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sanitize_filename(text: str, max_len: int = 60, fallback: str = "Untitled") -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = INVALID_FILENAME.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text:
        text = fallback
    if len(text) > max_len:
        text = text[:max_len].rstrip(" ._")
    return text or fallback


def slug_ascii_or_unicode(text: str, max_len: int = 48) -> str:
    """Filesystem-safe token that keeps CJK characters but removes punctuation."""
    text = unicodedata.normalize("NFKC", text or "")
    text = INVALID_FILENAME.sub(" ", text)
    text = re.sub(r"[\s,;:'\"“”‘’!?()\[\]{}]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("._ ")
    return (text[:max_len].rstrip("._ ") or "untitled")


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def compact_text(text: str) -> str:
    """Lowercased alphanumeric/CJK only: robust to markup and whitespace changes."""
    return COMPACT_STRIP_RE.sub("", (text or "").lower())


def count_words(text: str) -> int:
    cjk = len(CJK_RE.findall(text or ""))
    latin = len(WORD_RE.findall(text or ""))
    return cjk + latin


def shingles(text: str, size: int = 8, step: int = 4) -> set:
    """Return a content-defined sample of character shingles from `text`.

    A window is selected when a hash of the window's *own* characters is
    divisible by `step` (content-defined chunking).  Unlike fixed-stride
    sampling (0, step, 2*step, ...) this sample is stable when the same text
    appears at a different offset, e.g. after a slightly longer title page is
    prepended.  That keeps coverage, duplicate and cross-book checks reliable
    for near-identical books whose prefixes differ in length.
    """
    c = compact_text(text)
    n = len(c)
    if n <= size:
        return {c} if c else set()
    if step <= 1:
        return {c[i:i + size] for i in range(0, n - size + 1)}
    out = set()
    for i in range(0, n - size + 1):
        w = c[i:i + size]
        if zlib.crc32(w.encode("utf-8")) % step == 0:
            out.add(w)
    if not out:
        # Very short or highly repetitive texts may contain no anchor window.
        return {c[i:i + size] for i in range(0, n - size + 1)}
    return out


def coverage(expected: str, actual: str, size: int = 8, step: int = 4) -> float:
    """Fraction of expected shingles present in actual text."""
    exp = shingles(expected, size, step)
    if not exp:
        return 1.0 if not compact_text(actual) else 1.0
    act = shingles(actual, size, step)
    if not act:
        return 0.0
    return len(exp & act) / len(exp)


def jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".bin")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    """Return a non-existing path inside directory; never overwrite."""
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = directory / f"{stem}_{n}{suffix}"
        n += 1
    return candidate


def image_extension(data: bytes, default: str = "jpg") -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if b"<svg" in data[:512].lower():
        return "svg"
    return default


def truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def first_nonempty(values: Iterable[str]) -> str:
    for v in values:
        if v and str(v).strip():
            return str(v).strip()
    return ""
