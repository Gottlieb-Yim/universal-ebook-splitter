#!/usr/bin/env python3
"""Universal Ebook Splitter unified CLI.

Usage examples:
  python scripts/run.py analyze input/book.azw3
  python scripts/run.py split input/book.azw3
  python scripts/run.py split input/book.epub --format azw3
  python scripts/run.py split input/book.azw3 --review
  python scripts/run.py batch input/
  python scripts/run.py validate output/
  python scripts/run.py resume output/2026-12-30_任务001
  python scripts/run.py env
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

from ai.providers import create_provider  # noqa: E402
from core import calibre  # noqa: E402
from core.config import load_config, project_path, resolve_input  # noqa: E402
from core.models import EbookSplitterError, SourceDocument, DetectionResult  # noqa: E402
from core.pipeline import Pipeline  # noqa: E402
from core.tasks import collect_work_artifacts, load_manifest, remove_work_artifacts  # noqa: E402
from core.utils import compact_text, jaccard, read_json, shingles, sha256_file  # noqa: E402
from core.validator import ValidationService  # noqa: E402
from engines.detector import BookDetector  # noqa: E402
from engines.epub import EpubEngine  # noqa: E402
from engines.normalizer import SUPPORTED_INPUTS, detect_input_format, is_supported, normalize_source  # noqa: E402


# --------------------------------------------------------------------------- #
# review helpers
# --------------------------------------------------------------------------- #
def _normalize_review_items(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, dict):
        raw = raw.get("boundaries") or raw.get("spans") or raw.get("books") or []
    if not isinstance(raw, list):
        raise ValueError("人工确认 JSON 必须包含 boundaries/spans 列表。")
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("人工确认列表的每一项必须是对象。")
        idx = item.get("unit_index", item.get("start_unit"))
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            raise ValueError("人工确认项缺少整数 unit_index/start_unit。")
        out.append({
            "unit_index": idx,
            "title_hint": str(item.get("title_hint", item.get("title", "")) or ""),
            "author_hint": str(item.get("author_hint", item.get("author", "")) or ""),
        })
    return out


def load_review_file(path: str) -> List[Dict[str, Any]]:
    p = Path(path)
    if not p.is_absolute():
        p = (ROOT / p) if not p.exists() else p
    data = read_json(p, None)
    if data is None:
        raise ValueError(f"无法读取人工确认文件：{path}")
    return _normalize_review_items(data)


def _interactive_review(source: SourceDocument, det: DetectionResult) -> Optional[List[Dict[str, Any]]]:
    print("")
    print("========== 人工确认书籍边界 ==========")
    print(f"识别模式：{det.mode}  置信度：{det.confidence:.2f}  是否自动确认：{not det.requires_review}")
    for r in det.reasons:
        print(f"  · {r}")
    for w in det.warnings:
        print(f"  ! {w}")
    print("")
    print("内容单元列表（起始单元编号从 0 开始）：")
    hint_by_index = {c.unit_index: c for c in det.candidates}
    for u in source.units:
        c = hint_by_index.get(u.index)
        marker = f"候选 分数={c.score:.2f}" if c else ""
        print(f"  [{u.index:>3}] {u.title[:50]:<50} 词数={u.word_count:<5} {marker}")
    proposed: List[Dict[str, Any]] = []
    for i, sp in enumerate(det.spans):
        c = hint_by_index.get(sp.start_unit)
        proposed.append({
            "unit_index": sp.start_unit,
            "title_hint": sp.title_hint or (c.title_hint if c else ""),
            "author_hint": sp.author_hint or (c.author_hint if c else ""),
        })
    print("")
    if proposed:
        print("建议边界：" + "；".join(f"单元 {b['unit_index']} → 《{b['title_hint'] or '未命名'}》" for b in proposed))
    if not sys.stdin.isatty():
        print("当前不是交互终端，无法读取确认输入。请使用 --review-file <JSON> 提供边界。")
        return None
    print("操作：直接回车接受建议边界；输入以逗号分隔的起始单元编号（如 0,3,6）自定义；输入 q 取消。")
    try:
        answer = input("> ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if answer.lower() in ("q", "quit", "cancel", "n"):
        return None
    if not answer:
        if proposed and proposed[0]["unit_index"] == 0:
            return proposed
        if proposed:
            print("建议方案的第一个起点不是单元 0，无法直接接受。请输入以 0 开头的起始单元编号。")
        else:
            print("没有可接受的建议边界，请输入起始单元编号。")
        return None
    idxs: List[int] = []
    for part in answer.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            idxs.append(int(part))
        except ValueError:
            print(f"无法解析的单元编号：{part}（已取消）")
            return None
    idxs = sorted(set(idxs))
    out: List[Dict[str, Any]] = []
    for idx in idxs:
        if idx < 0 or idx >= len(source.units):
            print(f"单元编号超出范围：{idx}（已取消）")
            return None
        c = hint_by_index.get(idx)
        unit = source.units[idx]
        out.append({
            "unit_index": idx,
            "title_hint": (c.title_hint if c and c.title_hint else unit.title or f"Book {len(out) + 1}"),
            "author_hint": c.author_hint if c else "",
        })
    return out


def build_review_callback(args: argparse.Namespace):
    review_file = getattr(args, "review_file", None)
    want_review = bool(getattr(args, "review", False))
    if review_file:
        try:
            boundaries = load_review_file(review_file)
        except ValueError as exc:
            raise SystemExit(f"错误：{exc}")
        return lambda source, det: boundaries
    if want_review:
        return _interactive_review
    return None


# --------------------------------------------------------------------------- #
# output helpers
# --------------------------------------------------------------------------- #
def _status_exit(status: str) -> int:
    if status in ("completed", "completed_with_warnings"):
        return 0
    if status == "needs_review":
        return 2
    return 1


def _print_manifest_result(manifest: Dict[str, Any], as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return
    status = manifest.get("status", "")
    print("")
    print(f"任务：{manifest.get('task_id', '')}")
    print(f"状态：{status}  ({_status_label(status)})")
    task_dir = manifest.get("work_dir") or ""
    if not task_dir and manifest.get("report"):
        task_dir = str(Path(manifest["report"].get("md_path", "")).parent.parent)
    if task_dir:
        print(f"工作目录：{task_dir}")
    deliver_root = manifest.get("deliverables_dir") or ""
    if deliver_root:
        print(f"输出目录：{deliver_root}")
    if manifest.get("error"):
        print(f"错误：{manifest['error'].splitlines()[0]}")
    items = manifest.get("items", [])
    if items:
        print("交付结果：")
        for it in items:
            meta = it.get("metadata", {})
            val = it.get("validation") or {}
            cov = (val.get("stats") or {}).get("coverage")
            cov_s = f"，覆盖率 {cov * 100:.1f}%" if isinstance(cov, (int, float)) else ""
            ofn = it.get("output_filename") or "(无输出)"
            if ofn and not ("/" in ofn or "\\" in ofn) and deliver_root:
                shown = str(Path(deliver_root) / ofn)
            elif ofn and task_dir:
                shown = str(Path(task_dir) / ofn)
            else:
                shown = ofn
            print(
                f"  [{it.get('status', ''):<7}] {shown} "
                f"《{meta.get('title', '')}》 {val.get('overall', '')}{cov_s}"
            )
            if it.get("error"):
                print(f"            错误：{it['error']}")
    elif status == "needs_review":
        print("未自动拆分：请查看报告，并使用 --review（交互）或 --review-file <JSON> 确认边界后重新运行 / resume。")
    if manifest.get("report"):
        print(f"报告：{manifest['report'].get('md_path')}")
        print(f"JSON：{manifest['report'].get('json_path')}")


def _status_label(status: str) -> str:
    return {
        "completed": "完成",
        "completed_with_warnings": "完成（含警告）",
        "partial": "部分完成",
        "needs_review": "需要人工确认",
        "failed": "失败",
        "running": "处理中",
    }.get(status, status)


def _work_artifacts(manifest: Dict[str, Any], cfg: Dict[str, Any]) -> List[Path]:
    if manifest.get("work_files"):
        return [Path(p) for p in manifest["work_files"]]
    return collect_work_artifacts(
        manifest,
        reports_dir=project_path(cfg, "reports"),
        logs_dir=project_path(cfg, "logs"),
    )


def _cleanup_work_files(manifests: List[Dict[str, Any]], cfg: Dict[str, Any], *,
                        auto: Optional[bool], quiet: bool = False) -> None:
    """Ask whether to delete working files, keeping deliverable ebooks intact."""
    candidates: List[Path] = []
    seen = set()
    for manifest in manifests:
        if not manifest or manifest.get("status") == "needs_review":
            continue
        for p in _work_artifacts(manifest, cfg):
            key = str(p)
            if key not in seen:
                seen.add(key)
                candidates.append(p)
    existing = [p for p in candidates if p.exists()]
    if not existing:
        return
    if auto is False:
        if not quiet:
            print("已保留工作过程产生的文件（--keep-work）。")
        return
    if auto is None:
        if quiet:
            return
        print("")
        print("工作过程产生的其他文件：")
        for p in existing:
            print(f"  - {p}")
        try:
            answer = input(
                "是否删除工作过程产生的其他文件（封面、元数据、报告、日志等；"
                "output 文件夹中的拆分电子书会保留）？[y/N]: "
            )
        except (EOFError, KeyboardInterrupt, OSError):
            answer = ""
        if answer.strip().lower() not in ("y", "yes", "是"):
            print("已保留工作过程产生的文件。")
            return
    removed = remove_work_artifacts(existing)
    if not quiet:
        print(f"已删除 {len(removed)} 项工作过程产生的文件；拆分后的电子书已保留在输出目录。")


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #
def cmd_env(args: argparse.Namespace) -> int:
    cfg = load_config(getattr(args, "config", None))
    info = calibre.environment_report()
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print("环境检查结果")
    print(f"  操作系统          : {info.get('platform')} ({info.get('os')})")
    print(f"  Python            : {info.get('python_version')}  [{info.get('python_executable')}]")
    print(f"  工程根目录        : {info.get('project_root')}")
    c = info.get("calibre", {})
    print(f"  Calibre 已安装    : {'是' if c.get('installed') else '否'}")
    print(f"  Calibre 版本      : {c.get('version')}")
    print(f"  Calibre 路径      : {c.get('path')}")
    for tool, ok in (c.get("tools") or {}).items():
        print(f"    - {tool:<14}: {'可用' if ok else '不可用'}")
    cp = info.get("calibre_python", {})
    print(f"  calibre-debug     : {'可用' if cp.get('ok') else '不可用'}（{cp.get('detail', '')}）")
    print("  可选 Python 包    : " + ", ".join(f"{k}={'有' if v else '无'}" for k, v in (info.get("packages") or {}).items()))
    print("  目录可写性        : " + "; ".join(f"{Path(k).name}={v}" for k, v in (info.get("permissions") or {}).items()))
    print(f"  AI Provider       : {cfg.get('ai', {}).get('provider')}（启用={cfg.get('ai', {}).get('enabled')}；API Key 仅从环境变量读取）")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    cfg = load_config(getattr(args, "config", None))
    if getattr(args, "online", False):
        cfg["metadata"]["online_lookup"] = True
    if getattr(args, "ai", False):
        cfg["ai"]["enabled"] = True
    if getattr(args, "no_ai", False):
        cfg["ai"]["enabled"] = False
    pipeline = Pipeline(cfg, echo=None)
    path = resolve_input(args.file, cfg)
    result = pipeline.analyze_file(path)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    det = result["detection"]
    print(f"文件        : {result['source_file']}")
    print(f"格式        : {result['source_format']}（{result['source_size']} 字节）")
    print(f"归一化方式  : {result['normalization']}")
    print(f"内容单元    : {result['unit_count']} 个；目录条目 {result['toc_entries']} 个；约 {result['total_words']} 词")
    print(f"默认输出    : {result['default_output_format'] or '（无）'}")
    print(f"识别模式    : {result['mode']}；置信度 {result['confidence']:.2f}；需要人工确认={result['requires_review']}")
    print(f"识别书籍数  : {result['estimated_book_count'] if result['estimated_book_count'] is not None else '待确认'}（候选方案 {result['proposed_book_count']} 本）")
    for r in det.get("reasons", []):
        print(f"  · {r}")
    for w in det.get("warnings", []):
        print(f"  ! {w}")
    for c in det.get("candidates", []):
        print(
            f"  候选单元 {c['unit_index']:>3}: 分数={c['score']:.2f} 强信号={'是' if c['strong'] else '否'} "
            f"《{c.get('title_hint', '')}》 {c.get('author_hint', '')}  [{', '.join(c.get('signals', []))}]"
        )
    for s in det.get("spans", []):
        print(f"  方案：单元 {s['start_unit']}–{s['end_unit'] - 1}  《{s.get('title_hint', '')}》 作者：{s.get('author_hint') or '未确认'}")
    if result.get("requires_review"):
        print("内容单元（用于 --review-file 人工边界，unit_index 从 0 开始）：")
        for u in result.get("units", []):
            print(f"  [{u['index']:>3}] {u['title'][:55]:<55} 词数={u['word_count']}")
    if result.get("limitations"):
        print("技术限制：")
        for lim in result["limitations"]:
            print(f"  - {lim}")
    if result.get("global_metadata"):
        gm = result["global_metadata"]
        print(f"源元数据    : title={gm.get('title', '')!r}, authors={gm.get('authors', [])}, isbn={gm.get('isbn', '')!r}, cover={'有' if gm.get('cover') else '无'}")
    return 0


def _prepare_cfg_and_callbacks(args: argparse.Namespace):
    cfg = load_config(getattr(args, "config", None))
    if getattr(args, "online", False):
        cfg["metadata"]["online_lookup"] = True
    if getattr(args, "ai", False):
        cfg["ai"]["enabled"] = True
    if getattr(args, "no_ai", False):
        cfg["ai"]["enabled"] = False
    cb = build_review_callback(args)
    return cfg, cb


def _cleanup_auto(args: argparse.Namespace) -> Optional[bool]:
    if getattr(args, "cleanup", False):
        return True
    if getattr(args, "keep_work", False):
        return False
    return None


def cmd_split(args: argparse.Namespace) -> int:
    cfg, cb = _prepare_cfg_and_callbacks(args)
    path = resolve_input(args.file, cfg)
    echo = (lambda s: print(s, file=sys.stderr)) if args.json else print
    pipeline = Pipeline(cfg, review_callback=cb, echo=echo)
    manifest = pipeline.process_source(path, requested_format=getattr(args, "format", None), review_callback=cb)
    _print_manifest_result(manifest, as_json=args.json)
    _cleanup_work_files([manifest], cfg, auto=_cleanup_auto(args), quiet=bool(args.json))
    return _status_exit(manifest.get("status", "failed"))


def _iter_input_files(target: Path, recursive: bool) -> List[Path]:
    if target.is_file():
        return [target]
    files: List[Path] = []
    iterator = target.rglob("*") if recursive else target.iterdir()
    for p in sorted(iterator):
        if p.is_file() and not p.name.startswith("."):
            files.append(p)
    return files


def cmd_batch(args: argparse.Namespace) -> int:
    cfg, cb = _prepare_cfg_and_callbacks(args)
    target = resolve_input(args.input, cfg)
    if not target.exists():
        raise EbookSplitterError(f"批量输入路径不存在：{target}")
    all_files = _iter_input_files(target, args.recursive)
    candidates = [p for p in all_files if is_supported(p)]
    skipped = [p for p in all_files if not is_supported(p)]
    if not candidates:
        print("未找到受支持的电子书文件。支持：" + ", ".join(sorted(SUPPORTED_INPUTS)))
        return 1
    pipeline = Pipeline(cfg, review_callback=cb, echo=print)
    seen_hashes: Dict[str, Path] = {}
    results: List[Tuple[Path, Dict[str, Any]]] = []
    skipped_dups: List[Tuple[Path, Path]] = []
    for p in candidates:
        digest = sha256_file(p)
        if digest in seen_hashes and not args.no_dedup:
            skipped_dups.append((p, seen_hashes[digest]))
            print(f"跳过重复源文件（内容哈希相同）：{p.name} == {seen_hashes[digest].name}")
            continue
        seen_hashes[digest] = p
        print(f"\n===== 批量处理：{p.name} =====")
        try:
            manifest = pipeline.process_source(p, requested_format=getattr(args, "format", None), review_callback=cb)
        except EbookSplitterError as exc:
            print(f"处理 {p.name} 失败：[{exc.code}] {exc.message}")
            results.append((p, {"status": "failed", "task_id": "", "error": exc.message, "items": [], "report": {}}))
            continue
        results.append((p, manifest))
    print("\n========== 批量汇总 ==========")
    exit_code = 0
    for p, m in results:
        st = m.get("status", "failed")
        delivered = sum(1 for i in m.get("items", []) if i.get("status") in ("done", "warning"))
        print(f"  {p.name}: {st}（{_status_label(st)}），交付 {delivered} 本，任务 {m.get('task_id', '')}，报告 {(m.get('report') or {}).get('md_path', '')}")
        code = _status_exit(st)
        if code == 1:
            exit_code = 1
        elif code == 2 and exit_code == 0:
            exit_code = 2
    if skipped:
        print(f"  跳过不支持的文件 {len(skipped)} 个：" + "、".join(p.name for p in skipped[:8]))
    if skipped_dups:
        print(f"  跳过重复源文件 {len(skipped_dups)} 个")
    _cleanup_work_files([m for _, m in results], cfg, auto=_cleanup_auto(args), quiet=bool(args.json))
    if args.json:
        print(json.dumps([{"file": str(p), "status": m.get("status"), "task_id": m.get("task_id"), "report": m.get("report")} for p, m in results], ensure_ascii=False, indent=2))
    return exit_code


def cmd_resume(args: argparse.Namespace) -> int:
    cfg, cb = _prepare_cfg_and_callbacks(args)
    task_dir = Path(args.task)
    if not task_dir.is_absolute():
        task_dir = (Path.cwd() / task_dir) if task_dir.exists() else (ROOT / task_dir)
    task_dir = task_dir.resolve()
    manifest = load_manifest(task_dir)
    if manifest is None:
        print(f"错误：{task_dir} 中没有找到 task.json，无法恢复。")
        return 1
    input_path = Path(manifest.get("source", {}).get("input", ""))
    if not input_path.is_file():
        print(f"错误：任务记录的源文件不存在：{input_path}")
        return 1
    echo = (lambda s: print(s, file=sys.stderr)) if args.json else print
    pipeline = Pipeline(cfg, review_callback=cb, echo=echo)
    manifest = pipeline.process_source(
        input_path, resume_task_dir=task_dir, existing_manifest=manifest, review_callback=cb
    )
    _print_manifest_result(manifest, as_json=args.json)
    _cleanup_work_files([manifest], cfg, auto=_cleanup_auto(args), quiet=bool(args.json))
    return _status_exit(manifest.get("status", "failed"))


def _collect_validate_targets(target: Path) -> List[Path]:
    exts = {"epub", "azw3", "mobi", "azw", "pdf", "docx", "txt"}
    if target.is_file():
        return [target]
    out: List[Path] = []
    if target.is_dir():
        for p in sorted(target.rglob("*")):
            if p.is_file() and p.suffix.lower().lstrip(".") in exts and ".work" not in p.parts:
                out.append(p)
    return out


def cmd_validate(args: argparse.Namespace) -> int:
    cfg = load_config(getattr(args, "config", None))
    target = Path(args.target)
    if not target.is_absolute():
        target = (Path.cwd() / target) if target.exists() else (ROOT / target)
    targets = _collect_validate_targets(target)
    if not targets:
        print(f"未在 {target} 找到可验证的电子书文件（epub/azw3/mobi/pdf/docx/txt）。")
        return 1
    service = ValidationService(
        cfg,
        work_dir=project_path(cfg, "cache") / "tmp" / "validate_cli",
        log_path=project_path(cfg, "logs") / "validate.log",
    )
    results: List[Dict[str, Any]] = []
    seen: List[Dict[str, Any]] = []
    dup_thr = float(cfg.get("validation", {}).get("duplicate_jaccard", 0.85))
    size = int(cfg.get("validation", {}).get("shingle_size", 8))
    step = int(cfg.get("validation", {}).get("shingle_step", 4))
    worst = 0
    for p in targets:
        rep, text = service.standalone_validate(p)
        if text:
            sh = shingles(text, size, step)
            dup = None
            for rec in seen:
                j = jaccard(sh, rec["shingles"])
                if j >= dup_thr:
                    dup = (rec["path"], j)
                    break
            if dup:
                rep.add("重复书籍", "FAIL", f"与 {dup[0].name} 内容重复度 {dup[1] * 100:.1f}%")
                rep.finalize()
            else:
                rep.add("重复书籍", "PASS", "未发现与本次其他待验证文件的明显重复")
            seen.append({"path": p, "shingles": sh})
        results.append({"path": str(p), "overall": rep.overall, "checks": rep.to_dict()["checks"], "stats": {k: v for k, v in rep.stats.items() if k != "actual_metadata"}})
        if rep.overall == "FAIL":
            worst = 1
        elif rep.overall == "WARNING" and worst == 0:
            worst = 0
        if not args.json:
            print(f"[{rep.overall:<7}] {p}")
            for c in rep.checks:
                if c.status != "PASS":
                    print(f"    {c.status:<7} {c.name}：{c.detail}")
    if args.json:
        print(json.dumps({"target": str(target), "results": results}, ensure_ascii=False, indent=2))
    else:
        counts = {k: sum(1 for r in results if r["overall"] == k) for k in ("PASS", "WARNING", "FAIL")}
        print(f"\n验证完成：共 {len(results)} 个文件；PASS {counts['PASS']}，WARNING {counts['WARNING']}，FAIL {counts['FAIL']}")
    return worst


# --------------------------------------------------------------------------- #
def _add_cleanup_flags(p: argparse.ArgumentParser) -> None:
    group = p.add_mutually_exclusive_group()
    group.add_argument("--cleanup", action="store_true", help="拆分结束后直接删除工作过程产生的文件（封面/元数据/报告/日志等）")
    group.add_argument("--keep-work", action="store_true", help="拆分结束后保留工作过程产生的文件（默认会询问）")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run.py",
        description="Universal Ebook Splitter - 通用智能电子书合集识别、拆分、元数据、转换与验证工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python scripts/run.py analyze input/book.azw3\n"
            "  python scripts/run.py split input/book.azw3\n"
            "  python scripts/run.py split input/book.epub --format azw3\n"
            "  python scripts/run.py split input/book.azw3 --review\n"
            "  python scripts/run.py batch input/\n"
            "  python scripts/run.py validate output/\n"
            "  python scripts/run.py resume output/2026-12-30_任务001\n"
            "  python scripts/run.py env\n"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", help="额外的 JSON 配置文件（与 config/default.json 深度合并）")
        p.add_argument("--online", action="store_true", help="启用公开书目数据库补全（仅发送 ISBN；默认关闭）")
        p.add_argument("--ai", action="store_true", help="启用 AI 语义审核（需要环境变量中的 API Key）")
        p.add_argument("--no-ai", action="store_true", help="禁用 AI 语义审核（即使配置/环境已启用）")
        p.add_argument("--json", action="store_true", help="以 JSON 输出结果")

    p_env = sub.add_parser("env", help="检查 Python、Calibre 与目录权限")
    add_common(p_env)
    p_env.set_defaults(func=cmd_env)

    p_an = sub.add_parser("analyze", help="只读分析合集结构、识别书籍边界与置信度")
    p_an.add_argument("file", help="输入电子书路径")
    add_common(p_an)
    p_an.set_defaults(func=cmd_analyze)

    p_sp = sub.add_parser("split", help="拆分单本合集，成品直接输出到 output 文件夹并生成报告")
    p_sp.add_argument("file", help="输入电子书路径")
    p_sp.add_argument("--format", "--to", dest="format", help="目标格式：epub/azw3/mobi/pdf/docx/txt（默认按源格式）")
    p_sp.add_argument("--review", action="store_true", help="边界不确定时进入交互确认（或配合 --review-file 使用）")
    p_sp.add_argument("--review-file", help="人工确认边界 JSON 文件（可用 analyze --json 的 spans 格式或 boundaries 列表）")
    _add_cleanup_flags(p_sp)
    add_common(p_sp)
    p_sp.set_defaults(func=cmd_split)

    p_b = sub.add_parser("batch", help="批量处理目录或文件列表")
    p_b.add_argument("input", help="包含电子书的目录（或单个文件）")
    p_b.add_argument("--format", "--to", dest="format", help="统一目标格式")
    p_b.add_argument("--review", action="store_true", help="边界不确定时进入交互确认")
    p_b.add_argument("--review-file", help="人工确认边界 JSON（同一份边界仅适用于对应文件；批量推荐逐本处理）")
    p_b.add_argument("--recursive", action="store_true", help="递归扫描子目录")
    p_b.add_argument("--no-dedup", action="store_true", help="不跳过内容哈希相同的重复源文件")
    _add_cleanup_flags(p_b)
    add_common(p_b)
    p_b.set_defaults(func=cmd_batch)

    p_v = sub.add_parser("validate", help="独立复检已生成的电子书（结构/元数据/目录/封面/重复）")
    p_v.add_argument("target", help="电子书文件或目录（例如 output/ 或某个任务目录）")
    add_common(p_v)
    p_v.set_defaults(func=cmd_validate)

    p_r = sub.add_parser("resume", help="恢复中断/待确认/部分失败的任务，复用已通过校验的成品")
    p_r.add_argument("task", help="任务目录（例如 output/2026-12-30_任务001）")
    p_r.add_argument("--review", action="store_true", help="人工确认边界（当任务尚未保存方案时）")
    p_r.add_argument("--review-file", help="人工确认边界 JSON 文件")
    _add_cleanup_flags(p_r)
    add_common(p_r)
    p_r.set_defaults(func=cmd_resume)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except EbookSplitterError as exc:
        print(f"错误 [{exc.code}]：{exc.message}")
        if getattr(exc, "detail", ""):
            tail = exc.detail.strip().splitlines()[-3:]
            for line in tail:
                print(f"  {line}")
        return 1
    except SystemExit:
        raise
    except KeyboardInterrupt:
        print("\n已取消。")
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"意外错误：{type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
