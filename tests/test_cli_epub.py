"""End-to-end EPUB tests through the public CLI."""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from core.epub_package import EpubPackage
from engines.epub import read_epub_content
from tests.helpers import build_fixture_epub, default_books, make_png
from tests.testutil import Workspace, read_manifest, read_report


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class EpubEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("epub")
        self.addCleanup(self.ws.cleanup)

    def test_analyze_is_read_only_and_reports_boundaries(self) -> None:
        src = build_fixture_epub(self.ws.input / "omnibus.epub", default_books(2))
        before = sha(src)
        proc = self.ws.run_cli("analyze", str(src), "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["mode"], "multi")
        self.assertEqual(data["estimated_book_count"], 2)
        self.assertFalse(data["requires_review"])
        self.assertEqual(data["unit_count"], 6)
        self.assertEqual(len(data["units"]), 6)
        self.assertEqual(sha(src), before, "analyze must never modify the input")
        self.assertEqual(self.ws.task_dirs(), [], "analyze must not create task output directories")

    def test_single_epub_split_preserves_metadata_cover_and_input(self) -> None:
        src = build_fixture_epub(self.ws.input / "lone.epub", default_books(1), single=True)
        before = sha(src)
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        manifest = read_manifest(task)
        report = read_report(task)
        self.assertEqual(manifest["status"], "completed")
        self.assertEqual(len(report["items"]), 1)
        it = report["items"][0]
        self.assertEqual(it["title"], "The Lone Example")
        self.assertEqual(it["authors"], ["Alice Example"])
        self.assertEqual(it["final_status"], "done")
        self.assertEqual(it["validation"]["overall"], "PASS")
        self.assertEqual(it["cover_status"], "original")
        self.assertEqual(it["metadata_missing"], [])
        self.assertTrue(it["output_filename"].endswith(".epub"))
        # Deliverables live directly in output/; work subdirectories stay in task dir
        for sub in ("covers", "metadata", "reports"):
            self.assertTrue((task / sub).is_dir(), sub)
        self.assertFalse((task / "ZIP").exists())
        self.assertEqual(list(self.ws.output.rglob("*.zip")), [])
        # Metadata survives round-trip including series and cover bytes
        out = self.ws.output / it["output_filename"]
        content = read_epub_content(out)
        pkg = EpubPackage(out)
        try:
            self.assertEqual(pkg.metadata.title, "The Lone Example")
            self.assertEqual(pkg.metadata.authors, ["Alice Example"])
            self.assertEqual(pkg.metadata.isbn, "9780000000019")
            self.assertEqual(pkg.metadata.publisher, "Example Press")
            self.assertEqual(pkg.metadata.series, "Example Series")
            self.assertEqual(pkg.metadata.series_index, "2")
            self.assertEqual(pkg.metadata.language, "en")
            cover_data = pkg.read_bytes(pkg.cover_zip_path)
        finally:
            pkg.close()
        src_pkg = EpubPackage(src)
        try:
            src_cover = src_pkg.read_bytes(src_pkg.cover_zip_path)
        finally:
            src_pkg.close()
        self.assertEqual(cover_data, src_cover, "single book keeps the original cover bytes")
        # Content coverage and chapter completeness
        self.assertEqual(it["content_integrity"]["coverage"], 1.0)
        self.assertEqual(it["content_integrity"]["chapter_matched"], it["content_integrity"]["chapter_expected"])
        self.assertIn("marker1x2y2z4", content["text"])
        # Input untouched and report files written
        self.assertEqual(sha(src), before)
        self.assertTrue((task / "reports" / "report.md").is_file())
        self.assertIn(manifest["task_id"], (task / "reports" / "report.md").read_text(encoding="utf-8"))
        # Original metadata values are not fabricated
        meta_json = json.loads((task / "metadata" / (Path(it["output_filename"]).stem + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(meta_json["metadata_export"]["publisher"], "Example Press")
        self.assertEqual(meta_json["metadata_export"]["field_sources"]["title"], "source_metadata")

    def test_two_book_epub_split_independent_metadata_and_covers(self) -> None:
        src = build_fixture_epub(self.ws.input / "omnibus.epub", default_books(2))
        before = sha(src)
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        report = read_report(task)
        self.assertEqual(report["task_status"], "completed")
        self.assertEqual(report["detected_book_count"], 2)
        self.assertEqual(len(report["items"]), 2)
        self.assertEqual([i["title"] for i in report["items"]], ["The Example Book 1", "The Example Book 2"])
        self.assertEqual([i["authors"] for i in report["items"]], [["Alice Example"], ["Bob Sample"]])
        self.assertEqual([i["metadata"]["isbn"] for i in report["items"]], ["9780000000019", "9780000000026"])
        self.assertEqual([i["metadata"]["publisher"] for i in report["items"]], ["Example Press", "Example Press"])
        self.assertEqual([i["metadata"]["published_date"] for i in report["items"]], ["2011", "2012"])
        for it in report["items"]:
            self.assertEqual(it["final_status"], "done", it.get("error"))
            self.assertEqual(it["cover_status"], "extracted_from_section")
            self.assertEqual(it["metadata_missing"], [])
            self.assertEqual(it["content_integrity"]["coverage"], 1.0)
            self.assertGreaterEqual(it["content_integrity"]["toc_entries"], 3)
            self.assertTrue(it["output_filename"].startswith(f"{it['index']:02d}_"))
        # Covers are per-book, different from each other and from the omnibus cover
        covers = [task / "covers" / (Path(i["output_filename"]).stem + ".png") for i in report["items"]]
        for c in covers:
            self.assertTrue(c.is_file(), c)
        hashes = [sha(c) for c in covers]
        self.assertEqual(len(set(hashes)), 2, "each book must have its own cover")
        src_pkg = EpubPackage(src)
        try:
            glob_cover = src_pkg.read_bytes(src_pkg.cover_zip_path)
        finally:
            src_pkg.close()
        self.assertNotIn(hashlib.sha256(glob_cover).hexdigest(), hashes, "collection cover must not be reused")
        # No cross-book leakage; original input identical
        b1 = read_epub_content(self.ws.output / report["items"][0]["output_filename"])
        b2 = read_epub_content(self.ws.output / report["items"][1]["output_filename"])
        self.assertIn("marker1x2y2z4", b1["text"])
        self.assertNotIn("marker2x", b1["text"])
        self.assertIn("marker2x2y2z4", b2["text"])
        self.assertNotIn("marker1x", b2["text"])
        self.assertEqual(sha(src), before)
        self.assertEqual(list(self.ws.output.rglob("*.zip")), [])
        self.assertIn("元数据完整", (task / "reports" / "report.md").read_text(encoding="utf-8"))

    def test_five_book_epub_split_has_no_fixed_book_limit(self) -> None:
        src = build_fixture_epub(self.ws.input / "five.epub", default_books(5))
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        report = read_report(task)
        self.assertEqual(report["detected_book_count"], 5)
        self.assertEqual(len(report["items"]), 5)
        self.assertTrue(all(i["final_status"] == "done" for i in report["items"]), [i.get("error") for i in report["items"]])
        self.assertEqual([i["index"] for i in report["items"]], [1, 2, 3, 4, 5])
        self.assertTrue(report["items"][4]["output_filename"].startswith("05_"))
        for i in range(1, 6):
            self.assertTrue(any(f"marker{i}x" in read_epub_content(self.ws.output / report["items"][i - 1]["output_filename"])["text"] for _ in [0]))
            self.assertEqual(report["items"][i - 1]["content_integrity"]["coverage"], 1.0)
        self.assertEqual(list(self.ws.output.rglob("*.zip")), [])

    def test_single_xhtml_containing_several_books_is_split(self) -> None:
        src = build_fixture_epub(self.ws.input / "samefile.epub", default_books(2), same_file=True)
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        m = read_manifest(task)
        self.assertTrue(m["normalization"]["hijacked_units"])
        report = read_report(task)
        self.assertEqual(report["delivered_count"], 2)
        self.assertEqual([i["title"] for i in report["items"]], ["The Example Book 1", "The Example Book 2"])
        for it in report["items"]:
            self.assertEqual(it["final_status"], "done", it.get("error"))
            self.assertEqual(it["cover_status"], "extracted_from_section")
            self.assertEqual(it["content_integrity"]["coverage"], 1.0)
        b1 = read_epub_content(self.ws.output / report["items"][0]["output_filename"])["text"]
        b2 = read_epub_content(self.ws.output / report["items"][1]["output_filename"])["text"]
        self.assertIn("marker1x1", b1)
        self.assertIn("marker1x2", b1)
        self.assertNotIn("marker2x", b1)
        self.assertIn("marker2x1", b2)
        self.assertIn("marker2x2", b2)
        self.assertNotIn("marker1x", b2)

    def test_missing_cover_is_kept_missing_not_fabricated(self) -> None:
        books = default_books(1)
        books[0]["cover"] = False
        src = build_fixture_epub(self.ws.input / "nocover.epub", books, single=True, collection_cover=False)
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        report = read_report(task)
        it = report["items"][0]
        self.assertEqual(it["final_status"], "warning")
        self.assertEqual(it["cover_status"], "missing")
        self.assertIn("cover", it["metadata_missing"])
        cover_check = next(c for c in it["validation"]["checks"] if c["name"] == "封面")
        self.assertEqual(cover_check["status"], "PASS")
        self.assertIn("未用合集封面冒充", cover_check["detail"])
        pkg = EpubPackage(self.ws.output / it["output_filename"])
        try:
            self.assertIsNone(pkg.cover_zip_path, "no default/collection cover may be injected")
        finally:
            pkg.close()
        self.assertEqual(list((task / "covers").iterdir()), [])

    def test_thirteen_book_collection_is_fully_split(self) -> None:
        # Supports arbitrary book counts; 13 is the largest synthetic collection exercised end-to-end here.
        books = default_books(13)
        src = build_fixture_epub(self.ws.input / "thirteen.epub", books)
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 0, proc.stdout[-3000:] + proc.stderr[-2000:])
        task = self.ws.latest_task()
        report = read_report(task)
        self.assertEqual(report["detected_book_count"], 13)
        self.assertEqual(report["delivered_count"], 13)
        self.assertEqual(report["task_status"], "completed")
        self.assertEqual([i["title"] for i in report["items"]], [b["title"] for b in books])
        for idx, it in enumerate(report["items"], start=1):
            self.assertEqual(it["final_status"], "done", (idx, it.get("error")))
            self.assertTrue(it["output_filename"].startswith(f"{idx:02d}_"), it["output_filename"])
            self.assertEqual(it["cover_status"], "extracted_from_section")
            self.assertEqual(it["content_integrity"]["coverage"], 1.0)
            self.assertEqual(it["authors"], [books[idx - 1]["author"]])
        # spot-check first and last book for isolation
        first = read_epub_content(self.ws.output / report["items"][0]["output_filename"])["text"]
        last = read_epub_content(self.ws.output / report["items"][-1]["output_filename"])["text"]
        self.assertIn("marker1x1y0z0", first)
        self.assertNotIn("marker13x", first)
        self.assertIn("marker13x1y0z0", last)
        self.assertNotIn("marker12x", last)
        self.assertEqual(len(list((task / "covers").iterdir())), 13)

    def test_repeat_run_never_overwrites_previous_task(self) -> None:
        src = build_fixture_epub(self.ws.input / "lone.epub", default_books(1), single=True)
        p1 = self.ws.run_cli("split", str(src))
        p2 = self.ws.run_cli("split", str(src))
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        dirs = self.ws.task_dirs()
        self.assertEqual(len(dirs), 2)
        ids = [read_manifest(d)["task_id"] for d in dirs]
        self.assertNotEqual(ids[0], ids[1])
        f1 = self.ws.output / read_report(dirs[0])["items"][0]["output_filename"]
        h1 = sha(f1)
        # running again must not alter first task's output
        p3 = self.ws.run_cli("split", str(src))
        self.assertEqual(p3.returncode, 0)
        self.assertEqual(sha(f1), h1)


if __name__ == "__main__":
    unittest.main()
