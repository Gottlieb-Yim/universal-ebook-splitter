"""Glue between provider-neutral AI providers and the boundary detector."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.models import DetectionResult, SourceDocument
from core.utils import truncate
from engines.detector import BookDetector

from .base import AIProvider, NullProvider
from .providers import create_provider, redact_secrets


def build_boundary_request(source: SourceDocument, detection: DetectionResult, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ai_cfg = (cfg or {}).get("ai", {})
    budget = int(ai_cfg.get("max_excerpt_chars", 7000))
    units = source.units
    per_unit = max(80, min(600, budget // max(1, len(units))))
    summaries: List[Dict[str, Any]] = []
    cand_by_index = {c.unit_index: c for c in detection.candidates}
    for u in units:
        c = cand_by_index.get(u.index)
        summaries.append({
            "index": u.index,
            "title": truncate(u.title or "", 120),
            "words": u.word_count,
            "headings": [truncate(h.get("text", ""), 100) for h in u.headings[:4]],
            "toc_labels": [truncate(x, 100) for x in u.toc_labels[:3]],
            "heuristic_score": c.score if c else 0.0,
            "heuristic_signals": c.signals if c else [],
            "excerpt": truncate(u.text or "", per_unit),
        })
    return {
        "unit_count": len(units),
        "source_format": source.input_format,
        "candidates": [
            {"unit_index": c.unit_index, "score": c.score, "signals": c.signals, "title_hint": c.title_hint}
            for c in detection.candidates
        ],
        "units": summaries,
    }


def review_boundaries_with_ai(
    source: SourceDocument,
    detection: DetectionResult,
    cfg: Dict[str, Any],
    provider: Optional[AIProvider] = None,
) -> DetectionResult:
    """Run the optional AI layer.  Any failure returns the heuristic result."""
    ai_cfg = cfg.get("ai", {})
    if provider is None:
        if not ai_cfg.get("enabled", False):
            return detection
        provider = create_provider(cfg)
    if isinstance(provider, NullProvider) or not provider.is_available():
        detection.warnings.append("AI 审核已启用但未配置可用的 Provider/API Key，已降级到本地规则引擎。")
        return detection
    request = build_boundary_request(source, detection, cfg)
    result = provider.analyze_boundaries(request)
    detector = BookDetector(cfg)
    error = redact_secrets(result.error) if result.error else ""
    return detector.apply_ai_review(detection, source.units, result.proposals, provider=result.provider, error=error)
