"""End-to-end orchestration: analyze, split, convert, validate, report, resume."""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ai.service import review_boundaries_with_ai
from engines.detector import BookDetector, apply_manual_review
from engines.epub import EpubEngine
from engines.normalizer import detect_input_format, is_supported, normalize_source

from . import calibre
from .config import ensure_runtime_dirs, load_config, project_path
from .converter import choose_target_format, conversion_warnings, produce_output
from .enrichment import EnrichmentService
from .metadata import MetadataManager
from .models import (
    BookPlan,
    BookSpan,
    CorruptFileError,
    DetectionResult,
    EbookSplitterError,
    SourceDocument,
    UnsupportedFormatError,
)
from .report import write_reports
from .tasks import create_task_dir, init_task_dirs, load_manifest, new_manifest, save_manifest
from .utils import (
    atomic_write_bytes,
    image_extension,
    now_iso,
    sanitize_filename,
    sha256_bytes,
    sha256_file,
    shingles,
    unique_path,
)
from .validator import ValidationService

ReviewCallback = Callable[[SourceDocument, DetectionResult], Optional[List[Dict[str, Any]]]]


class Pipeline:
    def __init__(
        self,
        cfg: Optional[Dict[str, Any]] = None,
        *,
        review_callback: Optional[ReviewCallback] = None,
        ai_provider: Any = None,
        enricher: Optional[EnrichmentService] = None,
        echo: Optional[Callable[[str], None]] = None,
    ):
        self.cfg = cfg or load_config()
        self.dirs = ensure_runtime_dirs(self.cfg)
        self.review_callback = review_callback
        self.ai_provider = ai_provider
        self.enricher = enricher or EnrichmentService(self.cfg)
        self.echo = echo
        self.log_path: Optional[Path] = None
        self.engine = EpubEngine(self.cfg)

    # ------------------------------------------------------------------ #
    # logging
    # ------------------------------------------------------------------ #
    def _log(self, message: str) -> None:
        line = f"[{now_iso()}] {message}\n"
        if self.log_path:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.log_path, "a", encoding="utf-8") as fh:
                    fh.write(line)
            except OSError:
                pass
        if self.echo:
            self.echo(message)

    # ------------------------------------------------------------------ #
    # analyze (read-only)
    # ------------------------------------------------------------------ #
    def analyze_file(self, input_path: Path, *, use_ai: Optional[bool] = None) -> Dict[str, Any]:
        path = Path(input_path)
        fmt = detect_input_format(path)
        if not is_supported(path):
            raise UnsupportedFormatError(
                f"不支持的输入格式：.{fmt or '(无扩展名)'}。支持：epub, azw3, mobi, azw, pdf, docx, html, txt"
            )
        if not path.is_file():
            raise CorruptFileError(f"输入文件不存在：{path}")
        if path.stat().st_size == 0:
            raise CorruptFileError("输入文件为空（0 字节）。")
        tmp_root = self.dirs["cache"] / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="analyze_", dir=str(tmp_root)))
        self.log_path = self.dirs["logs"] / "analyze.log"
        source: Optional[SourceDocument] = None
        try:
            norm = normalize_source(path, tmp / "normalize", self.cfg, log_path=self.log_path)
            source = self.engine.load(
                norm.working_epub, origin_path=path, input_format=fmt, limitations=norm.limitations,
                normalization=norm.normalization,
            )
            det = BookDetector(self.cfg).detect(source.units, source.toc)
            if use_ai is not False and (use_ai is True or self.cfg.get("ai", {}).get("enabled", False)):
                det = review_boundaries_with_ai(source, det, self.cfg, provider=self.ai_provider)
            try:
                default_target, target_notes = choose_target_format(fmt, None, self.cfg)
            except EbookSplitterError:
                default_target, target_notes = "", []
            proposed = len(det.spans) if det.spans else 0
            if det.mode == "single" and not det.requires_review:
                estimated = 1
            elif det.mode == "multi" and not det.requires_review:
                estimated = len(det.spans)
            else:
                estimated = None
            result = {
                "source_file": str(path),
                "source_format": fmt,
                "source_size": path.stat().st_size,
                "source_sha256": sha256_file(path),
                "default_output_format": default_target,
                "target_notes": target_notes,
                "normalization": norm.normalization,
                "limitations": norm.limitations,
                "unit_count": len(source.units),
                "toc_entries": len(source.toc),
                "total_words": source.total_words(),
                "global_metadata": source.metadata.to_dict(),
                "detection": det.to_dict(),
                "mode": det.mode,
                "confidence": round(det.confidence, 4),
                "requires_review": det.requires_review,
                "estimated_book_count": estimated,
                "proposed_book_count": proposed,
                "auto_split": bool(estimated is not None and not det.requires_review),
                "units": [
                    {
                        "index": u.index,
                        "title": u.title,
                        "word_count": u.word_count,
                        "headings": [h.get("text", "") for h in u.headings[:5]],
                        "toc_labels": u.toc_labels[:5],
                        "has_images": bool(u.image_refs),
                    }
                    for u in source.units
                ],
            }
            return result
        finally:
            if source is not None:
                self.engine.close(source)
            shutil.rmtree(tmp, ignore_errors=True)

    # ------------------------------------------------------------------ #
    # process one source into one task
    # ------------------------------------------------------------------ #
    def process_source(
        self,
        input_path: Path,
        *,
        requested_format: Optional[str] = None,
        review_callback: Optional[ReviewCallback] = None,
        resume_task_dir: Optional[Path] = None,
        existing_manifest: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        path = Path(input_path).resolve()
        if not path.is_file():
            raise CorruptFileError(f"输入文件不存在：{path}")
        if path.stat().st_size == 0:
            raise CorruptFileError("输入文件为空（0 字节）。")
        fmt = detect_input_format(path)
        if not is_supported(path):
            raise UnsupportedFormatError(f"不支持的输入格式：.{fmt or '(无扩展名)'}")
        source_hash = sha256_file(path)
        cb = review_callback or self.review_callback

        # Keep the staging dir path until the end so work_files metadata is accurate.
        task_dir: Optional[Path] = None
        dirs: Dict[str, Path]
        # Resume or new task -------------------------------------------------
        if existing_manifest is not None and resume_task_dir is not None:
            task_dir = Path(resume_task_dir).resolve()
            manifest = existing_manifest
            saved_hash = manifest.get("source", {}).get("sha256")
            if saved_hash and saved_hash != source_hash:
                raise CorruptFileError("源文件内容已变化（SHA-256 不一致），拒绝在旧任务上恢复。请新建拆分任务。")
            task_id = manifest.get("task_id") or task_dir.name
            opts = manifest.get("options", {})
            requested_format = opts.get("requested_format")
            target = opts.get("target_format", "")
            if not target:
                target, _ = choose_target_format(fmt, requested_format, self.cfg)
            deliver_root = Path(manifest.get("deliverables_dir") or self.dirs["output"])
            if not manifest.get("deliverables_dir") and (task_dir / "books").is_dir():
                deliver_root = task_dir / "books"
            dirs = init_task_dirs(task_dir, deliver_root)
            manifest["deliverables_dir"] = str(deliver_root)
            manifest["work_dir"] = str(task_dir)
            self.log_path = self.dirs["logs"] / f"{task_id}.log"
            self._log(f"恢复任务 {task_id}：{path.name}")
        else:
            # Validate target before creating an empty task directory
            target, target_notes = choose_target_format(fmt, requested_format, self.cfg)
            task_dir, task_id = create_task_dir(self.dirs["output"])
            dirs = init_task_dirs(task_dir, self.dirs["output"])
            manifest = new_manifest(task_id, path, fmt, source_hash)
            manifest["deliverables_dir"] = str(dirs["books"])
            manifest["work_dir"] = str(task_dir)
            manifest["options"] = {
                "requested_format": requested_format,
                "target_format": target,
                "target_notes": target_notes,
                "online_lookup": bool(self.cfg.get("metadata", {}).get("online_lookup", False)),
                "ai_enabled": bool(self.cfg.get("ai", {}).get("enabled", False)),
                "ai_provider": self.cfg.get("ai", {}).get("provider", "none"),
                "project_version": self.cfg.get("project", {}).get("version", "0.2.0"),
            }
            self.log_path = self.dirs["logs"] / f"{task_id}.log"
            self._log(f"创建任务 {task_id}：{path}")
            save_manifest(task_dir, manifest)

        manifest["status"] = "running"
        manifest["error"] = ""
        save_manifest(task_dir, manifest)

        source: Optional[SourceDocument] = None
        work_keep = bool(self.cfg.get("processing", {}).get("keep_staging", False))
        try:
            # 1) Normalize and load -----------------------------------------
            self._log(f"[{task_id}] 归一化输入（{fmt}）…")
            norm = normalize_source(path, dirs["work"] / "normalize", self.cfg, log_path=self.log_path)
            source = self.engine.load(
                norm.working_epub, origin_path=path, input_format=fmt, limitations=norm.limitations,
                normalization=norm.normalization,
            )
            manifest["normalization"] = {
                "method": norm.normalization,
                "working_epub": str(norm.working_epub),
                "hijacked_units": source.hijacked_units,
            }
            manifest["limitations"] = list(norm.limitations)
            manifest.setdefault("warnings", []).extend(w for w in norm.warnings if w not in manifest.get("warnings", []))
            manifest["source_summary"] = {
                "unit_count": len(source.units),
                "toc_entries": len(source.toc),
                "total_words": source.total_words(),
                "hijacked_units": source.hijacked_units,
                "global_metadata": source.metadata.to_dict(),
            }
            self._log(f"[{task_id}] 载入 {len(source.units)} 个内容单元，共约 {source.total_words()} 词。")

            # 2) Plan: reuse saved plan or detect (+ AI + review) ------------
            saved_plan = manifest.get("plan") if existing_manifest is not None else None
            if saved_plan and saved_plan.get("spans"):
                det = DetectionResult(
                    mode=saved_plan.get("mode", "multi"),
                    confidence=float(saved_plan.get("confidence", 1.0)),
                    requires_review=False,
                    reasons=[f"恢复已确认的处理方案（来源：{saved_plan.get('source', 'saved')}）。"],
                    spans=[BookSpan(**s) for s in saved_plan["spans"]],
                    preamble_units=saved_plan.get("preamble_units", []),
                )
                self._log(f"[{task_id}] 复用已保存的拆分方案：{len(det.spans)} 本。")
            else:
                det = BookDetector(self.cfg).detect(source.units, source.toc)
                if self.cfg.get("ai", {}).get("enabled", False) or self.ai_provider is not None:
                    det = review_boundaries_with_ai(source, det, self.cfg, provider=self.ai_provider)
                    for w in det.warnings:
                        if w not in manifest.setdefault("warnings", []):
                            manifest["warnings"].append(w)
                self._log(
                    f"[{task_id}] 识别结果：mode={det.mode} confidence={det.confidence:.2f} "
                    f"requires_review={det.requires_review} 候选 {len(det.candidates)} 个。"
                )
                manifest["analysis"] = det.to_dict()
                manifest["review"] = {"required": det.requires_review, "completed": False, "boundaries": None}
                save_manifest(task_dir, manifest)

                if det.requires_review or det.mode == "uncertain" or not det.spans:
                    boundaries: Optional[List[Dict[str, Any]]] = None
                    if cb is not None:
                        boundaries = cb(source, det)
                    if not boundaries:
                        manifest["status"] = "needs_review"
                        manifest["items"] = []
                        manifest["plan"] = None
                        save_manifest(task_dir, manifest)
                        report = write_reports(task_dir, manifest, self.dirs["reports"])
                        manifest["report"] = {"json_path": report.get("json_path"), "md_path": report.get("md_path")}
                        save_manifest(task_dir, manifest)
                        self._log(f"[{task_id}] 边界不确定，已暂停并请求人工确认（未擅自拆分）。")
                        return manifest
                    try:
                        det = apply_manual_review(det, source.units, boundaries, self.cfg)
                    except ValueError as exc:
                        manifest["status"] = "failed"
                        manifest["error"] = f"人工确认的边界无效：{exc}"
                        manifest["plan"] = None
                        manifest["items"] = []
                        save_manifest(task_dir, manifest)
                        report = write_reports(task_dir, manifest, self.dirs["reports"])
                        manifest["report"] = {"json_path": report.get("json_path"), "md_path": report.get("md_path")}
                        save_manifest(task_dir, manifest)
                        self._log(f"[{task_id}] 人工边界无效：{exc}")
                        return manifest
                    manifest["analysis"] = det.to_dict()
                    manifest["review"] = {"required": True, "completed": True, "boundaries": boundaries}
                    self._log(f"[{task_id}] 已采用人工确认的 {len(det.spans)} 个边界。")
                else:
                    manifest["review"] = {"required": False, "completed": False, "boundaries": None}

                plan_source = "manual" if manifest["review"].get("completed") else ("ai_cross_checked" if det.ai_used else "auto")
                manifest["plan"] = {
                    "spans": [s.to_dict() for s in det.spans],
                    "mode": det.mode,
                    "confidence": det.confidence,
                    "source": plan_source,
                    "preamble_units": det.preamble_units,
                }
                manifest["analysis"] = det.to_dict()
                save_manifest(task_dir, manifest)

            spans = [BookSpan(**s) for s in manifest["plan"]["spans"]]
            book_count = len(spans)
            if book_count == 0:
                raise EbookSplitterError("拆分方案中没有任何书籍。")

            # 3) Prepare plans, reusing intact checkpoints on resume ---------
            saved_items = {int(i["index"]): BookPlan.from_dict(i) for i in manifest.get("items", []) if "index" in i}
            plans: List[BookPlan] = []
            reused: Dict[int, bool] = {}
            used_cover_hashes: set = set()
            for idx, sp in enumerate(spans):
                prev = saved_items.get(idx)
                if prev and prev.span.start_unit == sp.start_unit and prev.span.end_unit == sp.end_unit:
                    out_file = dirs["books"] / prev.output_filename if prev.output_filename else None
                    if (
                        prev.status in ("done", "warning") and out_file and out_file.is_file()
                        and prev.output_hash and sha256_file(out_file) == prev.output_hash
                        and prev.output_format == target
                    ):
                        plans.append(prev)
                        reused[idx] = True
                        cpath = prev.metadata.cover_bytes_path
                        if cpath and Path(cpath).is_file():
                            used_cover_hashes.add(sha256_file(Path(cpath)))
                        continue
                plans.append(BookPlan(index=idx, span=sp))
                reused[idx] = False

            mm = MetadataManager(self.cfg, enricher=self.enricher)
            n_digits = 2 if book_count < 100 else len(str(book_count))
            for plan in plans:
                if reused[plan.index]:
                    continue
                meta, cover_bytes, cover_status, warnings = mm.build(
                    source, plan.span, plan.index, book_count, used_cover_hashes=used_cover_hashes
                )
                # PDF reflow and other normalised formats carry collection-level metadata
                # that must not leak into individual books except language (handled in mm).
                plan.metadata = meta
                plan.cover_bytes = cover_bytes
                plan.cover_ext = meta.cover_ext or (image_extension(cover_bytes, "jpg") if cover_bytes else "jpg")
                plan.warnings.extend(warnings)
                author_token = sanitize_filename(meta.authors[0] if meta.authors else "未知作者", 30, "未知作者")
                title_token = sanitize_filename(meta.title or "Untitled", 60, "Untitled")
                plan.slug = f"{plan.index + 1:0{n_digits}d}_{title_token}_{author_token}"
                plan.output_format = target

            for w in _plan_level_warnings(plans, source, target):
                if w not in manifest["warnings"]:
                    manifest["warnings"].append(w)

            # 4) Seen records for duplicate checks (reused books contribute expected text)
            seen_records: List[Dict[str, Any]] = []
            for plan in plans:
                if reused.get(plan.index):
                    t = source.span_text(plan.span.start_unit, plan.span.end_unit)
                    seen_records.append({
                        "index": plan.index, "title": plan.metadata.title,
                        "shingles": shingles(t, int(self.cfg["validation"].get("shingle_size", 8)), int(self.cfg["validation"].get("shingle_step", 4))),
                        "image_signature": ((plan.validation.stats or {}).get("image_signature", "") if plan.validation else ""),
                    })
            other_texts = [(p.index, source.span_text(p.span.start_unit, p.span.end_unit)) for p in plans]

            validator = ValidationService(self.cfg, work_dir=dirs["work"] / "validate", log_path=self.log_path)
            items_by_index: Dict[int, BookPlan] = {p.index: p for p in plans if reused.get(p.index)}

            # 5) Process each not-yet-done book -----------------------------
            for plan in plans:
                if reused.get(plan.index):
                    self._log(f"[{task_id}] 第 {plan.index + 1} 本已完成且校验哈希一致，跳过重复处理：{plan.output_filename}")
                    items_by_index[plan.index] = plan
                    continue
                self._log(f"[{task_id}] 处理第 {plan.index + 1}/{book_count} 本：《{plan.metadata.title}》…")
                prev = saved_items.get(plan.index)
                if prev and prev.output_filename:
                    old = (task_dir / prev.output_filename) if ("/" in prev.output_filename or "\\" in prev.output_filename) else (dirs["books"] / prev.output_filename)
                    try:
                        if old.exists():
                            old.unlink()
                    except OSError:
                        pass
                self._process_one(
                    task_dir=task_dir, dirs=dirs, source=source, plan=plan, target=target,
                    validator=validator, seen_records=seen_records, other_texts=other_texts,
                    book_count=book_count,
                )
                items_by_index[plan.index] = plan
                manifest["items"] = [items_by_index[k].to_dict() for k in sorted(items_by_index)]
                manifest["items"] = sorted(manifest["items"], key=lambda d: d["index"])
                save_manifest(task_dir, manifest)
                self._log(
                    f"[{task_id}] 第 {plan.index + 1} 本完成：状态 {plan.status}"
                    + (f"，验证 {plan.validation.overall}" if plan.validation else "")
                    + (f"，错误：{plan.error}" if plan.error else "")
                )

            manifest["items"] = [items_by_index[k].to_dict() for k in sorted(items_by_index)]

            # 6) Final status, report --------------------------------------
            deliver = [p for p in plans if p.status in ("done", "warning") and p.output_filename]
            failed = [p for p in plans if p.status == "failed"]
            if deliver and not failed:
                manifest["status"] = "completed" if all(p.status == "done" for p in deliver) else "completed_with_warnings"
            elif deliver and failed:
                manifest["status"] = "partial"
            elif failed:
                manifest["status"] = "failed"
                manifest["error"] = "所有书籍均未通过处理或验证。"
            else:
                manifest["status"] = "needs_review"

            save_manifest(task_dir, manifest)
            report = write_reports(task_dir, manifest, self.dirs["reports"])
            manifest["report"] = {"json_path": report.get("json_path"), "md_path": report.get("md_path")}
            manifest["work_files"] = [str(p) for p in (
                task_dir,
                self.dirs["reports"] / f"{task_id}.json",
                self.dirs["reports"] / f"{task_id}.md",
                self.log_path,
            ) if p is not None]
            save_manifest(task_dir, manifest)
            self._log(f"[{task_id}] 任务结束：{manifest['status']}；报告：{report.get('md_path')}")
            return manifest
        except (EbookSplitterError, ValueError) as exc:
            detail = getattr(exc, "detail", "")
            manifest["status"] = "failed"
            manifest["error"] = f"[{getattr(exc, 'code', 'ERROR')}] {getattr(exc, 'message', str(exc))}" + (f"\n{detail[-1000:]}" if detail else "")
            if not manifest.get("items"):
                manifest["items"] = []
            save_manifest(task_dir, manifest)
            try:
                report = write_reports(task_dir, manifest, self.dirs["reports"])
                manifest["report"] = {"json_path": report.get("json_path"), "md_path": report.get("md_path")}
                save_manifest(task_dir, manifest)
            except Exception:
                pass
            self._log(f"[{task_id}] 失败：{manifest['error'].splitlines()[0]}")
            return manifest
        except Exception as exc:  # unexpected: keep diagnostics, never crash silently
            manifest["status"] = "failed"
            manifest["error"] = f"[UNEXPECTED] {type(exc).__name__}: {exc}"
            save_manifest(task_dir, manifest)
            try:
                report = write_reports(task_dir, manifest, self.dirs["reports"])
                manifest["report"] = {"json_path": report.get("json_path"), "md_path": report.get("md_path")}
                save_manifest(task_dir, manifest)
            except Exception:
                pass
            self._log(f"[{task_id}] 意外失败：{type(exc).__name__}: {exc}")
            return manifest
        finally:
            if source is not None:
                self.engine.close(source)
            if not work_keep:
                shutil.rmtree(dirs["work"], ignore_errors=True)

    # ------------------------------------------------------------------ #
    def _process_one(
        self,
        *,
        task_dir: Path,
        dirs: Dict[str, Path],
        source: SourceDocument,
        plan: BookPlan,
        target: str,
        validator: ValidationService,
        seen_records: List[Dict[str, Any]],
        other_texts: List[Tuple[int, str]],
        book_count: int = 1,
    ) -> None:
        meta = plan.metadata
        cover_bytes = plan.cover_bytes
        strip_collection_cover = book_count > 1
        try:
            # cover file
            if cover_bytes:
                ext = plan.cover_ext or image_extension(cover_bytes, "jpg")
                cover_path = dirs["covers"] / f"{plan.slug}.{ext}"
                atomic_write_bytes(cover_path, cover_bytes)
                meta.cover_bytes_path = str(cover_path)
                meta.cover_ext = ext
            raw_path = dirs["work"] / "split" / f"{plan.slug}_raw.epub"
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            if raw_path.exists():
                raw_path.unlink()
            info = self.engine.materialize_book(
                source, plan.span.start_unit, plan.span.end_unit, meta, cover_bytes, raw_path,
                strip_collection_cover=strip_collection_cover,
            )
            plan.raw_epub = str(raw_path)
            meta.cover = info.get("cover_path") if info.get("cover_path") else None
            if cover_bytes and meta.cover_status in ("", "missing"):
                meta.cover_status = "embedded"
            meta.refresh_missing()
            if info.get("missing_resources"):
                msg = "以下被引用资源在源文件中不存在，无法保留：" + "、".join(info["missing_resources"][:5])
                if msg not in plan.warnings:
                    plan.warnings.append(msg)
            for cw in conversion_warnings(target):
                if cw not in plan.warnings:
                    plan.warnings.append(cw)

            final_name = f"{plan.slug}.{target}"
            final_path = dirs["books"] / final_name
            if final_path.exists():
                final_path = unique_path(dirs["books"], Path(final_name).stem, final_path.suffix)
            try:
                produce_output(raw_path, final_path, target, self.cfg, log_path=self.log_path)
            except Exception as exc:  # conversion failure is per-book, keep other books
                plan.status = "failed"
                plan.error = f"格式转换失败：{getattr(exc, 'message', str(exc))}"
                plan.output_filename = ""
                if getattr(exc, "detail", ""):
                    plan.warnings.append("转换器诊断：" + exc.detail[-500:].replace("\n", " "))
                self._write_metadata_json(dirs, plan)
                return

            plan.output_filename = final_path.name
            plan.output_format = target
            plan.output_hash = sha256_file(final_path)

            expected = {
                "metadata": meta,
                "text": source.span_text(plan.span.start_unit, plan.span.end_unit),
                "headings": [
                    h["text"] for u in source.units[plan.span.start_unit:plan.span.end_unit]
                    for h in u.headings if h.get("tag") in ("h1", "h2", "h3")
                ],
                "images": self._expected_images(
                    source, plan.span.start_unit, plan.span.end_unit, strip_collection_cover
                ),
                "cover_bytes": cover_bytes,
                "index": plan.index,
            }
            rep = validator.validate_book(
                final_path, target, expected, seen_records=seen_records, all_other_texts=other_texts,
                tag=f"item{plan.index + 1}",
            )
            plan.validation = rep
            if rep.overall == "FAIL":
                plan.status = "failed"
                fails = [f"{c.name}：{c.detail}" for c in rep.checks if c.status == "FAIL"]
                plan.error = "验证未通过：" + "；".join(fails[:3])
                # Never leave an unverified file among deliverable books.
                rejected_dir = task_dir / "rejected"
                rejected_dir.mkdir(parents=True, exist_ok=True)
                target_rej = rejected_dir / final_path.name
                try:
                    if target_rej.exists():
                        target_rej = unique_path(rejected_dir, final_path.stem, final_path.suffix)
                    final_path.replace(target_rej)
                    plan.output_filename = f"rejected/{target_rej.name}"
                except OSError:
                    pass
            elif rep.overall == "WARNING":
                plan.status = "warning"
            else:
                plan.status = "done"
            self._write_metadata_json(dirs, plan)
        except Exception as exc:  # noqa: BLE001
            plan.status = "failed"
            plan.error = f"处理异常：{getattr(exc, 'message', str(exc))}"
            try:
                self._write_metadata_json(dirs, plan)
            except Exception:
                pass

    def _expected_images(self, source: SourceDocument, start: int, end: int, strip_collection_cover: bool) -> List[str]:
        cover_refs = self.engine.collection_cover_refs(source) if strip_collection_cover else set()
        refs: List[str] = []
        for u in source.units[start:end]:
            if strip_collection_cover and self.engine.is_collection_cover_unit(source, u):
                continue
            for r in u.image_refs:
                if r in cover_refs:
                    continue
                refs.append(r)
        return refs

    def _write_metadata_json(self, dirs: Dict[str, Path], plan: BookPlan) -> None:
        payload = plan.to_dict()
        payload["cover_file"] = plan.metadata.cover_bytes_path or ""
        if plan.output_filename:
            if "/" in plan.output_filename or "\\" in plan.output_filename:
                out_path = dirs["root"] / plan.output_filename
            else:
                out_path = dirs["books"] / plan.output_filename
            payload["output_path"] = str(out_path)
        else:
            payload["output_path"] = ""
        payload["metadata_export"] = {
            "title": plan.metadata.title,
            "authors": plan.metadata.authors,
            "author_sort": plan.metadata.author_sort,
            "publisher": plan.metadata.publisher,
            "published_date": plan.metadata.published_date,
            "isbn": plan.metadata.isbn,
            "language": plan.metadata.language,
            "tags": plan.metadata.tags,
            "series": plan.metadata.series,
            "series_index": plan.metadata.series_index,
            "comments": plan.metadata.comments,
            "rights": plan.metadata.rights,
            "identifiers": plan.metadata.identifiers,
            "source": plan.metadata.source,
            "field_sources": plan.metadata.field_sources,
            "missing_fields": plan.metadata.missing_fields,
            "pending_confirmation": plan.metadata.pending_confirmation,
            "cover_status": plan.metadata.cover_status,
            "cover_source": plan.metadata.cover_source,
        }
        from .utils import write_json

        write_json(dirs["metadata"] / f"{plan.slug}.json", payload)

    # ------------------------------------------------------------------ #


def _plan_level_warnings(plans: List[BookPlan], source: SourceDocument, target: str) -> List[str]:
    warns: List[str] = []
    if source.hijacked_units:
        warns.append("部分内容文档在同一 XHTML 内被按标题边界拆分为虚拟单元后重组，已尽量保留原始包裹标签与资源引用。")
    if target == "azw3" and source.input_format == "azw":
        warns.append("源格式 AZW 不支持直接输出，已按 AZW3 输出。")
    if any(p.metadata.pending_confirmation for p in plans):
        warns.append("部分元数据字段无法确认，已留空或标注为待确认，未编造信息。")
    return warns
