"""Data models shared by all engines. JSON-serialisable via asdict()."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Set


# --------------------------------------------------------------------------- #
# Navigation / units
# --------------------------------------------------------------------------- #
@dataclass
class TocNode:
    label: str
    href: str = ""
    children: List["TocNode"] = field(default_factory=list)
    depth: int = 0
    unit_index: Optional[int] = None
    fragment: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "label": self.label,
            "href": self.href,
            "depth": self.depth,
            "unit_index": self.unit_index,
            "fragment": self.fragment,
            "children": [c.to_dict() for c in self.children],
        }


@dataclass
class Unit:
    """A contiguous chunk of a book: a whole spine document or a heading split."""

    index: int
    href: str                       # zip path of the virtual XHTML document
    source_href: str                # original spine document zip path
    part: int = 0
    parts: int = 1
    title: str = ""                 # first heading text or first line
    text: str = ""                  # visible text, whitespace-normalised
    headings: List[Dict[str, str]] = field(default_factory=list)
    ids: List[str] = field(default_factory=list)
    image_refs: List[str] = field(default_factory=list)
    word_count: int = 0
    toc_labels: List[str] = field(default_factory=list)
    synthetic_html: Optional[str] = None   # set when this is a generated split part
    is_original_whole: bool = False
    stage: int = 0                  # 0 = raw text, 1 = in-memory judgement (reserved)
    is_collection_cover: bool = False  # image-only page carrying the collection cover
    content_bytes: Optional[bytes] = None   # final XHTML bytes for this unit

    def to_dict(self, include_text: bool = True) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("content_bytes", None)
        if not include_text:
            d.pop("text", None)
            d.pop("synthetic_html", None)
        return d


@dataclass
class BookMetadata:
    title: str = ""
    authors: List[str] = field(default_factory=list)
    author_sort: str = ""
    contributors: List[str] = field(default_factory=list)
    publisher: str = ""
    published_date: str = ""
    isbn: str = ""
    language: str = ""
    tags: List[str] = field(default_factory=list)
    series: str = ""
    series_index: str = ""
    comments: str = ""
    cover: Optional[str] = None       # zip path inside EPUB when embedded
    identifiers: Dict[str, str] = field(default_factory=dict)
    rights: str = ""
    source: str = ""
    # Provenance and QA
    field_sources: Dict[str, str] = field(default_factory=dict)
    missing_fields: List[str] = field(default_factory=list)
    pending_confirmation: List[str] = field(default_factory=list)
    cover_status: str = "missing"     # extracted_from_section, original, external, missing
    cover_source: str = ""
    cover_bytes_path: Optional[str] = None
    cover_ext: str = "jpg"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BookMetadata":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (data or {}).items() if k in known})

    def refresh_missing(self) -> List[str]:
        required = ["title", "authors", "publisher", "published_date", "isbn", "language"]
        missing = []
        for name in required:
            val = getattr(self, name)
            if not val:
                missing.append(name)
        if not self.cover:
            missing.append("cover")
        self.missing_fields = missing
        return missing

    def completeness(self) -> float:
        tracked = ["title", "authors", "publisher", "published_date", "isbn", "language", "cover"]
        filled = 0
        for name in tracked:
            val = self.cover if name == "cover" else getattr(self, name)
            if val:
                filled += 1
        return round(filled / len(tracked), 3)


# --------------------------------------------------------------------------- #
# Boundary candidates / detection
# --------------------------------------------------------------------------- #
@dataclass
class BoundaryCandidate:
    unit_index: int
    title_hint: str = ""
    author_hint: str = ""
    score: float = 0.0
    confidence: float = 0.0
    evidence: List[str] = field(default_factory=list)
    signals: List[str] = field(default_factory=list)
    strong: bool = False
    ai_confirmed: bool = False
    source: str = "heuristic"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BookSpan:
    index: int
    start_unit: int
    end_unit: int                 # exclusive
    title_hint: str = ""
    author_hint: str = ""
    confidence: float = 0.0
    evidence: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DetectionResult:
    mode: str = "single"          # single | multi | uncertain
    confidence: float = 0.0
    requires_review: bool = False
    reasons: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    candidates: List[BoundaryCandidate] = field(default_factory=list)
    spans: List[BookSpan] = field(default_factory=list)
    preamble_units: List[int] = field(default_factory=list)
    ai_used: bool = False
    ai_provider: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "confidence": round(self.confidence, 4),
            "requires_review": self.requires_review,
            "reasons": self.reasons,
            "warnings": self.warnings,
            "candidates": [c.to_dict() for c in self.candidates],
            "spans": [s.to_dict() for s in self.spans],
            "preamble_units": self.preamble_units,
            "ai_used": self.ai_used,
            "ai_provider": self.ai_provider,
        }


# --------------------------------------------------------------------------- #
# Source document (normalised EPUB view)
# --------------------------------------------------------------------------- #
@dataclass
class SourceDocument:
    origin_path: str
    input_format: str
    working_epub: str
    units: List[Unit] = field(default_factory=list)
    toc: List[TocNode] = field(default_factory=list)
    metadata: BookMetadata = field(default_factory=BookMetadata)
    cover_zip_path: Optional[str] = None
    cover_bytes: Optional[bytes] = None
    limitations: List[str] = field(default_factory=list)
    normalization: str = "native"
    hijacked_units: bool = False
    _epub: Any = None             # EpubPackage instance attached by EpubEngine

    def total_words(self) -> int:
        return sum(u.word_count for u in self.units)

    def span_text(self, start: int, end: int) -> str:
        return "\n".join(self.units[i].text for i in range(start, min(end, len(self.units))))


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
@dataclass
class ValidationCheck:
    name: str
    status: str                   # PASS | WARNING | FAIL
    detail: str = ""


@dataclass
class ValidationReport:
    overall: str = "PASS"         # PASS | WARNING | FAIL
    checks: List[ValidationCheck] = field(default_factory=list)
    stats: Dict[str, Any] = field(default_factory=dict)

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.checks.append(ValidationCheck(name=name, status=status, detail=detail))

    def finalize(self) -> "ValidationReport":
        statuses = {c.status for c in self.checks}
        if "FAIL" in statuses:
            self.overall = "FAIL"
        elif "WARNING" in statuses:
            self.overall = "WARNING"
        else:
            self.overall = "PASS"
        return self

    def to_dict(self) -> Dict[str, Any]:
        return {
            "overall": self.overall,
            "checks": [asdict(c) for c in self.checks],
            "stats": self.stats,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ValidationReport":
        rep = cls(overall=data.get("overall", "WARNING"), stats=data.get("stats", {}))
        rep.checks = [ValidationCheck(**c) for c in data.get("checks", [])]
        return rep


@dataclass
class BookPlan:
    """Everything known about one output book before it is materialised."""

    index: int
    span: BookSpan
    metadata: BookMetadata = field(default_factory=BookMetadata)
    cover_bytes: Optional[bytes] = None
    cover_ext: str = "jpg"
    warnings: List[str] = field(default_factory=list)
    slug: str = ""
    output_filename: str = ""
    output_format: str = ""
    raw_epub: str = ""
    validation: Optional[ValidationReport] = None
    status: str = "pending"       # pending | done | warning | failed | needs_review | skipped
    error: str = ""
    content_hash: str = ""
    output_hash: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "span": self.span.to_dict(),
            "metadata": self.metadata.to_dict(),
            "warnings": self.warnings,
            "slug": self.slug,
            "output_filename": self.output_filename,
            "output_format": self.output_format,
            "raw_epub": self.raw_epub,
            "validation": self.validation.to_dict() if self.validation else None,
            "status": self.status,
            "error": self.error,
            "content_hash": self.content_hash,
            "output_hash": self.output_hash,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BookPlan":
        plan = cls(index=data["index"], span=BookSpan(**data["span"]))
        plan.metadata = BookMetadata.from_dict(data.get("metadata", {}))
        plan.warnings = data.get("warnings", [])
        plan.slug = data.get("slug", "")
        plan.output_filename = data.get("output_filename", "")
        plan.output_format = data.get("output_format", "")
        plan.raw_epub = data.get("raw_epub", "")
        plan.validation = ValidationReport.from_dict(data["validation"]) if data.get("validation") else None
        plan.status = data.get("status", "pending")
        plan.error = data.get("error", "")
        plan.content_hash = data.get("content_hash", "")
        plan.output_hash = data.get("output_hash", "")
        return plan


class EbookSplitterError(Exception):
    """Base error carrying a stable machine-readable code."""

    code = "EBS_ERROR"

    def __init__(self, message: str, code: Optional[str] = None, detail: str = ""):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.detail = detail


class UnsupportedFormatError(EbookSplitterError):
    code = "UNSUPPORTED_FORMAT"


class DRMProtectedError(EbookSplitterError):
    code = "DRM_PROTECTED"


class CorruptFileError(EbookSplitterError):
    code = "CORRUPT_FILE"


class CalibreError(EbookSplitterError):
    code = "CALIBRE_ERROR"


class CalibreUnavailableError(EbookSplitterError):
    code = "CALIBRE_UNAVAILABLE"


class NeedsReviewError(EbookSplitterError):
    code = "NEEDS_REVIEW"
