"""Image-only comic omnibus tests: prefixed TOC volume series, no text body."""

from __future__ import annotations

import hashlib
import unittest
import zipfile
from pathlib import Path

from core.epub_package import EpubPackage
from engines.epub import read_epub_content
from tests.helpers import build_image_only_volume_collection_epub
from tests.testutil import Workspace, read_manifest, read_report


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ImageOnlyComicVolumeSeriesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("image_only_comics")
        self.addCleanup(self.ws.cleanup)
        self.pages = 6
        self.volumes = 3
        self.src = build_image_only_volume_collection_epub(
            self.ws.input / "comics_volumes.epub", volumes=self.volumes, pages_per_volume=self.pages
        )
        pkg = EpubPackage(self.src)
        try:
            self.coll_cover = pkg.read_bytes(pkg.cover_zip_path)
        finally:
            pkg.close()

    def test_prefixed_chinese_volume_series_splits_without_collection_leaks(self) -> None:
        proc = self.ws.run_cli("split", str(self.src), input_text="n\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        manifest = read_manifest(task)
        report = read_report(task)
        self.assertEqual(report["task_status"], "completed_with_warnings")
        self.assertEqual(len(report["items"]), self.volumes)
        self.assertIn("卷册系列", (task / "reports" / "report.md").read_text(encoding="utf-8"))
        self.assertEqual(manifest["plan"]["mode"], "multi")
        self.assertEqual(len(manifest["plan"]["spans"]), self.volumes)
        self.assertEqual(manifest["plan"]["preamble_units"], [0])

        books = sorted(self.ws.output.glob("*.epub"))
        self.assertEqual(len(books), self.volumes)
        self.assertEqual(list(self.ws.output.rglob("*.zip")), [])
        self.assertFalse((task / "ZIP").exists())

        coll_hash = sha_bytes(self.coll_cover)
        forbidden_meta = [
            "第1部：卷1~卷3", "合集作者", "合集出版社", "合集简介不得泄漏", "合集版权不得泄漏",
            "urn:uuid:image-only-collection-0001", "collection_cover.png",
        ]
        cover_hashes = []
        for vi, out in enumerate(books, 1):
            with zipfile.ZipFile(out) as zf:
                for name in zf.namelist():
                    data = zf.read(name)
                    self.assertNotEqual(sha_bytes(data), coll_hash, f"collection cover leaked: {out.name}:{name}")
                    if name.endswith((".opf", ".xhtml", ".html", ".ncx", ".xml")):
                        text = data.decode("utf-8", "ignore")
                        for token in forbidden_meta:
                            self.assertNotIn(token, text, f"collection metadata leaked {token!r} in {out.name}:{name}")
            pkg = EpubPackage(out)
            try:
                self.assertEqual(pkg.metadata.title, f"名侦探柯南 卷{vi}")
                self.assertEqual(pkg.metadata.authors, [])
                self.assertEqual(pkg.metadata.publisher, "")
                self.assertEqual(pkg.metadata.comments, "")
                self.assertEqual(pkg.metadata.rights, "")
                self.assertEqual(pkg.metadata.tags, [])
                self.assertTrue(pkg.cover_zip_path)
                cdata = pkg.read_bytes(pkg.cover_zip_path)
                self.assertNotEqual(sha_bytes(cdata), coll_hash)
                cover_hashes.append(sha_bytes(cdata))
            finally:
                pkg.close()
            content = read_epub_content(out)
            self.assertEqual(len(set(content["image_refs_present"])), self.pages)
            self.assertNotIn("collection_cover.png", " ".join(content["image_refs_present"]))
            self.assertFalse(content["image_refs_missing"])
        self.assertEqual(len(set(cover_hashes)), self.volumes, "each volume should get its own distinct cover")
        for it in report["items"]:
            self.assertIn(it["final_status"], ("done", "warning"), it.get("error"))
            self.assertEqual(it["cover_status"], "extracted_from_section")
            self.assertEqual(it["content_integrity"]["coverage"], 1.0)
            names = [c["name"] for c in it["validation"]["checks"] if c["status"] == "FAIL"]
            self.assertEqual(names, [], f"{it['output_filename']} has FAIL checks: {names}")


if __name__ == "__main__":
    unittest.main()
