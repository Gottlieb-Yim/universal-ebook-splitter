"""Task directory allocation and checkpoint manifest handling."""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .utils import now_iso, read_json, write_json

TASK_DIR_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_任务(\d{3,})$")
MANIFEST_NAME = "task.json"


def create_task_dir(output_root: Path, date: Optional[str] = None, prefix: str = "任务") -> Tuple[Path, str]:
    """Atomically allocate a new task directory; never reuse an existing one."""
    output_root = Path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    date = date or datetime.now().strftime("%Y-%m-%d")
    max_seq = 0
    for child in output_root.iterdir():
        if not child.is_dir():
            continue
        m = TASK_DIR_RE.match(child.name)
        if m and m.group(1) == date:
            max_seq = max(max_seq, int(m.group(2)))
    seq = max_seq + 1
    while True:
        task_id = f"{date}_{prefix}{seq:03d}"
        task_dir = output_root / task_id
        try:
            task_dir.mkdir(parents=False, exist_ok=False)
            break
        except FileExistsError:
            seq += 1
            continue
    return task_dir, task_id


def init_task_dirs(task_dir: Path, books_dir: Optional[Path] = None) -> Dict[str, Path]:
    """Create working directories for a task.

    Deliverable books are written to `books_dir` (the configured output folder
    by default) instead of a per-task subfolder, so finished ebooks land
    directly in output/.
    """
    task_dir = Path(task_dir)
    books_path = Path(books_dir) if books_dir is not None else (task_dir / "books")
    dirs = {
        "root": task_dir,
        "books": books_path,
        "covers": task_dir / "covers",
        "metadata": task_dir / "metadata",
        "reports": task_dir / "reports",
        "work": task_dir / ".work",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    return dirs


def manifest_path(task_dir: Path) -> Path:
    return Path(task_dir) / MANIFEST_NAME


def load_manifest(task_dir: Path) -> Optional[Dict[str, Any]]:
    data = read_json(manifest_path(task_dir), None)
    return data if isinstance(data, dict) else None


def save_manifest(task_dir: Path, manifest: Dict[str, Any]) -> None:
    manifest["updated_at"] = now_iso()
    write_json(manifest_path(task_dir), manifest)


def new_manifest(task_id: str, source: Path, source_format: str, source_hash: str) -> Dict[str, Any]:
    ts = now_iso()
    return {
        "schema": 1,
        "task_id": task_id,
        "created_at": ts,
        "updated_at": ts,
        "status": "running",
        "project_version": "0.2.0",
        "source": {
            "input": str(source),
            "file_name": source.name,
            "format": source_format,
            "sha256": source_hash,
            "size": source.stat().st_size if source.exists() else 0,
        },
        "options": {},
        "deliverables_dir": "",
        "work_dir": "",
        "analysis": None,
        "normalization": {},
        "limitations": [],
        "warnings": [],
        "items": [],
        "report": None,
        "review": {"required": False, "completed": False, "boundaries": None},
    }


def collect_work_artifacts(
    manifest: Dict[str, Any],
    *,
    reports_dir: Optional[Path] = None,
    logs_dir: Optional[Path] = None,
) -> List[Path]:
    """Return the intermediate files/directories produced while splitting.

    Deliverable ebooks are stored directly in the output folder and are NOT
    included here; everything returned is safe to remove once the user agrees.
    """
    out: List[Path] = []
    task_dir = manifest.get("work_dir") or ""
    if not task_dir and manifest.get("report", {}).get("md_path"):
        task_dir = str(Path(manifest["report"]["md_path"]).parent.parent)
    if task_dir:
        out.append(Path(task_dir))
    task_id = manifest.get("task_id", "")
    if task_id and reports_dir is not None:
        out.append(Path(reports_dir) / f"{task_id}.json")
        out.append(Path(reports_dir) / f"{task_id}.md")
    if task_id and logs_dir is not None:
        out.append(Path(logs_dir) / f"{task_id}.log")
    return out


def remove_work_artifacts(paths: List[Path]) -> List[str]:
    """Delete the given working files/directories, preserving any deliverables."""
    removed: List[str] = []
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            continue
        try:
            if p.is_dir():
                legacy_books = p / "books"
                if legacy_books.is_dir() and any(legacy_books.iterdir()):
                    # Older layout kept deliverables inside the task directory:
                    # remove only the supporting work entries, keep books/.
                    for name in ("covers", "metadata", "reports", "rejected", ".work", "task.json"):
                        target = p / name
                        if target.is_dir():
                            shutil.rmtree(target, ignore_errors=True)
                            removed.append(str(target))
                        elif target.is_file():
                            target.unlink()
                            removed.append(str(target))
                    continue
                shutil.rmtree(p)
                removed.append(str(p))
            else:
                p.unlink()
                removed.append(str(p))
        except OSError:
            continue
    return removed
