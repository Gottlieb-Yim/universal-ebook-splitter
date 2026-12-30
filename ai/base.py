"""Provider-neutral AI interface.  Core logic never imports a vendor SDK."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"


@dataclass
class AIBoundaryProposal:
    unit_index: int
    title_hint: str = ""
    author_hint: str = ""
    confidence: float = 0.0
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "unit_index": self.unit_index,
            "title_hint": self.title_hint,
            "author_hint": self.author_hint,
            "confidence": self.confidence,
            "reason": self.reason,
        }


@dataclass
class AIBoundaryResult:
    proposals: List[AIBoundaryProposal] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    error: str = ""
    raw_text: str = ""


class AIProviderError(Exception):
    pass


class AIProvider(ABC):
    """All model backends implement this small interface."""

    name: str = "base"

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.model = self.config.get("model", "")

    @abstractmethod
    def is_available(self) -> bool:
        ...

    @abstractmethod
    def complete(self, system_prompt: str, user_prompt: str) -> str:
        """Return raw model text.  Must raise AIProviderError on failure."""

    def analyze_boundaries(self, request: Dict[str, Any]) -> AIBoundaryResult:
        system_prompt = (PROMPT_DIR / "boundary_review_system.md").read_text(encoding="utf-8")
        template = (PROMPT_DIR / "boundary_review_user.md").read_text(encoding="utf-8")
        user_prompt = template.replace("{{REQUEST_JSON}}", json.dumps(request, ensure_ascii=False, indent=2))
        try:
            raw = self.complete(system_prompt, user_prompt)
            proposals = parse_boundary_response(raw, request.get("unit_count", 0))
            return AIBoundaryResult(proposals=proposals, provider=self.name, model=self.model, raw_text=raw)
        except Exception as exc:  # noqa: BLE001 - any AI failure degrades to local heuristics
            return AIBoundaryResult(proposals=[], provider=self.name, model=self.model, error=str(exc)[:500])


class NullProvider(AIProvider):
    name = "none"

    def is_available(self) -> bool:
        return False

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        raise AIProviderError("AI provider is disabled or not configured.")


def parse_boundary_response(text: str, unit_count: int) -> List[AIBoundaryProposal]:
    """Extract and validate JSON proposals from possibly fenced model output."""
    raw = (text or "").strip()
    if not raw:
        raise AIProviderError("Empty AI response.")
    candidates: List[str] = []
    fence = re.search(r"```(?:json)?\s*(.*?)```", raw, re.DOTALL | re.IGNORECASE)
    if fence:
        candidates.append(fence.group(1).strip())
    candidates.append(raw)
    first, last = raw.find("{"), raw.rfind("}")
    if first != -1 and last > first:
        candidates.append(raw[first:last + 1])
    payload = None
    for cand in candidates:
        try:
            payload = json.loads(cand)
            break
        except ValueError:
            continue
    if payload is None:
        raise AIProviderError("AI response is not valid JSON.")
    books = payload.get("books") if isinstance(payload, dict) else None
    if books is None and isinstance(payload, dict):
        books = payload.get("boundaries") or payload.get("proposals")
    if not isinstance(books, list):
        raise AIProviderError("AI response JSON has no 'books' list.")
    out: List[AIBoundaryProposal] = []
    seen = set()
    for item in books[:500]:
        if not isinstance(item, dict):
            continue
        idx = item.get("start_unit", item.get("unit_index"))
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            continue
        if idx < 0 or (unit_count and idx >= unit_count) or idx in seen:
            continue
        seen.add(idx)
        try:
            conf = float(item.get("confidence", 0.0))
        except (TypeError, ValueError):
            conf = 0.0
        out.append(AIBoundaryProposal(
            unit_index=idx,
            title_hint=str(item.get("title", item.get("title_hint", "")) or "")[:200],
            author_hint=str(item.get("author", item.get("author_hint", "")) or "")[:200],
            confidence=max(0.0, min(1.0, conf)),
            reason=str(item.get("reason", "") or "")[:500],
        ))
    out.sort(key=lambda p: p.unit_index)
    return out
