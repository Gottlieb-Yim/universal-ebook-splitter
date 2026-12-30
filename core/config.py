"""Configuration loading with deep-merge and environment overrides."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "default.json"


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_config(path: Optional[str] = None) -> Dict[str, Any]:
    """Load default config, optionally merge a user config, then env overrides."""
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if path:
        p = Path(path)
        if not p.is_absolute():
            p = ROOT / p
        with p.open("r", encoding="utf-8") as fh:
            cfg = _deep_merge(cfg, json.load(fh))

    ai = cfg.setdefault("ai", {})
    env_enabled = os.environ.get("EBS_AI_ENABLED")
    if env_enabled is not None:
        ai["enabled"] = env_enabled.strip().lower() in {"1", "true", "yes", "on"}
    if os.environ.get("EBS_AI_PROVIDER"):
        ai["provider"] = os.environ["EBS_AI_PROVIDER"].strip().lower()
    if os.environ.get("EBS_AI_MODEL"):
        ai["model"] = os.environ["EBS_AI_MODEL"].strip()
    if os.environ.get("EBS_AI_BASE_URL"):
        ai["base_url"] = os.environ["EBS_AI_BASE_URL"].strip()

    online = os.environ.get("EBS_ONLINE_LOOKUP")
    if online is not None:
        cfg.setdefault("metadata", {})["online_lookup"] = online.strip().lower() in {"1", "true", "yes", "on"}
    return cfg


def project_path(cfg: Dict[str, Any], key: str) -> Path:
    rel = cfg.get("paths", {}).get(key, key)
    p = Path(rel)
    return p if p.is_absolute() else (ROOT / p)


def resolve_input(value: str, cfg: Dict[str, Any]) -> Path:
    """Resolve a CLI input path: absolute, cwd-relative, then project-relative."""
    p = Path(value)
    if p.is_absolute():
        return p
    if p.exists():
        return p.resolve()
    return (ROOT / p).resolve()


def ensure_runtime_dirs(cfg: Dict[str, Any]) -> Dict[str, Path]:
    out: Dict[str, Path] = {}
    for key in ("input", "output", "reports", "logs", "cache"):
        p = project_path(cfg, key)
        p.mkdir(parents=True, exist_ok=True)
        out[key] = p
    return out
