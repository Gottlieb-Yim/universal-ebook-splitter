"""Validation, fail-safe boundary handling, review flow, duplicate and DRM tests."""

from __future__ import annotations

import copy
import hashlib
import json
import unittest
from pathlib import Path

from core.config import load_config
from core.epub_package import EpubPackage
from core.metadata import MetadataManager
from core.models import BookMetadata, Unit
from core.validator import ValidationService
from engines.detector import BookDetector, apply_manual_review
from engines.epub import EpubEngine, read_epub_content
from tests.helpers import build_fixture_epub, default_books, make_png
from tests.testutil import Workspace, read_manifest, read_report


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fake_unit(i: int, title: str, text: str, *, heading: bool = True) -> Unit:
    headings = [{"tag": "h1", "text": title, "id": f"h{i}"}] if heading else []
    return Unit(index=i, href=f"t{i}.xhtml", source_href=f"t{i}.xhtml", title=title if heading else "",
                text=text, headings=headings, ids=[f"h{i}"] if heading else [], word_count=len(text.split()),
                content_bytes=b"")


class DetectorSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()

    def test_part_markers_alone_never_trigger_split(self) -> None:
        units = [
            fake_unit(0, "Part I: Beginnings", "Part I: Beginnings"),
            fake_unit(1, "Chapter 1: One", "Chapter 1: One " + "word " * 300),
            fake_unit(2, "Chapter 2: Two", "Chapter 2: Two " + "word " * 300),
            fake_unit(3, "Part II: Endings", "Part II: Endings"),
            fake_unit(4, "Chapter 1: Again", "Chapter 1: Again " + "word " * 300),
            fake_unit(5, "Chapter 2: Final", "Chapter 2: Final " + "word " * 300),
        ]
        det = BookDetector(self.cfg).detect(units, [])
        self.assertEqual(det.mode, "single")
        self.assertFalse(det.requires_review)
        self.assertEqual(len(det.spans), 1)
        self.assertEqual((det.spans[0].start_unit, det.spans[0].end_unit), (0, 6))
        self.assertTrue(any("分部" in r or "Part" in r for r in det.reasons + [e for c in det.candidates for e in c.evidence]))

    def test_chapters_only_single_book(self) -> None:
        units = [fake_unit(0, "The Only Novel", "The Only Novel " + "word " * 250)]
        for i in range(1, 5):
            units.append(fake_unit(i, f"Chapter {i}", f"Chapter {i} " + "word " * 250))
        det = BookDetector(self.cfg).detect(units, [])
        self.assertEqual(det.mode, "single")
        self.assertEqual(len(det.spans), 1)
        self.assertEqual(len(det.candidates), 0)

    def test_lone_late_boundary_requires_review(self) -> None:
        # first "book" has only a weak title page; the second has title+copyright
        units = [
            fake_unit(0, "First Story", "First Story by A. Writer " + "word " * 30),
            fake_unit(1, "Chapter 1", "Chapter 1 " + "word " * 300),
            fake_unit(2, "Chapter 2", "Chapter 2 " + "word " * 300),
            fake_unit(3, "Second Story", "Second Story by B. Writer Copyright 2020 B. Writer ISBN 9780000000000"),
            fake_unit(4, "Chapter 1", "Chapter 1 " + "word " * 300),
        ]
        det = BookDetector(self.cfg).detect(units, [])
        self.assertEqual(det.mode, "uncertain")
        self.assertTrue(det.requires_review)
        self.assertEqual(det.spans, [])
        self.assertEqual([c.unit_index for c in det.candidates if c.strong and c.score >= 3.0], [3])

    def test_manual_review_requires_boundary_zero_and_ordered(self) -> None:
        units = [fake_unit(0, "A", "A " + "word " * 250), fake_unit(1, "B", "B " + "word " * 250),
                 fake_unit(2, "C", "C " + "word " * 250)]
        det = BookDetector(self.cfg).detect(units, [])
        with self.assertRaises(ValueError):
            apply_manual_review(det, units, [{"unit_index": 1}, {"unit_index": 2}], self.cfg)
        fixed = apply_manual_review(det, units, [{"unit_index": 0}, {"unit_index": 2}], self.cfg)
        self.assertEqual(fixed.mode, "multi")
        self.assertEqual([(s.start_unit, s.end_unit) for s in fixed.spans], [(0, 2), (2, 3)])
        self.assertFalse(fixed.requires_review)


class ReviewAndSafetyCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("safety")
        self.addCleanup(self.ws.cleanup)

    def _ambiguous_fixture(self) -> Path:
        books = default_books(2)
        books[0]["copyright"] = False  # only the second book has a copyright page
        return build_fixture_epub(self.ws.input / "ambiguous.epub", books)

    def test_ambiguous_collection_pauses_then_review_file_splits(self) -> None:
        src = self._ambiguous_fixture()
        before = sha(src)
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        m = read_manifest(task)
        r = read_report(task)
        self.assertEqual(m["status"], "needs_review")
        self.assertEqual(r["items"], [])
        self.assertEqual(r["task_status"], "needs_review")
        self.assertEqual(list(self.ws.output.glob("*.epub")), [])
        self.assertFalse((task / "ZIP").exists())
        self.assertEqual(sha(src), before, "no unsafe split and no input modification")
        self.assertTrue(any("人工确认" in x for x in r["detection"]["reasons"]))
        # analyze reports the same uncertainty and lists units for manual review
        an = self.ws.run_cli("analyze", str(src), "--json")
        self.assertEqual(an.returncode, 0)
        data = json.loads(an.stdout)
        self.assertTrue(data["requires_review"])
        self.assertEqual(len(data["units"]), 6)
        # human supplies boundaries
        review = {
            "boundaries": [
                {"unit_index": 0, "title_hint": "The Example Book 1", "author_hint": "Alice Example"},
                {"unit_index": 3, "title_hint": "The Example Book 2", "author_hint": "Bob Sample"},
            ]
        }
        rf = self.ws.root / "review.json"
        rf.write_text(json.dumps(review), encoding="utf-8")
        proc2 = self.ws.run_cli("split", str(src), "--review-file", str(rf))
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        task2 = self.ws.latest_task()
        r2 = read_report(task2)
        self.assertEqual(r2["task_status"], "completed_with_warnings")
        self.assertEqual([i["title"] for i in r2["items"]], ["The Example Book 1", "The Example Book 2"])
        self.assertTrue(r2["review"]["completed"])
        self.assertEqual(r2["detection"]["mode"], "multi")

    def test_resume_pending_task_with_review_file(self) -> None:
        src = self._ambiguous_fixture()
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        self.assertEqual(read_manifest(task)["status"], "needs_review")
        rf = self.ws.root / "review_resume.json"
        rf.write_text(json.dumps({"spans": [
            {"start_unit": 0, "title_hint": "The Example Book 1", "author_hint": "Alice Example"},
            {"start_unit": 3, "title_hint": "The Example Book 2", "author_hint": "Bob Sample"},
        ]}), encoding="utf-8")
        # resume without a review decision stays paused
        proc_still = self.ws.run_cli("resume", str(task))
        self.assertEqual(proc_still.returncode, 2, proc_still.stdout + proc_still.stderr)
        self.assertEqual(len(self.ws.task_dirs()), 1, "resume must reuse the existing task directory")
        proc2 = self.ws.run_cli("resume", str(task), "--review-file", str(rf))
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
        self.assertEqual(len(self.ws.task_dirs()), 1)
        r = read_report(task)
        self.assertEqual(r["task_status"], "completed_with_warnings")
        self.assertEqual(len(r["items"]), 2)
        self.assertEqual(read_report(self.ws.latest_task())["task_id"], task.name)

    def test_resume_completed_task_reuses_outputs_without_reprocessing(self) -> None:
        src = build_fixture_epub(self.ws.input / "lone.epub", default_books(1), single=True)
        p1 = self.ws.run_cli("split", str(src))
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        task = self.ws.latest_task()
        r = read_report(task)
        out = self.ws.output / r["items"][0]["output_filename"]
        h_before = sha(out)
        proc = self.ws.run_cli("resume", str(task))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("跳过重复处理", proc.stdout)
        self.assertIn("复用已保存的拆分方案", proc.stdout)
        self.assertEqual(sha(out), h_before)
        self.assertEqual(len(list(self.ws.output.glob("*.epub"))), 1)
        log = (self.ws.logs / f"{task.name}.log").read_text(encoding="utf-8")
        self.assertIn("跳过重复处理", log)
        self.assertFalse((task / "ZIP").exists())

    def test_duplicate_books_flagged_and_excluded(self) -> None:
        base = default_books(1)[0]
        dup = copy.deepcopy(base)
        dup["title"] = "A Duplicate Volume"
        base["title"] = "The Original Volume"
        dup["isbn"] = "9780000000094"
        src = build_fixture_epub(self.ws.input / "dups.epub", [base, dup])
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        r = read_report(task)
        self.assertEqual(r["task_status"], "partial")
        self.assertEqual(len(r["items"]), 2)
        first, second = r["items"]
        self.assertIn(first["final_status"], ("done", "warning"), first.get("error"))
        self.assertEqual(second["final_status"], "failed")
        dup_checks = [c for c in second["validation"]["checks"] if c["name"] == "重复书籍"]
        self.assertEqual(dup_checks[0]["status"], "FAIL")
        self.assertIn("重复度", dup_checks[0]["detail"])
        # failed output is moved out of output/ into rejected/ and not delivered
        self.assertEqual([p.name for p in self.ws.output.glob("*.epub")], [first["output_filename"]])
        self.assertTrue(second["output_filename"].startswith("rejected/"))
        self.assertTrue((task / second["output_filename"]).is_file())
        self.assertNotIn("zip", r)
        self.assertFalse((task / "ZIP").exists())

    def test_missing_metadata_is_left_empty_not_fabricated(self) -> None:
        books = default_books(2)
        books[0].update({"title": "Book 1: Alpha Story", "author": "", "cover": False})
        books[1].update({"title": "Book 2: Beta Story", "author": "", "cover": False})
        src = build_fixture_epub(self.ws.input / "nometa.epub", books, include_copyright=False, collection_cover=False)
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        r = read_report(task)
        self.assertEqual(r["task_status"], "completed_with_warnings")
        self.assertEqual([i["title"] for i in r["items"]], ["Alpha Story", "Beta Story"])
        for it in r["items"]:
            self.assertEqual(it["final_status"], "warning")
            self.assertEqual(it["authors"], [])
            for field in ("authors", "publisher", "published_date", "isbn", "cover"):
                self.assertIn(field, it["metadata_missing"], (it["title"], field))
            self.assertNotIn("authors", it["metadata"]["field_sources"])
            self.assertEqual(it["cover_status"], "missing")
            title_check = next(c for c in it["validation"]["checks"] if c["name"] == "元数据-标题")
            self.assertEqual(title_check["status"], "PASS")
            author_check = next(c for c in it["validation"]["checks"] if c["name"] == "元数据-作者")
            self.assertEqual(author_check["status"], "WARNING")

    def test_drm_epub_rejected_and_font_obfuscation_allowed(self) -> None:
        drm_src = build_fixture_epub(
            self.ws.input / "drm.epub", default_books(1), single=True,
            encrypt_algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc",
        )
        an = self.ws.run_cli("analyze", str(drm_src))
        self.assertEqual(an.returncode, 1, an.stdout + an.stderr)
        self.assertIn("DRM_PROTECTED", an.stdout + an.stderr)
        sp = self.ws.run_cli("split", str(drm_src))
        self.assertEqual(sp.returncode, 1)
        task = self.ws.latest_task()
        m = read_manifest(task)
        self.assertEqual(m["status"], "failed")
        self.assertIn("DRM_PROTECTED", m["error"])
        self.assertEqual(list(self.ws.output.glob("*.epub")), [])
        # font obfuscation is not DRM and must remain analyzable
        font_src = build_fixture_epub(
            self.ws.input / "font_obf.epub", default_books(1), single=True,
            encrypt_algorithm="http://www.idpf.org/2008/embedding",
        )
        an2 = self.ws.run_cli("analyze", str(font_src), "--json")
        self.assertEqual(an2.returncode, 0, an2.stdout + an2.stderr)
        self.assertEqual(json.loads(an2.stdout)["estimated_book_count"], 1)

    def test_corrupt_empty_and_unsupported_inputs(self) -> None:
        corrupt = self.ws.input / "broken.epub"
        corrupt.write_bytes(b"this is not a zip file")
        sp = self.ws.run_cli("split", str(corrupt))
        self.assertEqual(sp.returncode, 1)
        m = read_manifest(self.ws.latest_task())
        self.assertEqual(m["status"], "failed")
        self.assertIn("CORRUPT_FILE", m["error"])
        empty = self.ws.input / "empty.txt"
        empty.write_bytes(b"")
        an = self.ws.run_cli("analyze", str(empty))
        self.assertEqual(an.returncode, 1)
        self.assertIn("CORRUPT_FILE", an.stdout + an.stderr)
        unsupported = self.ws.input / "novel.fb2"
        unsupported.write_text("<FictionBook></FictionBook>", encoding="utf-8")
        an2 = self.ws.run_cli("analyze", str(unsupported))
        self.assertEqual(an2.returncode, 1)
        self.assertIn("UNSUPPORTED_FORMAT", an2.stdout + an2.stderr)
        missing = self.ws.input / "does_not_exist.epub"
        an3 = self.ws.run_cli("analyze", str(missing))
        self.assertEqual(an3.returncode, 1)


class ValidatorDirectTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("validator")
        self.addCleanup(self.ws.cleanup)
        self.cfg = load_config()
        self.src = build_fixture_epub(self.ws.input / "two.epub", default_books(2))
        self.engine = EpubEngine(self.cfg)
        self.source = self.engine.load(self.src)
        self.det = BookDetector(self.cfg).detect(self.source.units, self.source.toc)
        self.assertFalse(self.det.requires_review)

    def tearDown(self) -> None:
        self.engine.close(self.source)

    def _expected(self, idx: int, metadata: BookMetadata, cover: bytes | None):
        sp = self.det.spans[idx]
        units = self.source.units[sp.start_unit:sp.end_unit]
        return {
            "metadata": metadata,
            "text": self.source.span_text(sp.start_unit, sp.end_unit),
            "headings": [h["text"] for u in units for h in u.headings if h["tag"] in ("h1", "h2", "h3")],
            "images": [r for u in units for r in u.image_refs],
            "cover_bytes": cover,
            "index": idx,
        }

    def test_truncated_output_fails_coverage_and_chapter_checks(self) -> None:
        mm = MetadataManager(self.cfg)
        sp = self.det.spans[0]
        meta, cover, _, _ = mm.build(self.source, sp, 0, 2)
        meta.title = "Truncated"
        out_trunc = self.ws.root / "truncated.epub"
        # span 0..2 drops the final chapter of book 1
        self.engine.materialize_book(self.source, 0, 2, meta, cover, out_trunc)
        expected = self._expected(0, meta, cover)
        val = ValidationService(self.cfg, work_dir=self.ws.root / "vwork")
        rep = val.validate_book(out_trunc, "epub", expected, tag="trunc")
        self.assertEqual(rep.overall, "FAIL")
        names = {c.name: c.status for c in rep.checks}
        self.assertEqual(names["内容完整性"], "FAIL")
        self.assertEqual(names["无明显截断"], "FAIL")
        self.assertEqual(names["封面"], "PASS", "cover can still be fine; failure must be about content")
        self.assertEqual(names["章节顺序"], "FAIL")

    def test_cross_book_contamination_detected(self) -> None:
        mm = MetadataManager(self.cfg)
        sp0 = self.det.spans[0]
        meta0, cover0, _, _ = mm.build(self.source, sp0, 0, 2)
        # Deliberately build an output containing BOTH books and validate it as book 1
        meta_big = copy.deepcopy(meta0)
        out_big = self.ws.root / "both.epub"
        self.engine.materialize_book(self.source, 0, len(self.source.units), meta_big, cover0, out_big)
        expected = self._expected(0, meta0, cover0)
        other_texts = [(i, self.source.span_text(s.start_unit, s.end_unit)) for i, s in enumerate(self.det.spans)]
        val = ValidationService(self.cfg, work_dir=self.ws.root / "vwork2")
        rep = val.validate_book(out_big, "epub", expected, all_other_texts=other_texts, tag="contam")
        names = {c.name: c.status for c in rep.checks}
        self.assertEqual(names["章节串书"], "FAIL")
        self.assertEqual(names["重复书籍"], "PASS")
        self.assertEqual(rep.overall, "FAIL")

    def test_corrupt_epub_output_fails_early(self) -> None:
        bad = self.ws.root / "bad.epub"
        bad.write_bytes(b"corrupted")
        mm = MetadataManager(self.cfg)
        meta, cover, _, _ = mm.build(self.source, self.det.spans[0], 0, 2)
        val = ValidationService(self.cfg, work_dir=self.ws.root / "vwork3")
        rep = val.validate_book(bad, "epub", self._expected(0, meta, cover), tag="bad")
        self.assertEqual(rep.overall, "FAIL")
        self.assertEqual(rep.checks[0].name, "文件存在")
        self.assertEqual(rep.checks[0].status, "PASS")
        opened = next(c for c in rep.checks if c.name == "可正常打开")
        self.assertEqual(opened.status, "FAIL")
        # validation stops right after the open failure: no content/TOC/metadata checks are invented
        self.assertEqual([c.name for c in rep.checks], ["文件存在", "可正常打开", "格式正确"])

    def test_output_with_wrong_cover_bytes_fails(self) -> None:
        mm = MetadataManager(self.cfg)
        sp = self.det.spans[0]
        meta, cover, _, _ = mm.build(self.source, sp, 0, 2)
        out = self.ws.root / "covercheck.epub"
        self.engine.materialize_book(self.source, sp.start_unit, sp.end_unit, meta, cover, out)
        expected = self._expected(0, meta, cover)
        expected["cover_bytes"] = make_png(100, 150, (1, 2, 3), noise=True)  # different from embedded cover
        rep = ValidationService(self.cfg, work_dir=self.ws.root / "vwork4").validate_book(out, "epub", expected, tag="cov")
        names = {c.name: c.status for c in rep.checks}
        self.assertEqual(names["封面"], "FAIL")
        self.assertEqual(rep.overall, "FAIL")


if __name__ == "__main__":
    unittest.main()
