"""Calibre command-line integration (ebook-convert, ebook-meta, calibre-debug).

No third-party Python packages are imported.  Every call is explicit, has a
timeout and never invokes DRM removal tools or plugins.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .models import CalibreError, CalibreUnavailableError, DRMProtectedError
from .utils import now_iso

IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

_DRM_PATTERNS = re.compile(
    r"(drm|encrypted|encryption|decrypt|locked|protected by|remove drm|kindle pid)",
    re.IGNORECASE,
)


def _candidate_dirs() -> List[Path]:
    dirs: List[Path] = []
    env_dir = os.environ.get("CALIBRE_PATH")
    if env_dir:
        dirs.append(Path(env_dir))
    for name in ("ebook-convert", "ebook-convert.exe"):
        found = shutil.which(name)
        if found:
            dirs.append(Path(found).parent)
    if IS_WINDOWS:
        for base in (
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            if not base:
                continue
            dirs.extend(
                [
                    Path(base) / "Calibre2",
                    Path(base) / "Calibre",
                    Path(base) / "Programs" / "Calibre",
                ]
            )
    else:
        dirs.extend([Path("/Applications/calibre.app/Contents/MacOS"), Path("/usr/bin"), Path("/usr/local/bin")])
    # de-duplicate preserving order
    seen, out = set(), []
    for d in dirs:
        key = str(d).lower()
        if key not in seen and d.is_dir():
            seen.add(key)
            out.append(d)
    return out


def tool_path(name: str) -> Optional[Path]:
    exe = name + (".exe" if IS_WINDOWS else "")
    for d in _candidate_dirs():
        for cand in (d / exe, d / name):
            if cand.is_file():
                return cand
    found = shutil.which(exe) or shutil.which(name)
    return Path(found) if found else None


def _base_env() -> Dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def run_command(
    cmd: List[str],
    timeout: int = 300,
    log_path: Optional[Path] = None,
    cwd: Optional[Path] = None,
    redact: bool = False,
) -> Tuple[int, str, str]:
    """Run a command, returning (returncode, stdout, stderr)."""
    display = list(cmd)
    if redact:
        # never persist credentials if a URL carrying a key is ever passed
        display = [re.sub(r"([?&]key=)[^&]+", r"\1***", p) for p in display]
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n[{now_iso()}] $ {' '.join(display)}\n")
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=_base_env(),
            cwd=str(cwd) if cwd else None,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = (exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        msg = f"Command timed out after {timeout}s: {' '.join(display)}"
        if log_path:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(msg + "\n" + err + "\n")
        return 124, out, (err + "\n" + msg).strip()
    except OSError as exc:
        msg = f"Failed to start command: {exc}"
        if log_path:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(msg + "\n")
        return 127, "", msg
    out = (proc.stdout or b"").decode("utf-8", "replace")
    err = (proc.stderr or b"").decode("utf-8", "replace")
    if log_path:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(out)
            if err:
                fh.write("\n[stderr]\n" + err)
            fh.write(f"\n[exit {proc.returncode}]\n")
    return proc.returncode, out, err


def _looks_like_drm(text: str) -> bool:
    return bool(_DRM_PATTERNS.search(text or ""))


def convert_to_epub(
    source: Path,
    dest: Path,
    fmt: str,
    timeout: int = 300,
    log_path: Optional[Path] = None,
) -> Path:
    """Convert a non-EPUB ebook to a working EPUB with Calibre."""
    exe = tool_path("ebook-convert")
    if not exe:
        raise CalibreUnavailableError("未找到 Calibre 的 ebook-convert。请安装 Calibre 或设置 CALIBRE_PATH。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    cmd = [str(exe), str(source), str(dest), "--no-default-epub-cover"]
    code, out, err = run_command(cmd, timeout=timeout, log_path=log_path)
    if code != 0 or not dest.exists() or dest.stat().st_size < 100:
        combined = (err or "") + "\n" + (out or "")
        if _looks_like_drm(combined):
            raise DRMProtectedError(
                "Calibre 无法转换该文件，输出提示文件受 DRM/加密保护。本项目不会绕过 DRM。",
                detail=combined[-1200:],
            )
        raise CalibreError(f"Calibre 无法将 {source.name} 转换为 EPUB（退出码 {code}）。", detail=combined[-1600:])
    return dest


def convert_ebook(
    source: Path,
    dest: Path,
    target_format: str,
    timeout: int = 300,
    log_path: Optional[Path] = None,
    extra_args: Optional[List[str]] = None,
) -> Path:
    """Convert source ebook to target format with Calibre."""
    exe = tool_path("ebook-convert")
    if not exe:
        raise CalibreUnavailableError("未找到 Calibre 的 ebook-convert。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    cmd = [str(exe), str(source), str(dest)]
    if target_format == "epub":
        cmd.append("--no-default-epub-cover")
    if extra_args:
        cmd.extend(extra_args)
    code, out, err = run_command(cmd, timeout=timeout, log_path=log_path)
    if code != 0 or not dest.exists() or dest.stat().st_size < 100:
        combined = (err or "") + "\n" + (out or "")
        if _looks_like_drm(combined):
            raise DRMProtectedError(
                "Calibre 转换输出提示 DRM/加密问题。本项目不会绕过 DRM。", detail=combined[-1200:]
            )
        raise CalibreError(
            f"Calibre 无法将 {source.name} 转换为 {target_format}（退出码 {code}）。", detail=combined[-1600:]
        )
    return dest


def get_cover(source: Path, dest: Path, timeout: int = 120, log_path: Optional[Path] = None) -> bool:
    """Extract embedded cover with ebook-meta --get-cover. Returns True on success."""
    exe = tool_path("ebook-meta")
    if not exe:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    code, out, err = run_command([str(exe), str(source), "--get-cover", str(dest)], timeout=timeout, log_path=log_path)
    return code == 0 and dest.exists() and dest.stat().st_size > 0


def read_metadata(source: Path, timeout: int = 60, log_path: Optional[Path] = None) -> Dict[str, Any]:
    """Read metadata with ebook-meta into a best-effort dictionary."""
    exe = tool_path("ebook-meta")
    if not exe:
        raise CalibreUnavailableError("未找到 Calibre 的 ebook-meta。")
    code, out, err = run_command([str(exe), str(source)], timeout=timeout, log_path=log_path)
    if code != 0:
        raise CalibreError(f"ebook-meta 读取失败：{source.name}", detail=(err or out)[-1000:])
    meta: Dict[str, Any] = {"_raw": out}
    for line in out.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if not key or not value:
            continue
        if key in {"title", "author(s)", "publisher", "language", "series", "tags", "identifiers", "published"}:
            meta[key] = value
    return meta


def calibre_version(timeout: int = 30) -> Dict[str, Any]:
    info: Dict[str, Any] = {"installed": False, "path": None, "version": None, "tools": {}}
    exe = tool_path("ebook-convert")
    if exe:
        info["installed"] = True
        info["path"] = str(exe.parent)
    for name in ("ebook-convert", "ebook-meta", "calibre-debug", "calibredb"):
        info["tools"][name] = bool(tool_path(name))
    if exe:
        code, out, err = run_command([str(exe), "--version"], timeout=timeout)
        text = (out or err or "").strip().splitlines()
        if code == 0 and text:
            info["version"] = text[0].strip()
    return info


def check_calibre_python(timeout: int = 60) -> Dict[str, Any]:
    """Ask calibre-debug to run a tiny pure-stdlib script (no third-party deps needed)."""
    exe = tool_path("calibre-debug")
    if not exe:
        return {"ok": False, "detail": "calibre-debug not found"}
    script = "import sys; print('CALIBRE_PY_OK', sys.version.split()[0])"
    code, out, err = run_command([str(exe), "-c", script], timeout=timeout)
    ok = code == 0 and "CALIBRE_PY_OK" in out
    return {"ok": ok, "detail": (out.strip().splitlines()[-1] if ok and out.strip() else (err or out).strip()[-300:])}


def environment_report(calibre_dir: Optional[str] = None) -> Dict[str, Any]:
    """Collect local environment facts for `run.py env` and the dev report."""
    from . import config as config_mod

    info: Dict[str, Any] = {
        "platform": sys.platform,
        "os": os.name,
        "python_version": sys.version.split()[0],
        "python_executable": sys.executable,
        "project_root": str(config_mod.ROOT),
        "calibre": calibre_version(),
        "calibre_python": check_calibre_python() if tool_path("calibre-debug") else {"ok": False, "detail": "not found"},
        "packages": {},
        "permissions": {},
    }
    for mod in ("lxml", "bs4", "pytest", "PIL", "fitz", "pypdf", "docx", "ebooklib", "requests", "yaml"):
        try:
            __import__(mod)
            info["packages"][mod] = True
        except Exception:
            info["packages"][mod] = False
    for key in ("input", "output", "reports", "logs", "cache"):
        p = config_mod.project_path(config_mod.load_config(), key)
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".write_probe"
        try:
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            info["permissions"][str(p)] = "writable"
        except OSError as exc:
            info["permissions"][str(p)] = f"NOT writable: {exc}"
    return info
