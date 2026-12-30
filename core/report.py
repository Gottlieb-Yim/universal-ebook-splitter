"""Human-readable Markdown and machine-readable JSON reports."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from .utils import atomic_write_text, now_iso, write_json

STATUS_LABEL = {
    "completed": "完成",
    "completed_with_warnings": "完成（有警告）",
    "partial": "部分完成（存在未交付书籍）",
    "needs_review": "需要人工确认",
    "failed": "失败",
    "running": "处理中",
    "done": "完成",
    "warning": "完成（有警告）",
    "skipped": "已跳过",
}


def _cell(value: Any, limit: int = 0) -> str:
    text = "" if value is None else str(value)
    text = text.replace("|", "\\|").replace("\n", " ").strip()
    if limit and len(text) > limit:
        text = text[: limit - 1] + "…"
    return text or "—"


def build_report(manifest: Dict[str, Any]) -> Dict[str, Any]:
    source = manifest.get("source", {})
    analysis = manifest.get("analysis") or {}
    opts = manifest.get("options", {})
    items_out: List[Dict[str, Any]] = []
    for it in manifest.get("items", []):
        meta = it.get("metadata", {})
        val = it.get("validation") or {}
        checks = val.get("checks", [])
        stats = val.get("stats", {})
        missing = meta.get("missing_fields", [])
        tracked = ["title", "authors", "publisher", "published_date", "isbn", "language", "cover"]
        filled = 0
        for f in tracked:
            if f == "cover":
                if meta.get("cover"):
                    filled += 1
            elif meta.get(f):
                filled += 1
        ofn = it.get("output_filename", "")
        if manifest.get("_deliverables_dir"):
            deliver_root = Path(manifest["_deliverables_dir"])
        elif manifest.get("deliverables_dir"):
            deliver_root = Path(manifest["deliverables_dir"])
        elif manifest.get("_task_dir"):
            deliver_root = Path(manifest["_task_dir"]) / "books"
        else:
            deliver_root = None
        if ofn and deliver_root is not None:
            if "/" in ofn or "\\" in ofn:
                opath = str(Path(manifest.get("_task_dir") or deliver_root) / ofn)
            else:
                opath = str(deliver_root / ofn)
        else:
            opath = ofn
        items_out.append({
            "index": it.get("index", 0) + 1,
            "title": meta.get("title", ""),
            "authors": meta.get("authors", []),
            "author_sort": meta.get("author_sort", ""),
            "output_format": it.get("output_format", ""),
            "output_filename": it.get("output_filename", ""),
            "output_path": opath,
            "metadata_complete": len(missing) == 0,
            "metadata_completeness": round(filled / len(tracked), 3),
            "metadata_missing": missing,
            "metadata": meta,
            "cover_status": meta.get("cover_status", "missing"),
            "cover_source": meta.get("cover_source", ""),
            "content_integrity": {
                "overall": val.get("overall", "FAIL"),
                "coverage": stats.get("coverage"),
                "length_ratio": stats.get("length_ratio"),
                "chapter_matched": stats.get("chapter_matched"),
                "chapter_expected": stats.get("chapter_expected"),
                "images_present": stats.get("images_present"),
                "images_expected": stats.get("images_expected"),
                "toc_entries": stats.get("toc_entries"),
            },
            "validation": val,
            "warnings": it.get("warnings", []),
            "error": it.get("error", ""),
            "final_status": it.get("status", "pending"),
            "final_status_label": STATUS_LABEL.get(it.get("status", "pending"), it.get("status", "")),
            "output_size": (stats or {}).get("sha256_size"),
        })
    delivered = [i for i in items_out if i["final_status"] in ("done", "warning")]
    failed = [i for i in items_out if i["final_status"] == "failed"]
    mode = analysis.get("mode")
    spans = analysis.get("spans", [])
    proposed = len(spans) if spans else None
    detected = len(items_out) if items_out else (1 if mode == "single" else proposed)
    if manifest.get("status") == "needs_review" and not items_out:
        detected = proposed if mode in ("multi", "uncertain") and proposed else None
    report = {
        "report_version": 1,
        "generated_at": now_iso(),
        "task_id": manifest.get("task_id", ""),
        "task_status": manifest.get("status", ""),
        "task_status_label": STATUS_LABEL.get(manifest.get("status", ""), manifest.get("status", "")),
        "source_file": source.get("input", ""),
        "source_file_name": source.get("file_name", ""),
        "source_format": source.get("format", ""),
        "source_sha256": source.get("sha256", ""),
        "target_format": opts.get("target_format", ""),
        "requested_format": opts.get("requested_format"),
        "detected_book_count": detected,
        "proposed_book_count": proposed,
        "delivered_count": len(delivered),
        "failed_count": len(failed),
        "summary": {
            "detected": detected,
            "delivered": len(delivered),
            "failed": len(failed),
            "pending_review": sum(1 for i in items_out if i["final_status"] == "needs_review"),
            "total_words": sum(u.get("word_count", 0) for u in []),
        },
        "detection": analysis,
        "review": manifest.get("review", {}),
        "ai": {
            "enabled": bool(opts.get("ai_enabled", False)),
            "used": bool(analysis.get("ai_used", False)),
            "provider": analysis.get("ai_provider", "") or opts.get("ai_provider", ""),
        },
        "normalization": manifest.get("normalization", {}),
        "limitations": manifest.get("limitations", []),
        "warnings": manifest.get("warnings", []),
        "error": manifest.get("error", ""),
        "items": items_out,
    }
    total_words = 0
    for it in items_out:
        st = (it.get("validation") or {}).get("stats", {})
        total_words += int(st.get("expected_chars", 0) or 0)
    report["summary"]["total_expected_chars"] = total_words
    return report


def render_markdown(report: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"# 电子书拆分处理报告：{report.get('task_id', '')}")
    lines.append("")
    lines.append(f"- 任务状态：**{report.get('task_status_label', '')}** (`{report.get('task_status', '')}`)")
    lines.append(f"- 生成时间：{report.get('generated_at', '')}")
    lines.append(f"- 原始文件：`{report.get('source_file', '')}`")
    lines.append(f"- 原始格式：`{report.get('source_format', '')}`")
    lines.append(f"- 识别/计划书籍数：{report.get('detected_book_count')}")
    lines.append(f"- 已交付：{report.get('delivered_count')}；失败/未交付：{report.get('failed_count')}")
    lines.append(f"- 输出格式：`{report.get('target_format', '')}`")
    lines.append("")

    det = report.get("detection") or {}
    lines.append("## 一、合集识别结论")
    lines.append("")
    lines.append(f"- 模式：`{det.get('mode', '')}`；综合置信度：{det.get('confidence', 0)}；是否需要人工确认：{det.get('requires_review', False)}")
    lines.append(f"- 归一化方式：`{(report.get('normalization') or {}).get('method', '')}`")
    for r in det.get("reasons", []):
        lines.append(f"- 依据：{r}")
    for w in det.get("warnings", []):
        lines.append(f"- 警告：{w}")
    if det.get("ai_used"):
        lines.append(f"- AI 交叉验证：已使用（{det.get('ai_provider', '')}）")
    else:
        lines.append("- AI 交叉验证：未使用（本地规则引擎独立完成）")
    lines.append("")
    cands = det.get("candidates", [])
    if cands:
        lines.append("| 单元 | 分数 | 强信号 | 置信度 | 标题提示 | 作者提示 | 证据 |")
        lines.append("|---:|---:|:---:|---:|---|---|---|")
        for c in cands:
            lines.append(
                f"| {c.get('unit_index')} | {c.get('score')} | {'是' if c.get('strong') else '否'} | {c.get('confidence')} | "
                f"{_cell(c.get('title_hint'), 40)} | {_cell(c.get('author_hint'), 30)} | {_cell('；'.join(c.get('evidence', [])), 80)} |"
            )
        lines.append("")

    lines.append("## 二、书籍交付明细")
    lines.append("")
    items = report.get("items", [])
    if not items:
        lines.append("本次未生成任何书籍成品。")
        lines.append("")
    else:
        lines.append("| # | 书名 | 作者 | 输出格式 | 输出文件名 | 元数据完整 | 封面状态 | 内容覆盖率 | 最终状态 |")
        lines.append("|---:|---|---|---|---|:---:|---|---:|---|")
        for it in items:
            meta_ok = "是" if it.get("metadata_complete") else f"否（缺 {len(it.get('metadata_missing', []))} 项）"
            cov = it.get("content_integrity", {}).get("coverage")
            cov_s = f"{cov * 100:.1f}%" if isinstance(cov, (int, float)) else "—"
            lines.append(
                f"| {it['index']} | {_cell(it.get('title'), 50)} | {_cell('、'.join(it.get('authors', [])), 30)} | "
                f"{_cell(it.get('output_format'))} | {_cell(it.get('output_filename'), 60)} | {meta_ok} | "
                f"{_cell(it.get('cover_status'))} | {cov_s} | {_cell(it.get('final_status_label'))} |"
            )
        lines.append("")
        for it in items:
            lines.append(f"### 第 {it['index']} 本：{it.get('title') or '（无标题）'}")
            lines.append("")
            lines.append(f"- 作者：{'、'.join(it.get('authors', [])) or '（缺失）'}")
            lines.append(f"- 输出：`{it.get('output_filename', '')}`（{it.get('output_format', '')}）")
            lines.append(f"- 最终状态：{it.get('final_status_label')} (`{it.get('final_status')}`)")
            lines.append(f"- 元数据完整度：{it.get('metadata_completeness', 0) * 100:.0f}%；缺失字段：{', '.join(it.get('metadata_missing', [])) or '无'}")
            fs = (it.get("metadata") or {}).get("field_sources", {})
            if fs:
                lines.append("- 字段来源：" + "；".join(f"{k}←{v}" for k, v in fs.items()))
            lines.append(f"- 封面：{it.get('cover_status')}；来源：{it.get('cover_source') or '—'}")
            if it.get("error"):
                lines.append(f"- 错误：{it['error']}")
            for w in it.get("warnings", []):
                lines.append(f"- 警告：{w}")
            val = it.get("validation") or {}
            checks = val.get("checks", [])
            if checks:
                lines.append("")
                lines.append("| 检查项 | 结果 | 说明 |")
                lines.append("|---|---|---|")
                for c in checks:
                    lines.append(f"| {_cell(c.get('name'))} | {c.get('status')} | {_cell(c.get('detail'), 160)} |")
            lines.append("")
    if report.get("limitations"):
        lines.append("## 三、格式与技术限制")
        lines.append("")
        for lim in report["limitations"]:
            lines.append(f"- {lim}")
        lines.append("")
    if report.get("warnings"):
        lines.append("## 四、任务级警告")
        lines.append("")
        for w in report["warnings"]:
            lines.append(f"- {w}")
        lines.append("")
    if report.get("error"):
        lines.append("## 五、任务级错误")
        lines.append("")
        lines.append(f"```\n{report['error']}\n```")
        lines.append("")
    lines.append("## 六、交付文件")
    lines.append("")
    delivered_items = [it for it in items if it.get("final_status") in ("done", "warning") and it.get("output_filename")]
    if delivered_items:
        for it in delivered_items:
            lines.append(f"- {it.get('output_path') or it.get('output_filename')}")
    else:
        lines.append("- 未生成任何可交付的电子书（没有通过验证的成品，或任务需要人工确认）。")
    lines.append("")
    return "\n".join(lines)


def write_reports(task_dir: Path, manifest: Dict[str, Any], global_reports_dir: Optional[Path] = None) -> Dict[str, Any]:
    manifest_view = dict(manifest)
    manifest_view["_task_dir"] = str(task_dir)
    report = build_report(manifest_view)
    report["md_path"] = str(Path(task_dir) / "reports" / "report.md")
    report["json_path"] = str(Path(task_dir) / "reports" / "report.json")
    write_json(Path(task_dir) / "reports" / "report.json", report)
    atomic_write_text(Path(task_dir) / "reports" / "report.md", render_markdown(report))
    if global_reports_dir is not None:
        global_reports_dir.mkdir(parents=True, exist_ok=True)
        write_json(global_reports_dir / f"{manifest.get('task_id', 'task')}.json", report)
        atomic_write_text(global_reports_dir / f"{manifest.get('task_id', 'task')}.md", render_markdown(report))
    return report
