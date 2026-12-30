"""Post-split quality validation: structural, content coverage, order, covers, metadata."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import calibre
from .config import load_config
from .epub_package import EpubPackage, normalize_isbn
from .models import (
    BookMetadata,
    BookPlan,
    EbookSplitterError,
    SourceDocument,
    ValidationReport,
)
from .utils import compact_text, count_words, coverage, jaccard, normalize_ws, shingles
from engines.epub import read_epub_content

SINGLE_META_STRICT = {"epub", "azw3", "mobi"}
TOC_STRICT = {"epub", "azw3", "mobi"}


def _ext(path: Path) -> str:
    return path.suffix.lower().lstrip(".")


class ValidationService:
    def __init__(self, cfg: Optional[Dict[str, Any]] = None, work_dir: Optional[Path] = None,
                 log_path: Optional[Path] = None):
        self.cfg = cfg or load_config()
        v = self.cfg.get("validation", {})
        self.cov_pass = float(v.get("coverage_pass", 0.97))
        self.cov_warn = float(v.get("coverage_warn", 0.90))
        self.dup_threshold = float(v.get("duplicate_jaccard", 0.85))
        self.min_body_words = int(v.get("min_body_words", 20))
        self.shingle_size = int(v.get("shingle_size", 8))
        self.shingle_step = int(v.get("shingle_step", 4))
        self.timeout = int(self.cfg.get("formats", {}).get("calibre_timeout_seconds", 300))
        self.work_dir = Path(work_dir) if work_dir else None
        self.log_path = log_path

    # ------------------------------------------------------------------ #
    def _load_any(self, path: Path, target: str, tag: str) -> Tuple[Optional[Dict[str, Any]], Optional[str], List[str]]:
        """Open `path` natively if EPUB, otherwise verify and convert back via Calibre.

        Returns (content, error, notes).  `content` is read_epub_content() output.
        """
        notes: List[str] = []
        if target == "epub":
            try:
                return read_epub_content(path), None, notes
            except Exception as exc:  # noqa: BLE001
                return None, f"EPUB 解析失败：{exc}", notes
        # 1) Calibre metadata read proves the file is recognisable
        try:
            calibre.read_metadata(path, timeout=90, log_path=self.log_path)
        except EbookSplitterError as exc:
            return None, f"Calibre 无法读取该文件：{exc.message}", notes
        # 2) Convert back to EPUB in a temporary validation directory and inspect
        if self.work_dir is None:
            return None, "内部错误：验证非 EPUB 文件需要 work_dir", notes
        self.work_dir.mkdir(parents=True, exist_ok=True)
        verify = self.work_dir / f"verify_{tag}.epub"
        try:
            if verify.exists():
                verify.unlink()
            calibre.convert_ebook(path, verify, "epub", timeout=self.timeout, log_path=self.log_path)
        except EbookSplitterError as exc:
            return None, f"Calibre 无法将成品回读为 EPUB：{exc.message}", notes
        try:
            content = read_epub_content(verify)
            content["validated_epub"] = str(verify)
            return content, None, notes
        except Exception as exc:  # noqa: BLE001
            return None, f"回读 EPUB 解析失败：{exc}", notes

    # ------------------------------------------------------------------ #
    def validate_book(
        self,
        path: Path,
        target_format: str,
        expected: Dict[str, Any],
        seen_records: Optional[List[Dict[str, Any]]] = None,
        all_other_texts: Optional[List[Tuple[int, str]]] = None,
        tag: str = "book",
    ) -> ValidationReport:
        """Validate an output book.

        expected keys: metadata (BookMetadata), text (str), headings (List[str]),
        images (List[str] unique source refs), cover_bytes (bytes|None), index (int)
        """
        path = Path(path)
        target_format = (target_format or _ext(path)).lower().lstrip(".")
        rep = ValidationReport()
        exp_meta: BookMetadata = expected.get("metadata") or BookMetadata()
        exp_text: str = expected.get("text") or ""
        exp_headings: List[str] = expected.get("headings") or []
        exp_images: List[str] = expected.get("images") or []
        exp_cover: Optional[bytes] = expected.get("cover_bytes")
        exp_index = int(expected.get("index", 0))

        # 1-3: file exists / open / format
        if not path.is_file():
            rep.add("文件存在", "FAIL", f"输出文件不存在：{path}")
            return rep.finalize()
        size = path.stat().st_size
        if size == 0:
            rep.add("文件存在", "FAIL", "输出文件为 0 字节。")
            return rep.finalize()
        rep.add("文件存在", "PASS", f"{path.name}（{size} 字节）")
        if _ext(path) != target_format:
            rep.add("格式正确", "FAIL", f"扩展名 .{_ext(path)} 与目标格式 {target_format} 不一致。")
            return rep.finalize()

        content, err, _ = self._load_any(path, target_format, tag)
        if err or content is None:
            rep.add("可正常打开", "FAIL", err or "无法打开")
            rep.add("格式正确", "FAIL", "文件无法被对应格式解析器打开。")
            return rep.finalize()
        rep.add("可正常打开", "PASS",
                 "EPUB 直接解析成功" if target_format == "epub" else f"Calibre 可读取并成功回读为 EPUB 进行验证")
        rep.add("格式正确", "PASS", f"文件为有效的 {target_format.upper()} 内容（EPUB 容器结构完整）" if target_format == "epub"
                else f"文件被 Calibre 识别为有效的 {target_format.upper()}，回读成功")

        actual_text = content.get("text", "")
        actual_meta: BookMetadata = content.get("metadata") or BookMetadata()
        actual_compact = compact_text(actual_text)
        exp_compact = compact_text(exp_text)
        rep.stats["validated_via_epub"] = content.get("validated_epub", str(path))

        # 4: body present.  Image-only books (manga/comics) legitimately have
        # almost no extractable text, so accept them when their image pages
        # are present instead of rejecting them as empty.
        words = count_words(actual_text)
        expected_image_count = len(set(exp_images))
        present_image_count = len(set(content.get("image_refs_present") or []))
        image_book_ok = (
            expected_image_count >= 3
            and present_image_count >= max(1, int(expected_image_count * 0.8))
        )
        if words >= self.min_body_words and len(actual_compact) >= 20:
            rep.add("正文存在", "PASS", f"回读正文约 {words} 词 / {len(actual_compact)} 个有效字符")
        elif image_book_ok:
            rep.stats["image_only_book"] = True
            rep.add("正文存在", "PASS",
                    f"图片页为主的书籍：回读文字约 {words} 词，正文图片 {present_image_count} 个（期望 {expected_image_count} 个）")
        else:
            rep.add("正文存在", "FAIL", f"回读正文过短（{words} 词），疑似空书或解析失败")
            return rep.finalize()

        # 5-6: chapters presence / order
        head_total, head_matched, head_order_bad, head_missing = self._check_headings(exp_headings, actual_compact)
        if head_total == 0:
            rep.add("章节完整", "PASS", "无可比较的章节标题（按单文档处理）")
            rep.add("章节顺序", "PASS", "无可比较的章节标题")
        else:
            ratio = head_matched / head_total
            detail = f"有序命中 {head_matched}/{head_total} 个章节标题"
            if head_missing:
                detail += "；缺失示例：" + "、".join(head_missing[:3])
            if head_order_bad:
                rep.add("章节顺序", "FAIL", f"{head_order_bad} 个章节标题在正文中顺序异常：{'、'.join(head_missing[:3])}")
            else:
                rep.add("章节顺序", "PASS" if ratio >= 0.9 else ("WARNING" if ratio >= 0.7 else "FAIL"),
                        detail + ("；部分标题未按顺序找到" if ratio < 0.9 else ""))
            if ratio >= 0.9:
                rep.add("章节完整", "PASS", detail)
            elif ratio >= 0.7:
                rep.add("章节完整", "WARNING", detail)
            else:
                rep.add("章节完整", "FAIL", detail)
        rep.stats["chapter_expected"] = head_total
        rep.stats["chapter_matched"] = head_matched

        # 7: content coverage
        cov = coverage(exp_text, actual_text, self.shingle_size, self.shingle_step) if exp_compact else 1.0
        length_ratio = (len(actual_compact) / len(exp_compact)) if exp_compact else 1.0
        detail = (
            f"内容覆盖率 {cov * 100:.2f}%（期望有效字符 {len(exp_compact)}，实际 {len(actual_compact)}，长度比 {length_ratio * 100:.1f}%）"
        )
        if cov >= self.cov_pass:
            rep.add("内容完整性", "PASS", detail)
        elif cov >= self.cov_warn:
            rep.add("内容完整性", "WARNING", detail)
        else:
            rep.add("内容完整性", "FAIL", detail)
        if cov < self.cov_warn or length_ratio < 0.85:
            rep.add("无明显截断", "FAIL", f"正文可能被截断：覆盖率 {cov * 100:.1f}%，长度比 {length_ratio * 100:.1f}%")
        else:
            rep.add("无明显截断", "PASS", f"覆盖率 {cov * 100:.1f}%，长度比 {length_ratio * 100:.1f}%")
        rep.stats["coverage"] = round(cov, 4)
        rep.stats["length_ratio"] = round(length_ratio, 4)
        rep.stats["expected_chars"] = len(exp_compact)
        rep.stats["actual_chars"] = len(actual_compact)

        # 8: images
        expected_unique = len(set(exp_images))
        present_refs = content.get("image_refs_present", [])
        missing_refs = content.get("image_refs_missing", [])
        manifest_imgs = content.get("image_manifest", [])
        if missing_refs:
            rep.add("图片资源", "FAIL", f"{len(missing_refs)} 个图片引用缺失：" + "、".join(missing_refs[:3]))
        elif expected_unique == 0:
            if manifest_imgs:
                rep.add("图片资源", "PASS", f"无正文图片期望；成品含 {len(manifest_imgs)} 个图片（如封面）")
            else:
                rep.add("图片资源", "PASS", "正文无图片资源")
        elif target_format == "txt":
            rep.add("图片资源", "WARNING", f"TXT 目标格式不保留图片（期望 {expected_unique} 个）")
        elif len(set(present_refs)) < expected_unique:
            sev = "FAIL" if not present_refs else "WARNING"
            rep.add("图片资源", sev, f"正文引用图片 {len(set(present_refs))} 个，少于期望的 {expected_unique} 个")
        else:
            rep.add("图片资源", "PASS", f"正文图片引用完整（{len(set(present_refs))} 个，期望 {expected_unique} 个）")
        rep.stats["images_expected"] = expected_unique
        rep.stats["images_present"] = len(set(present_refs))

        # 9: TOC
        toc_flat = content.get("toc_flat", [])
        toc_ok = content.get("toc_links_ok", True)
        if not toc_flat:
            sev = "FAIL" if target_format in TOC_STRICT else "WARNING"
            rep.add("目录导航", sev, "成品中未检出目录（nav/NCX）" + ("；该格式通常不保留导航目录" if target_format not in TOC_STRICT else ""))
        elif not toc_ok:
            rep.add("目录导航", "FAIL", "目录中存在指向不存在文件的目标")
        else:
            rep.add("目录导航", "PASS", f"目录可解析，共 {len(toc_flat)} 个条目，文件目标均存在")

        # 10: cover
        self._check_cover(rep, target_format, exp_cover, content, path)

        # 11: metadata write/read-back
        self._check_metadata(rep, target_format, exp_meta, actual_meta)

        # 12: duplicate books against previously validated outputs.
        # Image-only books have no text shingles, so fall back to a signature
        # of their actual image bytes to tell identical volumes from distinct ones.
        my_shingles = shingles(actual_text, self.shingle_size, self.shingle_step)
        my_image_sig = self._image_signature(content, present_refs) if not my_shingles else ""
        rep.stats["image_signature"] = my_image_sig
        if seen_records is not None:
            dup_found = False
            for rec in seen_records:
                if rec.get("index") == exp_index:
                    continue
                j = jaccard(my_shingles, rec.get("shingles", set())) if my_shingles and rec.get("shingles") else 0.0
                image_dup = bool(my_image_sig and rec.get("image_signature") and my_image_sig == rec["image_signature"])
                if image_dup:
                    j = 1.0
                if j >= self.dup_threshold:
                    dup_found = True
                    label = "图片内容重复度" if image_dup else "内容重复度"
                    rep.add("重复书籍", "FAIL",
                            f"与第 {int(rec.get('index', 0)) + 1} 本《{rec.get('title', '')}》{label} {j * 100:.1f}%")
                    break
            if not dup_found:
                rep.add("重复书籍", "PASS", "未发现与其他成品的重复内容")
            seen_records.append({
                "index": exp_index, "title": exp_meta.title,
                "shingles": my_shingles, "image_signature": my_image_sig,
            })
        else:
            rep.add("重复书籍", "PASS", "未提供批量记录，仅检查单本")

        # 13: cross-book contamination (longer shingles resist shared boilerplate)
        if all_other_texts:
            contamination = []
            c_size = max(16, self.shingle_size * 2)
            c_step = max(8, self.shingle_step * 2)
            my_long = shingles(actual_text, c_size, c_step)
            self_expected_sh = shingles(exp_text, c_size, c_step)
            for other_idx, other_text in all_other_texts:
                if other_idx == exp_index:
                    continue
                other_compact = compact_text(other_text)
                if len(other_compact) < 40:
                    continue
                other_sh = shingles(other_text, c_size, c_step)
                if not other_sh:
                    continue
                # Text legitimately shared with this book's own expected content
                # (e.g. a duplicated book) is handled by the duplicate check, not
                # as cross-book contamination.  Only *residual* foreign shingles
                # count as contamination.
                residual = other_sh - self_expected_sh
                if len(residual) < max(3, int(0.10 * len(other_sh))):
                    continue
                contain = len(residual & my_long) / len(residual)
                if contain > 0.2:
                    contamination.append(f"第 {other_idx + 1} 本 {contain * 100:.1f}%")
            if contamination:
                rep.add("章节串书", "FAIL", "成品包含其他书籍的大量内容：" + "，".join(contamination[:4]))
            else:
                rep.add("章节串书", "PASS", "未检出其他书籍内容混入")
        else:
            rep.add("章节串书", "PASS", "仅单本，无跨书内容")

        rep.stats["actual_metadata"] = actual_meta.to_dict()
        rep.stats["actual_cover"] = content.get("cover")
        rep.stats["toc_entries"] = len(toc_flat)
        rep.stats["sha256_size"] = size
        return rep.finalize()

    # ------------------------------------------------------------------ #
    @staticmethod
    def _image_signature(content: Dict[str, Any], refs: List[str]) -> str:
        """Digest of the set of image bytes referenced by the book body."""
        pkg = content.get("pkg")
        if pkg is None:
            return ""
        digests = set()
        for ref in sorted(set(refs or [])):
            try:
                digests.add(hashlib.sha256(pkg.read_bytes(ref)).hexdigest())
            except Exception:
                continue
        if not digests:
            return ""
        return hashlib.sha256("|".join(sorted(digests)).encode("ascii")).hexdigest()

    # ------------------------------------------------------------------ #
    def _check_headings(self, expected: List[str], actual_compact: str) -> Tuple[int, int, int, List[str]]:
        seen_prev = None
        total = matched = order_bad = 0
        missing: List[str] = []
        cursor = 0
        for raw in expected:
            h = normalize_ws(raw)
            hc = compact_text(h)
            if len(hc) < 2 or hc == seen_prev:
                continue
            seen_prev = hc
            total += 1
            pos = actual_compact.find(hc, cursor)
            if pos >= 0:
                matched += 1
                cursor = pos + len(hc)
            else:
                missing.append(h)
                if hc in actual_compact:
                    order_bad += 1
        return total, matched, order_bad, missing

    # ------------------------------------------------------------------ #
    def _check_cover(self, rep: ValidationReport, target: str, exp_cover: Optional[bytes],
                     content: Dict[str, Any], path: Path) -> None:
        actual_cover = content.get("cover")
        actual_bytes: Optional[bytes] = content.get("cover_bytes")
        if target == "txt":
            if exp_cover:
                rep.add("封面", "WARNING", "TXT 目标格式不保留封面图片")
            else:
                rep.add("封面", "PASS", "封面缺失已如实记录；TXT 不涉及封面")
            return
        if exp_cover:
            if not actual_cover or actual_bytes is None:
                sev = "FAIL" if target in SINGLE_META_STRICT else "WARNING"
                rep.add("封面", sev, "已写入独立封面，但回读时未检出封面")
            elif target == "epub" and actual_bytes != exp_cover:
                rep.add("封面", "FAIL", "成品封面图片与应写入的独立封面字节不一致")
            else:
                rep.add("封面", "PASS", f"独立封面存在且可读取：{actual_cover}")
        else:
            if actual_cover:
                rep.add("封面", "WARNING", f"元数据标注封面缺失，但成品出现了封面：{actual_cover}（可能是转换器自动生成）")
            else:
                rep.add("封面", "PASS", "封面缺失状态已如实保留，未用合集封面冒充")

    # ------------------------------------------------------------------ #
    def _check_metadata(self, rep: ValidationReport, target: str, exp: BookMetadata, actual: BookMetadata) -> None:
        strict = target in SINGLE_META_STRICT

        def add(name: str, ok: bool, okdetail: str, baddetail: str, failure: str = "WARNING") -> None:
            if ok:
                rep.add(name, "PASS", okdetail)
            else:
                rep.add(name, failure, baddetail)

        if exp.title:
            ok = normalize_ws(actual.title) == normalize_ws(exp.title)
            add("元数据-标题", ok, f"标题回读一致：「{actual.title}」",
                f"期望「{exp.title}」，回读「{actual.title}」", "FAIL" if strict else "WARNING")
        else:
            rep.add("元数据-标题", "WARNING", "标题缺失或为待确认占位")
        if exp.authors:
            act = {a.casefold() for a in actual.authors}
            missing = [a for a in exp.authors if a.casefold() not in act]
            add("元数据-作者", not missing, "作者回读一致：" + "、".join(actual.authors),
                "作者未完整回读，缺少：" + "、".join(missing))
        else:
            rep.add("元数据-作者", "WARNING", "作者信息缺失（已如实留空）")
        if exp.language:
            ok = (not actual.language) or actual.language.lower().startswith(exp.language.lower()[:2])
            add("元数据-语言", bool(actual.language) and ok, f"语言：{actual.language}",
                f"语言未回读（期望 {exp.language}，实际「{actual.language}」）")
        elif actual.language:
            rep.add("元数据-语言", "PASS", f"语言：{actual.language}")
        else:
            rep.add("元数据-语言", "WARNING", "语言未知")
        # completeness based on planned metadata
        missing = list(exp.missing_fields)
        if not missing:
            rep.add("元数据-完整性", "PASS", "标题、作者、出版社、日期、ISBN、语言、封面字段齐全")
        else:
            sev = "WARNING"
            rep.add("元数据-完整性", sev, f"缺失 {len(missing)} 个字段：{', '.join(missing)}（均已如实留空，未编造）")
        # optional fields that were present and should survive
        persisted_missing: List[str] = []
        if exp.publisher and normalize_ws(actual.publisher) != normalize_ws(exp.publisher):
            persisted_missing.append("publisher")
        if exp.isbn and normalize_isbn(actual.isbn) != normalize_isbn(exp.isbn):
            persisted_missing.append("isbn")
        if exp.series and normalize_ws(actual.series) != normalize_ws(exp.series):
            persisted_missing.append("series")
        if target in {"epub", "azw3", "mobi"} and persisted_missing:
            rep.add("元数据-写入回读", "WARNING", "部分已写入字段未完整回读：" + "、".join(persisted_missing))
        elif target in {"txt"} and any([exp.publisher, exp.isbn, exp.series]):
            rep.add("元数据-写入回读", "WARNING", "TXT 目标格式不保留完整 OPF 元数据")
        else:
            rep.add("元数据-写入回读", "PASS", "已写入的出版信息/标识符回读正常")

    # ------------------------------------------------------------------ #
    def standalone_validate(self, path: Path) -> Tuple[ValidationReport, str]:
        """Structural re-validation without the original source (used by `validate` command)."""
        path = Path(path)
        ext = _ext(path)
        rep = ValidationReport()
        if not path.is_file() or path.stat().st_size == 0:
            rep.add("文件存在", "FAIL", "文件不存在或为空。")
            return rep.finalize(), ""
        rep.add("文件存在", "PASS", f"{path.name}（{path.stat().st_size} 字节）")
        if ext not in {"epub", "azw3", "mobi", "pdf", "docx", "txt"}:
            rep.add("格式正确", "FAIL", f"不在可验证格式列表中：.{ext}")
            return rep.finalize(), ""
        content, err, _ = self._load_any(path, ext, "standalone_" + re.sub(r"[^A-Za-z0-9]+", "_", path.stem)[:40])
        if err or content is None:
            rep.add("可正常打开", "FAIL", err or "无法打开")
            rep.add("格式正确", "FAIL", "无法被对应解析器打开")
            return rep.finalize(), ""
        rep.add("可正常打开", "PASS", "解析成功" if ext == "epub" else "Calibre 可读取并成功回读为 EPUB")
        rep.add("格式正确", "PASS", f"扩展名与 {ext.upper()} 解析结果一致")
        text = content.get("text", "")
        words = count_words(text)
        rep.add("正文存在", "PASS" if words >= self.min_body_words else "FAIL", f"正文约 {words} 词")
        toc_flat = content.get("toc_flat", [])
        if toc_flat and content.get("toc_links_ok", True):
            rep.add("目录导航", "PASS", f"目录 {len(toc_flat)} 个条目")
        else:
            rep.add("目录导航", "FAIL" if ext in TOC_STRICT else "WARNING",
                    "目录缺失或链接损坏" + ("（该格式可能不保留导航）" if ext not in TOC_STRICT else ""))
        missing_refs = content.get("image_refs_missing", [])
        rep.add("图片资源", "FAIL" if missing_refs else "PASS",
                ("缺失引用：" + "、".join(missing_refs[:3])) if missing_refs else "图片引用完整")
        broken = content.get("broken_links", [])
        if broken:
            rep.add("内部链接", "WARNING", f"{len(broken)} 个链接目标缺失（可能指向合集内其他书籍）")
        else:
            rep.add("内部链接", "PASS", "未发现失效的内部链接")
        if content.get("cover"):
            rep.add("封面", "PASS", f"检出封面：{content['cover']}")
        else:
            rep.add("封面", "WARNING", "未检出封面")
        meta: BookMetadata = content.get("metadata") or BookMetadata()
        rep.add("元数据-标题", "PASS" if meta.title else "WARNING", f"标题：「{meta.title}」" if meta.title else "缺少标题")
        rep.add("元数据-作者", "PASS" if meta.authors else "WARNING",
                "作者：" + "、".join(meta.authors) if meta.authors else "缺少作者")
        missing_fields = [f for f in ("title", "authors", "publisher", "published_date", "isbn", "language") if not getattr(meta, f)]
        if not content.get("cover"):
            missing_fields.append("cover")
        rep.add("元数据-完整性", "PASS" if not missing_fields else "WARNING",
                "核心字段齐全" if not missing_fields else "缺失：" + ", ".join(missing_fields))
        rep.stats["actual_metadata"] = meta.to_dict()
        rep.stats["toc_entries"] = len(toc_flat)
        rep.stats["actual_cover"] = content.get("cover")
        return rep.finalize(), text
