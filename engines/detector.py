"""Multi-layer omnibus boundary detector (heuristic layers 1-3 + layer 5).

Layers:
  1. structure  - spine documents, TOC top-level groups, title/copyright pages
  2. navigation - explicit Book/Volume markers in headings and TOC labels
  3. semantics  - chapter-number resets, bylines, copyright/ISBN clusters
  4. AI         - applied later via apply_ai_review(); never required
  5. cross-check- evidence fusion and conservative acceptance threshold

The detector is deliberately conservative: a candidate only becomes an
accepted book boundary when it carries at least one *strong* structural
signal (explicit book marker, copyright/title-page cluster, or TOC book
group).  "Part" divisions and chapter resets alone never trigger a split.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from core.models import (
    BookSpan,
    BoundaryCandidate,
    DetectionResult,
    TocNode,
    Unit,
)
from core.utils import normalize_ws

# --------------------------------------------------------------------------- #
# Pattern vocabulary
# --------------------------------------------------------------------------- #
_NUM_WORDS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    "fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|"
    "seventy|eighty|ninety|hundred"
)
NUM_PATTERN = r"(?:\d{1,3}|[ivxlcdm]{1,8}|" + _NUM_WORDS + r")"
CN_NUM = r"[0-9０-９一二三四五六七八九十百千零〇两]+"

BOOK_RE = re.compile(r"^\s*(?:book|volume|vol\.?)\s+" + NUM_PATTERN + r"\b", re.IGNORECASE)
CN_BOOK_RE = re.compile(r"^\s*第\s*" + CN_NUM + r"\s*[部卷册辑]")
PART_RE = re.compile(r"^\s*(?:part|section)\s+" + NUM_PATTERN + r"\b", re.IGNORECASE)
CN_PART_RE = re.compile(r"^\s*第\s*" + CN_NUM + r"\s*(?:部分|篇|编)")

# Volume/issue markers that can appear anywhere in a TOC label, e.g.
# "名侦探柯南 卷1", "系列 第2卷", "Series Vol. 3", "Title (Book 4)".
# These are used for top-level TOC siblings that form a numbered volume
# series (see `_volume_series_entries`), which is the dominant structure of
# manga/comic omnibuses where every page is an image and text-based signals
# are absent.
_VOLUME_ANYWHERE_RES = (
    re.compile(r"第\s*(" + CN_NUM + r")\s*[部卷册辑]"),
    re.compile(r"(?:^|[\s:：·\-–—_,，、/（(【\[])(?:vol(?:ume)?\.?)\s*(" + NUM_PATTERN + r")\b", re.IGNORECASE),
    re.compile(r"卷\s*(" + CN_NUM + r")(?![\u4e00-\u9fff])"),
)
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
_EN_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20,
}
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _parse_number_token(token: str) -> Optional[int]:
    t = (token or "").strip().lower()
    if not t:
        return None
    if re.fullmatch(r"[0-9０-９]+", t):
        return int(t.translate(str.maketrans("０１２３４５６７８９", "0123456789")))
    if t in _EN_NUMBERS:
        return _EN_NUMBERS[t]
    if re.fullmatch(r"[ivxlcdm]{1,8}", t):
        total = 0
        prev = 0
        for ch in reversed(t):
            val = _ROMAN_VALUES[ch]
            if val < prev:
                total -= val
            else:
                total += val
                prev = val
        return total or None
    if re.fullmatch(CN_NUM, t):
        if t.isdigit():
            return int(t)
        total = 0
        section = 0
        number = 0
        for ch in t:
            if ch in _CN_DIGITS:
                number = _CN_DIGITS[ch]
            elif ch in ("十", "百", "千"):
                unit = {"十": 10, "百": 100, "千": 1000}[ch]
                if number == 0:
                    number = 1
                section += number * unit
                number = 0
            else:
                return None
        total += section + number
        return total if t else None
    return None


def volume_label_number(label: str) -> Optional[int]:
    """Return the volume/issue number embedded anywhere in a TOC label.

    Only labels that look like a volume marker qualify.  A label such as
    "名侦探柯南 卷1" yields 1; "第2卷 风起" yields 2; ordinary chapter labels
    ("FILE.1 现代的福尔摩斯", "第一章") return None.
    """
    t = normalize_ws(label)
    if not t or len(t) > 160:
        return None
    # Chapter/part labels may mention a book/volume number inside their title
    # ("Chapter 2: Journey of Book 1"); those are not volume markers.
    if is_chapter_marker(t) or is_part_marker(t):
        return None
    for rx in _VOLUME_ANYWHERE_RES:
        m = rx.search(t)
        if not m:
            continue
        val = _parse_number_token(m.group(1))
        if val is not None and val > 0:
            return val
    # Bare leading markers ("Book 3", "Volume 2") were handled by BOOK_RE before.
    m = BOOK_RE.match(t) or CN_BOOK_RE.match(t)
    if m:
        token = m.group(0)
        num = re.search(CN_NUM, token) or re.search(NUM_PATTERN, token, re.IGNORECASE)
        if num:
            val = _parse_number_token(num.group(0))
            if val:
                return val
    return None


def _volume_label_prefix(label: str) -> str:
    """Normalized leading text before the volume number, used to pair siblings."""
    t = normalize_ws(label)
    cut = len(t)
    for rx in _VOLUME_ANYWHERE_RES:
        m = rx.search(t)
        if m:
            cut = min(cut, m.start())
    if cut == len(t):
        return ""
    return re.sub(r"[\s:：·\-–—_,，、/（(【\[]+$", "", t[:cut]).strip().lower()
CHAPTER_RE = re.compile(r"^\s*(?:chapter|ch\.?)\s+" + NUM_PATTERN + r"\b", re.IGNORECASE)
CN_CHAPTER_RE = re.compile(r"^\s*第\s*" + CN_NUM + r"\s*[章节回]")
CONTENTS_RE = re.compile(r"^\s*(?:table\s+of\s+contents|contents|目录|目次)\s*$", re.IGNORECASE)
COPYRIGHT_RE = re.compile(
    r"(?:copyright\s*(?:©|\(c\)|&copy;)?\s*(?:\d{4})?|©\s*\d{4}|\(c\)\s*\d{4}|"
    r"all\s+rights\s+reserved|isbn(?:-1[03])?\s*[:\-]?\s*[\d\-xX]{10,17}|"
    r"版权所有|图书在版编目|\bCIP\b\s*数据|国际标准书号)",
    re.IGNORECASE,
)
AUTHOR_EN_RE = re.compile(
    r"\b(?:written\s+by|by|author\s*[:\-])\s+([A-Z][A-Za-z.'’\-]+(?:\s+[A-Z][A-Za-z.'’\-]+){0,4})"
)
AUTHOR_CN_RE = re.compile(r"(?:作者|著者)\s*[:：]\s*([\u4e00-\u9fff·]{2,12})")
AUTHOR_CN_SUFFIX_RE = re.compile(r"(?:^|\s)([\u4e00-\u9fff·]{2,10})\s*著(?:\s|$|[，。,])")
AUTHOR_STOPWORDS = {
    "Copyright", "All", "Rights", "Reserved", "ISBN", "Book", "Books", "Chapter", "Press",
    "Publishing", "Publishers", "Translated", "Edited", "Illustrated", "Printed", "First", "Edition",
}

SIGNAL_WEIGHTS = {
    "toc-book-group": 3.5,
    "book-marker": 4.0,
    "toc-book-entry": 3.25,
    "copyright-page": 3.0,
    "title-page": 1.0,
    "toc-generic-group": 2.0,
    "toc-part-group": 1.75,
    "part-marker": 1.5,
    "chapter-reset": 1.25,
    "ai-boundary": 2.25,
    "ai-confirmed": 0.0,
}
STRONG_SIGNALS = {"book-marker", "copyright-page", "toc-book-group", "toc-book-entry"}


# --------------------------------------------------------------------------- #
# Text classification helpers
# --------------------------------------------------------------------------- #
def is_book_marker(text: str) -> bool:
    t = (text or "").strip()
    if not t or CONTENTS_RE.match(t):
        return False
    return bool(BOOK_RE.match(t) or CN_BOOK_RE.match(t))


def is_part_marker(text: str) -> bool:
    t = (text or "").strip()
    return bool(PART_RE.match(t) or CN_PART_RE.match(t))


def is_chapter_marker(text: str) -> bool:
    t = (text or "").strip()
    return bool(CHAPTER_RE.match(t) or CN_CHAPTER_RE.match(t))


def is_generic_heading(text: str) -> bool:
    t = (text or "").strip()
    return not t or CONTENTS_RE.match(t) or is_book_marker(t) or is_part_marker(t) or is_chapter_marker(t)


def heading_level_for_line(text: str) -> int:
    """Return 1 (book), 2 (part/chapter) or 0 for a *standalone heading line*.

    Stricter than `is_book_marker`: used to promote flat paragraphs (PDF
    reflow output has only <p> tags) to headings, so a prose sentence merely
    starting with "Chapter 1 was..." is not promoted.
    """
    t = normalize_ws(text)
    if not t or len(t) > 120:
        return 0
    sep = " :.-\u2013\u2014:\uff1a\u3001\t"
    checks = [(BOOK_RE, 1), (CN_BOOK_RE, 1), (PART_RE, 2), (CN_PART_RE, 2), (CHAPTER_RE, 2), (CN_CHAPTER_RE, 2)]
    for rx, level in checks:
        m = rx.match(t)
        if not m:
            continue
        rest = t[m.end():].lstrip()
        if not rest:
            return level
        # allow a separator or a capitalized/CJK title, reject lowercase prose
        if rest[0] in sep or rest[0].isupper() or rest[0].isdigit() or ord(rest[0]) > 0x2E80:
            # guard against "Chapter 1 was a long..." style prose
            if rx in (BOOK_RE, CHAPTER_RE, PART_RE) and len(rest.split()) > 12:
                return 0
            return level
        return 0
    return 0


def clean_title(text: str) -> str:
    """Strip enumerator prefix from a title hint while preserving the real title."""
    t = normalize_ws(text)
    if not t:
        return ""
    m = re.match(r"^\s*(?:book|volume|vol\.?)\s+" + NUM_PATTERN + r"\s*[:.\-–—]?\s*", t, re.IGNORECASE)
    if m:
        rest = t[m.end():].strip(" :.-–—")
        return rest or t
    m = re.match(r"^\s*第\s*" + CN_NUM + r"\s*[部卷册辑]\s*[:：.\-–—]?\s*", t)
    if m:
        rest = t[m.end():].strip(" :：.-–—")
        return rest or t
    return t


def has_copyright_marker(text: str) -> bool:
    t = text or ""
    head = t[:600]
    return bool(COPYRIGHT_RE.search(head))


def _looks_titleish(unit: Unit) -> bool:
    if unit.word_count > 160:
        return False
    title = unit.title or ""
    if not title or CONTENTS_RE.match(title) or is_chapter_marker(title):
        return False
    # must actually start with a heading (not a chapter body that merely has a subheading)
    first_heading_pos = unit.text.find(title)
    if first_heading_pos < 0 or first_heading_pos > 120:
        return False
    return True


def extract_author(text: str) -> str:
    t = text or ""
    # restrict to the part before the copyright block to avoid matching publisher legal text
    cut = len(t)
    m = COPYRIGHT_RE.search(t[:700])
    if m and m.start() > 2:
        cut = m.start()
    zone = t[: min(cut, 400)]
    m = AUTHOR_EN_RE.search(zone)
    if m:
        words = m.group(1).split()
        while words and words[-1] in AUTHOR_STOPWORDS:
            words.pop()
        if words:
            return " ".join(words).strip(" .,;:")
    m = AUTHOR_CN_RE.search(zone) or AUTHOR_CN_SUFFIX_RE.search(zone)
    if m:
        return m.group(1).strip()
    return ""


def opening_chapter_key(text: str) -> bool:
    """True if heading looks like the opening of a book's chapter sequence."""
    t = (text or "").strip()
    if not t:
        return False
    low = t.lower()
    if low.startswith(("prologue", "序章", "楔子", "引言")) and len(t) < 40:
        return True
    m = CHAPTER_RE.match(t)
    if m:
        token = re.search(NUM_PATTERN, t[: m.end()], re.IGNORECASE)
        if token:
            num = token.group(0).lower()
            return num in {"1", "i", "one"}
    m = CN_CHAPTER_RE.match(t)
    if m:
        return bool(re.search(r"第\s*(?:1|一|壹)\s*[章节回]", t))
    return False


# --------------------------------------------------------------------------- #
# TOC annotation
# --------------------------------------------------------------------------- #
def flatten_toc(nodes: Sequence[TocNode]) -> List[TocNode]:
    out: List[TocNode] = []
    for n in nodes:
        out.append(n)
        out.extend(flatten_toc(n.children))
    return out


def annotate_toc(units: Sequence[Unit], toc: Sequence[TocNode]) -> None:
    """Resolve TOC targets to unit indices and attach labels to units.

    Resolution strategy: exact original document first; if the document was
    split at headings and an anchor points into it, use the anchor-id map that
    the EPUB engine stores in unit metadata (`anchor_map`: {(source_href, id): index}).
    """
    anchor_map: Dict[Tuple[str, str], int] = {}
    first_by_source: Dict[str, int] = {}
    for u in units:
        first_by_source.setdefault(u.source_href, u.index)
        for idv in u.ids:
            anchor_map.setdefault((u.source_href, idv), u.index)
    for node in flatten_toc(toc):
        if node.href:
            idx = None
            if node.fragment and (node.href, node.fragment) in anchor_map:
                idx = anchor_map[(node.href, node.fragment)]
            elif node.href in first_by_source:
                idx = first_by_source[node.href]
            else:
                # href may omit directory quirks; try suffix match
                for src, first in first_by_source.items():
                    if src.endswith("/" + node.href) or node.href.endswith("/" + src) or src.lower() == node.href.lower():
                        idx = first
                        break
            node.unit_index = idx
            if idx is not None and node.label:
                units[idx].toc_labels.append(node.label)
        for c in node.children:
            if c.unit_index is None and node.unit_index is not None and not c.href:
                c.unit_index = node.unit_index


# --------------------------------------------------------------------------- #
# Detector
# --------------------------------------------------------------------------- #
class BookDetector:
    def __init__(self, cfg: Optional[Dict[str, Any]] = None):
        cfg = cfg or {}
        det = cfg.get("detection", cfg) if "detection" in cfg else cfg
        self.min_words = int(det.get("min_words_per_book", 200))
        self.min_image_pages = int(det.get("min_image_pages_per_book", 5))
        self.min_score = float(det.get("min_boundary_score", 3.0))
        self.auto_threshold = float(det.get("auto_confirm_threshold", 0.75))
        self.review_threshold = float(det.get("review_threshold", 0.55))

    # -- candidate accumulation ------------------------------------------- #
    def _add(self, cands: Dict[int, BoundaryCandidate], index: int, *,
             signal: str, title: str = "", author: str = "", evidence: str = "") -> BoundaryCandidate:
        if index < 0:
            raise ValueError("negative unit index")
        c = cands.get(index)
        if c is None:
            c = BoundaryCandidate(unit_index=index)
            cands[index] = c
        if signal and signal not in c.signals:
            c.signals.append(signal)
        if title:
            title = normalize_ws(title)
            if not c.title_hint or (len(title) > len(c.title_hint) and not c.title_hint.lower().startswith(title.lower())):
                c.title_hint = title
        if author and not c.author_hint:
            c.author_hint = author
        if evidence and evidence not in c.evidence:
            c.evidence.append(evidence)
        return c

    def _recompute(self, c: BoundaryCandidate) -> None:
        sig = set(c.signals)
        strong = bool(sig & STRONG_SIGNALS)
        score = 0.0
        if "ai-boundary" in sig and not strong:
            score = SIGNAL_WEIGHTS["ai-boundary"]
        if "title-page" in sig and "copyright-page" in sig:
            score = max(score, 5.0)
        if "copyright-page" in sig and "title-page" not in sig:
            score = max(score, 3.0)
        if "toc-book-group" in sig:
            score = max(score, 3.5)
        if "book-marker" in sig:
            score = max(score, 4.0)
        if "toc-book-entry" in sig:
            score = max(score, 3.25)
        if "copyright-page" not in sig and "title-page" in sig:
            score = max(score, 1.0)
        if "toc-generic-group" in sig:
            score = max(score, 2.0)
        if ("toc-part-group" in sig or "part-marker" in sig) and score < 1.75:
            score = max(score, 1.5 if "part-marker" in sig and "toc-part-group" not in sig else 1.75)
        if "chapter-reset" in sig and score < 1.25:
            score = max(score, 1.25)
        # supporting signals add a bounded increment
        support = {"book-marker", "toc-book-group", "toc-book-entry", "title-page", "copyright-page", "chapter-reset", "ai-confirmed"}
        primary_extra = len((sig & support) - self._primary_signals(sig))
        score = min(5.5, score + 0.25 * min(4, primary_extra))
        c.score = round(score, 3)
        c.strong = strong
        if strong:
            c.confidence = round(min(0.95, 0.60 + 0.07 * score), 4)
        else:
            c.confidence = round(min(0.5, 0.25 + 0.08 * score), 4)

    @staticmethod
    def _primary_signals(sig: Set[str]) -> Set[str]:
        if "title-page" in sig and "copyright-page" in sig:
            return {"title-page", "copyright-page"}
        for k in ("toc-book-group", "book-marker", "toc-book-entry", "copyright-page", "toc-generic-group"):
            if k in sig:
                return {k}
        for k in ("toc-part-group", "part-marker", "chapter-reset", "ai-boundary"):
            if k in sig:
                return {k}
        return set()

    # -- main analysis ----------------------------------------------------- #
    def detect(self, units: Sequence[Unit], toc: Sequence[TocNode]) -> DetectionResult:
        if not units:
            return DetectionResult(mode="uncertain", confidence=0.0, requires_review=True,
                                   reasons=["没有可分析的内容单元。"])
        annotate_toc(units, toc)
        cands: Dict[int, BoundaryCandidate] = {}

        # Layer 2: top-level TOC structure
        # Numbered volume series whose labels carry a shared prefix
        # ("名侦探柯南 卷1".."卷8", "Series Vol. 1".., etc.).  Requires at
        # least two siblings with distinct increasing numbers so a lone
        # numbered entry never triggers a split.
        series_groups: Dict[str, List[Tuple[TocNode, str, int]]] = {}
        for node in toc:
            if node.unit_index is None:
                continue
            label = normalize_ws(node.label)
            if not label or is_book_marker(label) or is_part_marker(label):
                continue
            num = volume_label_number(label)
            if num is None:
                continue
            series_groups.setdefault(_volume_label_prefix(label), []).append((node, label, num))
        series_targets: Dict[int, Tuple[str, int]] = {}
        for entries in series_groups.values():
            nums = {num for _, _, num in entries}
            if len(entries) < 2 or len(nums) < 2:
                continue
            for node, label, _ in entries:
                if node.unit_index is not None:
                    series_targets[node.unit_index] = (label, len(entries))

        for node in toc:
            idx = node.unit_index
            if idx is None:
                continue
            label = normalize_ws(node.label)
            if not label:
                continue
            has_children = bool(node.children)
            if is_book_marker(label):
                sig = "toc-book-group" if has_children else "toc-book-entry"
                self._add(cands, idx, signal=sig, title=clean_title(label),
                          evidence=f"目录顶层条目标题含书籍编号标记：「{label}」" + ("，并包含子目录" if has_children else ""))
            elif idx in series_targets and series_targets[idx][0] == label:
                _label, count = series_targets[idx]
                sig = "toc-book-group" if has_children else "toc-book-entry"
                self._add(cands, idx, signal=sig, title=clean_title(label),
                          evidence=f"目录顶层为连续编号的卷册系列「{label}」（同系列共 {count} 卷）"
                          + ("，并包含子目录" if has_children else ""))
            elif is_part_marker(label):
                self._add(cands, idx, signal="toc-part-group", title=clean_title(label),
                          evidence=f"目录顶层为分部标记「{label}」（仅作弱信号，不单独触发拆分）")
            elif has_children:
                child_nodes = flatten_toc(node.children)
                chap_like = sum(1 for ch in child_nodes if is_chapter_marker(ch.label)) or sum(
                    1 for ch in child_nodes if is_generic_heading(ch.label) and len(ch.label) < 80
                )
                if len(child_nodes) >= 1 and chap_like >= max(1, len(child_nodes) // 2):
                    self._add(cands, idx, signal="toc-generic-group", title=label,
                              evidence=f"目录顶层分组「{label}」包含 {len(child_nodes)} 个子条目（弱信号）")

        # Layer 2/3: title pages, copyright clusters, explicit markers, chapter resets
        seen_opening = False
        reset_indices: List[int] = []
        for i, u in enumerate(units):
            # explicit book marker in headings (first two headings only)
            for h in u.headings[:2]:
                htext = normalize_ws(h.get("text", ""))
                if not htext:
                    continue
                if is_book_marker(htext):
                    self._add(cands, i, signal="book-marker", title=clean_title(htext),
                              evidence=f"正文标题出现明确书籍编号：「{htext}」")
                    break
                if is_part_marker(htext):
                    self._add(cands, i, signal="part-marker", title=clean_title(htext),
                              evidence=f"正文标题出现分部标记：「{htext}」（仅作弱信号）")

            # chapter opening reset
            first_heading = normalize_ws(u.headings[0].get("text", "")) if u.headings else (u.title or "")
            if opening_chapter_key(first_heading):
                if seen_opening:
                    reset_indices.append(i)
                seen_opening = True

            # copyright/title page cluster
            if has_copyright_marker(u.text):
                cp_author = extract_author(u.text)
                titleish = _looks_titleish(u)
                if titleish:
                    self._add(cands, i, signal="copyright-page", title=clean_title(u.title), author=cp_author,
                              evidence="本单元同时具备短书名标题与版权页标记（书名页+版权页）")
                    self._add(cands, i, signal="title-page", title=clean_title(u.title), author=cp_author)
                else:
                    added_cluster = False
                    if i > 0 and _looks_titleish(units[i - 1]):
                        prev = units[i - 1]
                        self._add(cands, i - 1, signal="title-page", title=clean_title(prev.title),
                                  author=extract_author(prev.text) or cp_author,
                                  evidence="短书名页后紧跟版权页标记")
                        self._add(cands, i - 1, signal="copyright-page", title=clean_title(prev.title),
                                  author=extract_author(prev.text) or cp_author,
                                  evidence="版权页（书名页+版权页组合）")
                        added_cluster = True
                    if not added_cluster:
                        self._add(cands, i, signal="copyright-page", title=clean_title(u.title) if _looks_titleish(u) else "",
                                  author=cp_author, evidence="单元包含版权页/ISBN 标记")

        # attach chapter-reset support to nearby candidates or create weak candidates
        for ri in reset_indices:
            near = [c for idx, c in cands.items() if ri - 2 <= idx <= ri]
            if near:
                target = min(near, key=lambda c: abs(ri - c.unit_index))
                self._add(cands, target.unit_index, signal="chapter-reset",
                          evidence=f"单元 {ri} 处重新出现「第 1 章/序章」开篇，支持章节序列重置")
            else:
                self._add(cands, ri, signal="chapter-reset",
                          evidence=f"单元 {ri} 处章节编号重新从 1 开始（弱信号）")

        # Layer 5: merge adjacent title-page + copyright candidates, absorb cover pages, fill hints
        cand_list = self._merge_adjacent(cands, units)
        cand_list = self._absorb_preceding_cover(cand_list, units)
        for c in cand_list:
            self._fill_hints(c, units)
            self._recompute(c)
        # title-page support should only be judged after copyright merge; recompute once more
        for c in cand_list:
            self._recompute(c)

        result = self.finalize(cand_list, units, [])
        return result

    @staticmethod
    def _is_cover_unit(u: Unit) -> bool:
        return u.word_count <= 3 and bool(u.image_refs) and not has_copyright_marker(u.text)

    def _absorb_preceding_cover(self, cand_list: List[BoundaryCandidate], units: Sequence[Unit]) -> List[BoundaryCandidate]:
        """A strong book start preceded by an image-only cover page absorbs it.

        Calibre conversions often emit each cover image as its own zero-word
        spine document immediately before the book's title page.  Including it
        keeps the per-book cover inside the correct span.
        """
        strong_ish = {"copyright-page", "title-page", "book-marker", "toc-book-group", "toc-book-entry"}
        out: Dict[int, BoundaryCandidate] = {}
        for c in sorted(cand_list, key=lambda x: x.unit_index):
            idx = c.unit_index
            can_absorb = bool(set(c.signals) & strong_ish)
            # In image-only books (manga/comics) every page is a zero-word
            # image page, so the unit right before a boundary is the previous
            # book's last page, not a cover.  Only absorb when the boundary's
            # own unit carries text (title/copyright page).
            candidate_is_image_page = idx < len(units) and self._is_cover_unit(units[idx])
            prev_is_collection_cover = idx > 0 and getattr(units[idx - 1], "is_collection_cover", False)
            if can_absorb and not candidate_is_image_page and idx > 0 and self._is_cover_unit(units[idx - 1]) and not prev_is_collection_cover:
                target_idx = idx - 1
                existing = out.get(target_idx)
                if existing is None:
                    c.unit_index = target_idx
                    c.evidence.append("并入紧邻的书前独立封面页单元")
                    out[target_idx] = c
                else:
                    for s in c.signals:
                        if s not in existing.signals:
                            existing.signals.append(s)
                    for e in c.evidence:
                        if e not in existing.evidence:
                            existing.evidence.append(e)
                    if not existing.title_hint:
                        existing.title_hint = c.title_hint
                    if not existing.author_hint:
                        existing.author_hint = c.author_hint
                    existing.evidence.append("并入紧邻的书前独立封面页单元")
                continue
            existing = out.get(idx)
            if existing is None:
                out[idx] = c
            else:
                for s in c.signals:
                    if s not in existing.signals:
                        existing.signals.append(s)
                for e in c.evidence:
                    if e not in existing.evidence:
                        existing.evidence.append(e)
                existing.title_hint = existing.title_hint or c.title_hint
                existing.author_hint = existing.author_hint or c.author_hint
        return [out[k] for k in sorted(out)]

    def _merge_adjacent(self, cands: Dict[int, BoundaryCandidate], units: Sequence[Unit]) -> List[BoundaryCandidate]:
        ordered = [cands[k] for k in sorted(cands)]
        merged: List[BoundaryCandidate] = []
        i = 0
        while i < len(ordered):
            cur = ordered[i]
            if merged:
                prev = merged[-1]
                if cur.unit_index == prev.unit_index + 1:
                    prev_is_title = "title-page" in prev.signals and _looks_titleish(units[prev.unit_index])
                    cur_weak_copyright = "copyright-page" in cur.signals and "title-page" not in cur.signals
                    similar = (
                        prev.title_hint and cur.title_hint and
                        (prev.title_hint.lower() in cur.title_hint.lower() or cur.title_hint.lower() in prev.title_hint.lower())
                    )
                    if prev_is_title and (cur_weak_copyright or similar or "toc-book-group" in cur.signals or "toc-book-entry" in cur.signals):
                        for s in cur.signals:
                            if s not in prev.signals:
                                prev.signals.append(s)
                        prev.evidence.extend(e for e in cur.evidence if e not in prev.evidence)
                        prev.title_hint = prev.title_hint or cur.title_hint
                        prev.author_hint = prev.author_hint or cur.author_hint
                        i += 1
                        continue
            merged.append(cur)
            i += 1
        return merged

    def _fill_hints(self, c: BoundaryCandidate, units: Sequence[Unit]) -> None:
        if c.unit_index >= len(units):
            return
        u = units[c.unit_index]
        if not c.title_hint:
            # prefer TOC label on this unit, then unit title
            labels = [l for l in u.toc_labels if not is_chapter_marker(l) and not CONTENTS_RE.match(l)]
            book_labels = [l for l in labels if is_book_marker(l)]
            cand_label = (book_labels or labels or [""])[0]
            c.title_hint = clean_title(cand_label) or clean_title(u.title)
        if not c.author_hint:
            c.author_hint = extract_author(u.text)
            if not c.author_hint and c.unit_index + 1 < len(units) and has_copyright_marker(units[c.unit_index + 1].text):
                c.author_hint = extract_author(units[c.unit_index + 1].text)

    # -- finalisation / thresholding -------------------------------------- #
    def finalize(
        self,
        cand_list: List[BoundaryCandidate],
        units: Sequence[Unit],
        extra_reasons: List[str],
        *,
        force_review: bool = False,
        ai_used: bool = False,
        ai_provider: str = "",
        ai_notes: Optional[List[str]] = None,
        ai_disagrees: bool = False,
    ) -> DetectionResult:
        for c in cand_list:
            self._recompute(c)
        cand_list.sort(key=lambda c: c.unit_index)
        res = DetectionResult(candidates=cand_list, ai_used=ai_used, ai_provider=ai_provider)
        res.reasons.extend(extra_reasons)
        if ai_notes:
            res.warnings.extend(ai_notes)

        eligible = [c for c in cand_list if c.strong and c.score >= self.min_score and c.unit_index < len(units)]

        if len(eligible) < 2:
            if len(eligible) == 1 and eligible[0].unit_index > 2:
                res.mode = "uncertain"
                res.confidence = 0.35
                res.requires_review = True
                res.reasons.append(
                    f"仅发现一处位于第 {eligible[0].unit_index} 个内容单元之后的强边界，无法确认第一本书的起点，未自动拆分，需要人工确认。"
                )
                return res
            # zero candidates, or a single front-matter (title/copyright) cluster at the start
            res.mode = "single"
            res.confidence = 0.9 if not eligible else 0.78
            res.requires_review = False
            if eligible:
                res.reasons.append("仅发现一处前置书名页/版权页信号，未发现其他书籍边界，按单本书处理。")
            else:
                res.reasons.append("未发现多本书的强结构信号，按单本书处理。")
            if any(c.strong for c in cand_list) and not eligible:
                res.warnings.append("存在未达到阈值的候选边界，已保守地按单本书处理。")
            # note parts: never split on part markers alone
            if any(("part-marker" in c.signals or "toc-part-group" in c.signals) for c in cand_list):
                res.reasons.append("检测到 Part/篇/卷 等分部标记，但仅凭分部标记不足以判定为独立书籍，未拆分。")
            if force_review or ai_disagrees:
                res.mode = "uncertain"
                res.requires_review = True
                res.confidence = min(res.confidence, 0.5)
                if ai_disagrees:
                    res.reasons.append("AI 提议的边界未获本地强信号确认，需要人工确认。")
            res.spans = [BookSpan(index=0, start_unit=0, end_unit=len(units),
                                  title_hint=eligible[0].title_hint if eligible else "",
                                  author_hint=eligible[0].author_hint if eligible else "",
                                  confidence=res.confidence,
                                  evidence=eligible[0].evidence if eligible else ["single-book fallback"])]
            return res

        # Build spans from eligible boundaries.  Material before the first
        # accepted boundary is collection-level preamble (cover, omnibus TOC).
        first = eligible[0].unit_index
        spans: List[BookSpan] = []
        problems: List[str] = []
        for k, c in enumerate(eligible):
            start = c.unit_index
            end = eligible[k + 1].unit_index if k + 1 < len(eligible) else len(units)
            slice_units = units[start:end]
            words = sum(u.word_count for u in slice_units)
            image_pages = sum(1 for u in slice_units if u.image_refs)
            if words < self.min_words and image_pages < self.min_image_pages:
                problems.append(
                    f"候选第 {k + 1} 本（单元 {start}-{end - 1}）仅约 {words} 词、{image_pages} 个图片页，"
                    f"低于最小书籍长度（{self.min_words} 词或 {self.min_image_pages} 个图片页），拒绝自动拆分。"
                )
            spans.append(BookSpan(index=k, start_unit=start, end_unit=end,
                                  title_hint=c.title_hint or f"Book {k + 1}",
                                  author_hint=c.author_hint, confidence=c.confidence,
                                  evidence=list(c.evidence)))
        conf = min(c.confidence for c in eligible)
        if all(len([s for s in c.signals if s in STRONG_SIGNALS or s == "chapter-reset"]) >= 2 for c in eligible):
            conf = min(0.95, conf + 0.02)
        # boundaries supported only by a lone copyright page are a little less certain
        if any(c.signals == ["copyright-page"] or set(c.signals) == {"copyright-page"} for c in eligible):
            conf = min(conf, 0.82)
        if problems:
            res.mode = "uncertain"
            res.confidence = min(0.5, conf - 0.2)
            res.requires_review = True
            res.reasons.extend(problems)
            res.spans = spans
            return res

        res.spans = spans
        res.preamble_units = list(range(0, first))
        res.confidence = round(conf, 4)
        res.reasons.append(
            f"发现 {len(eligible)} 个强边界候选，预计拆分为 {len(spans)} 本书"
            + (f"，前置 {first} 个单元作为合集级前置内容不归属任何单书" if first > 0 else "")
            + "。"
        )
        if ai_disagrees:
            res.requires_review = True
            res.mode = "multi" if res.confidence >= self.review_threshold else "uncertain"
            res.reasons.append("AI 语义审核与启发式边界不一致，需要人工确认。")
        elif res.confidence < self.auto_threshold:
            res.requires_review = True
            res.mode = "multi" if res.confidence >= self.review_threshold else "uncertain"
            res.reasons.append(
                f"边界综合置信度 {res.confidence:.2f} 低于自动确认阈值 {self.auto_threshold:.2f}，需要人工确认后才能拆分。"
            )
        else:
            res.requires_review = False
            res.mode = "multi"
        if force_review:
            res.requires_review = True
        return res

    # -- AI cross-validation ---------------------------------------------- #
    def apply_ai_review(
        self,
        result: DetectionResult,
        units: Sequence[Unit],
        proposals: Sequence[Any],
        *,
        provider: str,
        error: str = "",
    ) -> DetectionResult:
        """Fuse AI proposals with heuristics.  AI can never force an unsafe split."""
        res = DetectionResult.from_dict(result.to_dict()) if False else result
        res.ai_used = True
        res.ai_provider = provider
        if error:
            res.warnings.append(f"AI 边界审核不可用，已降级到本地规则引擎：{error}")
            return res
        ai_idx: Dict[int, Any] = {}
        for p in proposals:
            idx = getattr(p, "unit_index", None)
            conf = float(getattr(p, "confidence", 0.0) or 0.0)
            if idx is None or not (0 <= int(idx) < len(units)):
                continue
            if conf < 0.5:
                continue
            ai_idx[int(idx)] = p
        local_eligible = [c for c in res.candidates if c.strong and c.score >= self.min_score]
        local_idx = {c.unit_index for c in local_eligible}
        if not ai_idx:
            res.warnings.append("AI 未返回有效边界，保留本地规则引擎的判断。")
            ai_disagrees = bool(local_idx)
            cand_list = res.candidates
        else:
            cand_map = {c.unit_index: c for c in res.candidates}
            ai_disagrees = False
            for idx, p in sorted(ai_idx.items()):
                if idx in local_idx:
                    c = cand_map[idx]
                    if "ai-confirmed" not in c.signals:
                        c.signals.append("ai-confirmed")
                    if getattr(p, "title_hint", "") and not c.title_hint:
                        c.title_hint = getattr(p, "title_hint", "")
                    if getattr(p, "author_hint", "") and not c.author_hint:
                        c.author_hint = getattr(p, "author_hint", "")
                    c.evidence.append(f"AI（{provider}）确认该边界")
                    c.score = min(5.5, c.score + 0.25)
                    c.confidence = min(0.95, c.confidence + 0.04)
                else:
                    c = cand_map.get(idx)
                    if c is None:
                        c = BoundaryCandidate(unit_index=idx, title_hint=getattr(p, "title_hint", ""),
                                              author_hint=getattr(p, "author_hint", ""), source="ai",
                                              evidence=[f"AI（{provider}）提议的边界，未获本地强信号确认"],
                                              signals=["ai-boundary"])
                        cand_map[idx] = c
                    elif "ai-boundary" not in c.signals:
                        c.signals.append("ai-boundary")
                        c.evidence.append(f"AI（{provider}）提议，但本地证据不足")
            cand_list = list(cand_map.values())
            if local_idx:
                # AI must confirm every local boundary, and must not add boundaries
                # that split a proposed book into tiny pieces without local support.
                if set(ai_idx.keys()) != local_idx:
                    ai_disagrees = True
                    res.warnings.append(
                        f"AI 边界集合 {sorted(ai_idx)} 与本地启发式边界 {sorted(local_idx)} 不一致。"
                    )
            elif len(ai_idx) >= 2:
                ai_disagrees = True
                res.warnings.append("AI 提议了多个本地规则未发现的边界，已降级为待人工确认。")
        base_reasons = [r for r in res.reasons if not r.startswith("AI ")]
        new_res = self.finalize(
            cand_list, units, base_reasons,
            ai_used=True, ai_provider=provider,
            ai_notes=res.warnings, ai_disagrees=ai_disagrees,
        )
        new_res.ai_used = True
        new_res.ai_provider = provider
        return new_res


def apply_manual_review(
    result: DetectionResult,
    units: Sequence[Unit],
    boundaries: Sequence[Dict[str, Any]],
    cfg: Optional[Dict[str, Any]] = None,
) -> DetectionResult:
    """Apply human-confirmed boundaries.  `boundaries` is a list of
    {"unit_index": int, "title_hint": str, "author_hint": str} sorted by start.
    """
    det = (cfg or {}).get("detection", {}) if cfg and "detection" in cfg else (cfg or {})
    min_words = int(det.get("min_words_per_book", 200))
    clean: List[Dict[str, Any]] = []
    seen: Set[int] = set()
    for b in boundaries or []:
        try:
            idx = int(b.get("unit_index"))
        except (TypeError, ValueError):
            continue
        if idx < 0 or idx >= len(units) or idx in seen:
            continue
        seen.add(idx)
        clean.append(b)
    clean.sort(key=lambda b: int(b["unit_index"]))
    if len(clean) < 1:
        raise ValueError("人工确认结果至少需要 1 个起始边界。")
    if int(clean[0]["unit_index"]) != 0:
        raise ValueError("人工确认的第一个起始边界必须是单元 0（或请显式包含 0 以保留前置内容）。")
    res = DetectionResult(mode="multi" if len(clean) > 1 else "single", confidence=1.0,
                          requires_review=False, candidates=[], preamble_units=[])
    spans: List[BookSpan] = []
    for k, b in enumerate(clean):
        start = int(b["unit_index"])
        end = int(clean[k + 1]["unit_index"]) if k + 1 < len(clean) else len(units)
        if end <= start:
            raise ValueError("人工确认的边界必须严格递增。")
        slice_units = units[start:end]
        words = sum(u.word_count for u in slice_units)
        image_pages = sum(1 for u in slice_units if u.image_refs)
        min_image_pages = int(det.get("min_image_pages_per_book", 5))
        if len(clean) > 1 and words < min_words and image_pages < min_image_pages:
            res.warnings.append(f"人工确认的第 {k + 1} 本仅约 {words} 词、{image_pages} 个图片页，低于常规最小长度。")
        hint = normalize_ws(b.get("title_hint", "")) or units[start].title or f"Book {k + 1}"
        author = normalize_ws(b.get("author_hint", ""))
        spans.append(BookSpan(index=k, start_unit=start, end_unit=end, title_hint=hint,
                              author_hint=author, confidence=1.0,
                              evidence=["human-review"] + ([str(b.get("note", ""))] if b.get("note") else [])))
    if len(spans) == 1:
        spans[0].start_unit = 0
        spans[0].end_unit = len(units)
    res.spans = spans
    res.reasons.append(f"已采用人工确认的 {len(spans)} 个书籍边界。")
    return res
