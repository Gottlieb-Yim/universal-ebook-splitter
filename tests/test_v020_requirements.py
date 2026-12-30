"""Tests for v0.2.0 requirements: no collection cover/metadata, no ZIP, output/ + cleanup."""

from __future__ import annotations

import hashlib
import json
import unittest
import zipfile
from pathlib import Path

from core.epub_package import EpubPackage
from core.models import BookMetadata
from engines.epub import EpubEngine, read_epub_content
from tests.helpers import build_comic_collection_epub, default_books
from tests.testutil import Workspace, read_manifest, read_report


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class CollectionCoverAndMetadataIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("comic_v02")
        self.addCleanup(self.ws.cleanup)
        self.src = build_comic_collection_epub(self.ws.input / "comics.epub", default_books(2))
        pkg = EpubPackage(self.src)
        try:
            self.coll_cover = pkg.read_bytes(pkg.cover_zip_path)
        finally:
            pkg.close()

    def test_split_comics_drop_collection_cover_and_metadata(self) -> None:
        proc = self.ws.run_cli("split", str(self.src), input_text="n\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        report = read_report(task)
        self.assertEqual(report["task_status"], "completed")
        self.assertEqual(len(report["items"]), 2)
        books = sorted(self.ws.output.glob("*.epub"))
        self.assertEqual(len(books), 2)
        self.assertEqual(list(self.ws.output.rglob("*.zip")), [])
        self.assertFalse((task / "ZIP").exists())
        self.assertFalse((task / "books").exists())

        coll_hash = sha_bytes(self.coll_cover)
        forbidden_meta = [
            b"Omnibus Comics Collection", b"Various Comic Artists", b"Comic House",
            b"Collection level description", b"Collection rights", b"Comic Comics", b"Comics",
            b"urn:uuid:comic-collection-0001",
        ]
        for out in books:
            with zipfile.ZipFile(out) as zf:
                names = zf.namelist()
                self.assertNotIn("OEBPS/images/collection_cover.png", names)
                for name in names:
                    data = zf.read(name)
                    self.assertNotEqual(sha_bytes(data), coll_hash, f"collection cover leaked in {out.name}:{name}")
                    if name.endswith(".opf"):
                        for token in forbidden_meta:
                            self.assertNotIn(token, data, f"collection metadata leaked: {token!r} in {out.name}")
            pkg = EpubPackage(out)
            try:
                self.assertIn(pkg.metadata.title, ("The Example Book 1", "The Example Book 2"))
                self.assertTrue(pkg.metadata.authors)
                self.assertEqual(pkg.metadata.publisher, "Example Press")
                self.assertTrue(pkg.metadata.isbn)
                # Each book keeps its own cover, never the collection cover.
                self.assertTrue(pkg.cover_zip_path)
                self.assertNotEqual(sha_bytes(pkg.read_bytes(pkg.cover_zip_path)), coll_hash)
            finally:
                pkg.close()
            content = read_epub_content(out)
            self.assertNotIn("collection_cover.png", " ".join(content["image_refs_present"]))
        for it in report["items"]:
            self.assertEqual(it["cover_status"], "extracted_from_section")
            self.assertEqual(it["final_status"], "done", it.get("error"))

    def test_materialize_strips_collection_cover_even_inside_span(self) -> None:
        engine = EpubEngine()
        src = engine.load(self.src)
        try:
            meta = BookMetadata(title="Span Including Cover", language="en")
            dest = self.ws.root / "span.epub"
            info = engine.materialize_book(
                src, 0, 4, meta, None, dest, strip_collection_cover=True
            )
            self.assertGreaterEqual(info["stripped_collection_cover_units"], 1)
            content = read_epub_content(dest)
            self.assertNotIn("OEBPS/images/collection_cover.png", content["pkg"].names)
            self.assertFalse(any("collection_cover" in n for n in content["pkg"].names))
            self.assertNotIn("collection_cover.png", " ".join(content["image_refs_present"]))
            self.assertIn("Comic 1 panel", content["text"])
        finally:
            engine.close(src)


class OutputFolderAndCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("cleanup_v02")
        self.addCleanup(self.ws.cleanup)
        self.src = build_comic_collection_epub(self.ws.input / "comics.epub", default_books(2))

    def test_yes_answer_deletes_work_files_and_keeps_output_ebooks(self) -> None:
        proc = self.ws.run_cli("split", str(self.src), input_text="y\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("是否删除工作过程产生的其他文件", proc.stdout)
        self.assertEqual(len(list(self.ws.output.glob("*.epub"))), 2)
        self.assertEqual(self.ws.task_dirs(), [])
        self.assertEqual(list(self.ws.reports.iterdir()), [])
        self.assertEqual(list(self.ws.logs.iterdir()), [])
        self.assertEqual([p for p in self.ws.output.iterdir() if p.suffix.lower() == ".zip"], [])
        self.assertFalse(any(p.suffix.lower() in (".json", ".md", ".log") for p in self.ws.output.iterdir()))

    def test_no_answer_keeps_work_files_but_books_still_in_output(self) -> None:
        proc = self.ws.run_cli("split", str(self.src), input_text="n\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("已保留工作过程产生的文件", proc.stdout)
        self.assertEqual(len(list(self.ws.output.glob("*.epub"))), 2)
        task = self.ws.latest_task()
        self.assertTrue((task / "reports" / "report.md").is_file())
        self.assertTrue((task / "metadata").is_dir())
        self.assertTrue((task / "covers").is_dir())
        self.assertFalse((task / "ZIP").exists())

    def test_cleanup_flag_with_json_keeps_stdout_pure_and_removes_work(self) -> None:
        proc = self.ws.run_cli("split", str(self.src), "--cleanup", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        manifest = json.loads(proc.stdout)
        self.assertEqual(manifest["status"], "completed")
        self.assertEqual(len(list(self.ws.output.glob("*.epub"))), 2)
        self.assertEqual(self.ws.task_dirs(), [])
        self.assertEqual(list(self.ws.reports.iterdir()), [])
        self.assertEqual(list(self.ws.logs.iterdir()), [])

    def test_keep_work_flag_skips_prompt(self) -> None:
        proc = self.ws.run_cli("split", str(self.src), "--keep-work")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("是否删除工作过程产生的其他文件", proc.stdout)
        self.assertEqual(len(self.ws.task_dirs()), 1)
        self.assertTrue((self.ws.task_dirs()[0] / "task.json").is_file())


if __name__ == "__main__":
    unittest.main()
