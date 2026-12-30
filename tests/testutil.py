"""Test workspace helpers: isolated paths, config files, CLI invocation."""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
# Test workspaces are throw-away fixtures; keep them under the OS temp dir so
# cleanup never touches the user's project output and can be removed cleanly.
CACHE_TEST_ROOT = Path(tempfile.gettempdir()) / "universal_ebook_splitter_tests"
CONFIG_ENV_TO_STRIP = [
    "EBS_AI_ENABLED", "EBS_AI_PROVIDER", "EBS_AI_MODEL", "EBS_AI_BASE_URL", "EBS_AI_API_KEY",
    "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "EBS_ONLINE_LOOKUP", "CALIBRE_PATH",
]


class Workspace:
    def __init__(self, name: str = "ws", extra_config: Optional[Dict[str, Any]] = None):
        CACHE_TEST_ROOT.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix=f"{name}_", dir=str(CACHE_TEST_ROOT)))
        self.input = self.root / "input"
        self.output = self.root / "output"
        self.reports = self.root / "reports"
        self.logs = self.root / "logs"
        self.cache = self.root / "cache"
        for d in (self.input, self.output, self.reports, self.logs, self.cache):
            d.mkdir(parents=True, exist_ok=True)
        self.config_path = self.root / "config.json"
        self.set_config(extra_config or {})

    def set_config(self, extra: Dict[str, Any]) -> Path:
        cfg: Dict[str, Any] = {
            "paths": {
                "input": str(self.input), "output": str(self.output), "reports": str(self.reports),
                "logs": str(self.logs), "cache": str(self.cache),
            },
        }
        for k, v in (extra or {}).items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k] = _merge(cfg[k], v)
            else:
                cfg[k] = copy.deepcopy(v)
        self.config_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        return self.config_path

    def cli_env(self, extra_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        env = os.environ.copy()
        for name in CONFIG_ENV_TO_STRIP:
            env.pop(name, None)
        env["PYTHONIOENCODING"] = "utf-8"
        if extra_env:
            env.update(extra_env)
        return env

    def run_cli(self, *args: str, config: bool = True, env_extra: Optional[Dict[str, str]] = None,
                timeout: int = 300, input_text: Optional[str] = None) -> subprocess.CompletedProcess:
        cmd = [sys.executable, str(ROOT / "scripts" / "run.py")] + [str(a) for a in args]
        if config and args and args[0] not in ("--help",) and "--config" not in args:
            cmd += ["--config", str(self.config_path)]
        kwargs = {}
        if input_text is None:
            # Never block interactive prompts (e.g. "delete working files?") in tests.
            kwargs["stdin"] = subprocess.DEVNULL
        else:
            kwargs["input"] = input_text
        return subprocess.run(
            cmd, cwd=str(ROOT), env=self.cli_env(env_extra),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, **kwargs,
        )

    def task_dirs(self) -> List[Path]:
        if not self.output.exists():
            return []
        return sorted([p for p in self.output.iterdir() if p.is_dir()])

    def latest_task(self) -> Path:
        dirs = self.task_dirs()
        if not dirs:
            raise AssertionError("no task directory created")
        return dirs[-1]

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def _merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def read_report(task_dir: Path) -> Dict[str, Any]:
    return json.loads((task_dir / "reports" / "report.json").read_text(encoding="utf-8"))


def read_manifest(task_dir: Path) -> Dict[str, Any]:
    return json.loads((task_dir / "task.json").read_text(encoding="utf-8"))


def backend_ok(proc: subprocess.CompletedProcess, label: str = "") -> None:
    if proc.returncode not in (0,):
        raise AssertionError(f"{label} failed rc={proc.returncode}\nSTDOUT:\n{proc.stdout[-3000:]}\nSTDERR:\n{proc.stderr[-2000:]}")
