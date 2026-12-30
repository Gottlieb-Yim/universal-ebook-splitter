"""Multi-format input/output, Calibre conversion, batch, validate and resume CLI tests."""

from __future__ import annotations

import hashlib
import json
import shutil
import unittest
from pathlib import Path

from core import calibre
from tests.helpers import build_fixture_epub, build_fixture_html, build_fixture_pdf, build_fixture_txt, default_books
from tests.testutil import Workspace, read_manifest, read_report


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def calibre_ready() -> bool:
    return bool(calibre.environment_report().get("calibre", {}).get("installed"))


class EnvironmentCliTests(unittest.TestCase):
    def test_env_json_and_help(self) -> None:
        ws = Workspace("env")
        self.addCleanup(ws.cleanup)
        proc = ws.run_cli("env", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        info = json.loads(proc.stdout)
        for key in ("platform", "python_version", "project_root", "calibre", "calibre_python", "permissions"):
            self.assertIn(key, info)
        self.assertIn("tools", info["calibre"])
        # --help must not need a config file
        h = ws.run_cli("--help", config=False)
        self.assertEqual(h.returncode, 0, h.stderr)
        for cmd in ("analyze", "split", "batch", "validate", "resume", "env"):
            self.assertIn(cmd, h.stdout)
        h2 = ws.run_cli("split", "--help", config=False)
        self.assertEqual(h2.returncode, 0)
        self.assertIn("--format", h2.stdout)
        self.assertIn("--review-file", h2.stdout)


@unittest.skipUnless(calibre_ready(), "Calibre is not installed in this environment")
class OutputFormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("outfmt")
        self.addCleanup(self.ws.cleanup)
        self.src = build_fixture_epub(self.ws.input / "lone.epub", default_books(1), single=True)

    def test_supported_targets_are_converted_and_revalidated(self) -> None:
        for target in ("azw3", "mobi", "docx", "txt"):
            with self.subTest(target=target):
                proc = self.ws.run_cli("split", str(self.src), "--format", target)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                task = self.ws.latest_task()
                r = read_report(task)
                self.assertEqual(len(r["items"]), 1)
                item = r["items"][0]
                self.assertIn(item["final_status"], ("done", "warning"), (target, item.get("error")))
                self.assertEqual(item["output_format"], target)
                out = self.ws.output / item["output_filename"]
                self.assertTrue(out.is_file(), out)
                self.assertTrue(out.name.endswith("." + target))
                val = item["validation"]
                self.assertIn(val["overall"], ("PASS", "WARNING"), (target, val))
                self.assertGreaterEqual(val["stats"]["coverage"], 0.95, target)
                # non-EPUB outputs are verified by converting back through Calibre
                self.assertTrue(any(c["name"] == "可正常打开" and c["status"] == "PASS" for c in val["checks"]))
                self.assertEqual(list(self.ws.output.rglob("*.zip")), [])
                self.assertFalse((task / "ZIP").exists())
                names = {c["name"]: c["status"] for c in val["checks"]}
                if target == "txt":
                    self.assertEqual(names["封面"], "WARNING")  # TXT cannot carry a cover; reported honestly
                elif target in ("azw3", "mobi"):
                    self.assertEqual(names["封面"], "PASS", target)
                else:
                    # DOCX cover round-trip through Calibre is best-effort; a missing
                    # read-back cover must be reported as WARNING, never silently PASS
                    self.assertIn(names["封面"], ("PASS", "WARNING"), target)

    def test_unsupported_output_format_is_rejected_before_task_creation(self) -> None:
        before = self.ws.task_dirs()
        proc = self.ws.run_cli("split", str(self.src), "--format", "azw")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("UNSUPPORTED_OUTPUT_FORMAT", proc.stdout + proc.stderr)
        self.assertIn("azw3", proc.stdout + proc.stderr)
        self.assertEqual(self.ws.task_dirs(), before, "no task directory for an invalid request")
        proc2 = self.ws.run_cli("split", str(self.src), "--format", "rtf")
        self.assertEqual(proc2.returncode, 1)
        self.assertEqual(self.ws.task_dirs(), before)

    def test_pdf_target_either_validates_or_fails_cleanly(self) -> None:
        # On some Calibre/Qt builds PDF output is unavailable (documented limitation).
        # Whatever happens must be reported honestly: never a broken file presented as delivered.
        self.ws.set_config({"formats": {"calibre_timeout_seconds": 30}})
        proc = self.ws.run_cli("split", str(self.src), "--format", "pdf")
        task = self.ws.latest_task()
        r = read_report(task)
        item = r["items"][0]
        if proc.returncode == 0:
            self.assertIn(item["final_status"], ("done", "warning"))
            out = self.ws.output / item["output_filename"]
            self.assertTrue(out.is_file() and out.stat().st_size > 0)
            self.assertIn(item["validation"]["overall"], ("PASS", "WARNING"))
        else:
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertEqual(item["final_status"], "failed")
            self.assertIn("格式转换失败", item.get("error", ""))
            self.assertEqual(list(self.ws.output.glob("*.pdf")), [])
            self.assertFalse((task / "ZIP").exists())


@unittest.skipUnless(calibre_ready(), "Calibre is not installed in this environment")
class InputFormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("infmt")
        self.addCleanup(self.ws.cleanup)

    def _assert_split(self, src: Path, expected_books: int = 2, require_titles: bool = False) -> None:
        proc = self.ws.run_cli("split", str(src))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = self.ws.latest_task()
        r = read_report(task)
        self.assertEqual(len(r["items"]), expected_books, src.name)
        delivered = [i for i in r["items"] if i["final_status"] in ("done", "warning")]
        self.assertEqual(len(delivered), expected_books, (src.name, [i.get("error") for i in r["items"]]))
        for it in delivered:
            self.assertGreaterEqual(it["validation"]["stats"]["coverage"], 0.95, (src.name, it["title"]))
            self.assertIn(it["validation"]["overall"], ("PASS", "WARNING"), src.name)
            self.assertTrue((self.ws.output / it["output_filename"]).is_file())
        if require_titles:
            self.assertEqual([i["title"] for i in r["items"]], [b["title"] for b in default_books(2)][:expected_books])
        self.assertEqual(len(r["items"]), len(set(i["output_filename"] for i in r["items"])))

    def test_txt_input(self) -> None:
        src = build_fixture_txt(self.ws.input / "omnibus.txt", default_books(2))
        self._assert_split(src, 2)

    def test_html_input(self) -> None:
        src = build_fixture_html(self.ws.input / "omnibus.html", default_books(2))
        self._assert_split(src, 2)

    def test_pdf_input(self) -> None:
        src = build_fixture_pdf(self.ws.input / "collection.pdf", default_books(2))
        self._assert_split(src, 2)

    def test_azw3_mobi_azw_docx_inputs(self) -> None:
        base = build_fixture_epub(self.ws.input / "source.epub", default_books(2))
        gen = self.ws.root / "generated"
        gen.mkdir()
        made = {}
        for fmt in ("azw3", "mobi", "docx"):
            dest = gen / f"collection.{fmt}"
            calibre.convert_ebook(base, dest, fmt, timeout=180, log_path=self.ws.logs / "fixture_convert.log")
            self.assertTrue(dest.is_file() and dest.stat().st_size > 0, fmt)
            made[fmt] = dest
        # Legacy AZW is a MOBI container; reuse the MOBI bytes under the .azw extension.
        azw = gen / "collection.azw"
        shutil.copyfile(made["mobi"], azw)
        for name, src in (("azw3", made["azw3"]), ("mobi", made["mobi"]), ("azw", azw), ("docx", made["docx"])):
            with self.subTest(fmt=name):
                self._assert_split(src, 2, require_titles=(name == "azw3"))
        # AZW defaults to AZW3 output and records the mapping note
        tasks = self.ws.task_dirs()
        self.assertGreaterEqual(len(tasks), 4)
        manifests = [read_manifest(t) for t in tasks]
        azw_manifest = next(m for m in manifests if m["source"]["input"].lower().endswith(".azw"))
        self.assertEqual(azw_manifest["options"]["target_format"], "azw3")
        self.assertTrue(any("AZW" in n for n in azw_manifest["options"].get("target_notes", [])))
        for it in read_report(tasks[-1])["items"]:
            self.assertEqual((self.ws.output / it["output_filename"]).suffix, ".epub")


class BatchValidateResumeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("batch")
        self.addCleanup(self.ws.cleanup)

    def test_batch_skips_unsupported_and_duplicate_sources(self) -> None:
        build_fixture_epub(self.ws.input / "single.epub", default_books(1), single=True)
        shutil.copyfile(self.ws.input / "single.epub", self.ws.input / "single_copy.epub")
        build_fixture_epub(self.ws.input / "two.epub", default_books(2))
        (self.ws.input / "notes.fb2").write_text("<FictionBook/>", encoding="utf-8")
        (self.ws.input / "readme.md").write_text("not a book", encoding="utf-8")
        proc = self.ws.run_cli("batch", str(self.ws.input))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("跳过重复源文件 1 个", proc.stdout)
        self.assertIn("跳过不支持的文件 2 个", proc.stdout)
        tasks = self.ws.task_dirs()
        self.assertEqual(len(tasks), 2, [t.name for t in tasks])
        statuses = []
        for t in tasks:
            r = read_report(t)
            statuses.append(r["task_status"])
            self.assertIn(r["task_status"], ("completed", "completed_with_warnings"))
            self.assertFalse((t / "ZIP").exists())
        self.assertEqual(list(self.ws.output.rglob("*.zip")), [])
        self.assertEqual(len(list(self.ws.output.glob("*.epub"))), 3)
        counts = sorted(len(read_report(t)["items"]) for t in tasks)
        self.assertEqual(counts, [1, 2])
        # input directory is untouched
        self.assertTrue((self.ws.input / "notes.fb2").is_file())

    def test_batch_no_dedup_processes_identical_files_twice(self) -> None:
        ws = Workspace("batch_nodedup")
        self.addCleanup(ws.cleanup)
        src = build_fixture_epub(ws.input / "a.epub", default_books(1), single=True)
        shutil.copyfile(src, ws.input / "b.epub")
        proc = ws.run_cli("batch", str(ws.input), "--no-dedup")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("跳过重复源文件", proc.stdout)
        self.assertEqual(len(ws.task_dirs()), 2)

    def test_validate_command_and_cross_file_duplicates(self) -> None:
        src = build_fixture_epub(self.ws.input / "lone.epub", default_books(1), single=True)
        sp = self.ws.run_cli("split", str(src))
        self.assertEqual(sp.returncode, 0, sp.stdout + sp.stderr)
        task = self.ws.latest_task()
        ok = self.ws.run_cli("validate", str(self.ws.output), "--json")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        payload = json.loads(ok.stdout)
        self.assertEqual(len(payload["results"]), 1)
        self.assertIn(payload["results"][0]["overall"], ("PASS", "WARNING"))
        # two identical copies in one validation run: the second must be flagged as duplicate
        dupdir = self.ws.root / "dups"
        dupdir.mkdir()
        book = next(self.ws.output.glob("*.epub"))
        shutil.copyfile(book, dupdir / "a.epub")
        shutil.copyfile(book, dupdir / "b.epub")
        dups = self.ws.run_cli("validate", str(dupdir), "--json")
        self.assertEqual(dups.returncode, 1, dups.stdout + dups.stderr)
        results = json.loads(dups.stdout)["results"]
        second_dup = [c for c in results[1]["checks"] if c["name"] == "重复书籍"]
        self.assertEqual(second_dup[0]["status"], "FAIL")
        self.assertIn("重复度", second_dup[0]["detail"])
        # a corrupt file fails validation and returns 1
        bad = self.ws.root / "bad"
        bad.mkdir()
        (bad / "broken.epub").write_bytes(b"not an epub")
        rb = self.ws.run_cli("validate", str(bad))
        self.assertEqual(rb.returncode, 1)
        self.assertIn("FAIL", rb.stdout)

    def test_resume_rebuilds_only_the_missing_output(self) -> None:
        src = build_fixture_epub(self.ws.input / "two.epub", default_books(2))
        p1 = self.ws.run_cli("split", str(src), "--json")
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        manifest = json.loads(p1.stdout)  # stdout is pure JSON; progress goes to stderr
        self.assertEqual(manifest["status"], "completed")
        task = self.ws.latest_task()
        first = self.ws.output / manifest["items"][0]["output_filename"]
        second = self.ws.output / manifest["items"][1]["output_filename"]
        h1, m1 = sha(first), first.stat().st_mtime_ns
        second.unlink()
        p2 = self.ws.run_cli("resume", str(task))
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertIn("跳过重复处理", p2.stdout)
        self.assertIn("处理第 2/2 本", p2.stdout)
        self.assertEqual(sha(first), h1)
        self.assertEqual(first.stat().st_mtime_ns, m1, "intact output must not be rewritten")
        self.assertTrue(second.is_file())
        r = read_report(task)
        self.assertEqual(r["task_status"], "completed")
        self.assertTrue(all(i["final_status"] == "done" for i in r["items"]))
        self.assertEqual([p.name for p in self.ws.output.glob("*.epub")], sorted([first.name, second.name]))

    def test_resume_rejects_changed_source_file(self) -> None:
        src = build_fixture_epub(self.ws.input / "lone.epub", default_books(1), single=True)
        p1 = self.ws.run_cli("split", str(src))
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        task = self.ws.latest_task()
        before = read_manifest(task)
        with src.open("ab") as fh:
            fh.write(b"\n<!-- changed after split -->\n")
        p2 = self.ws.run_cli("resume", str(task))
        self.assertEqual(p2.returncode, 1, p2.stdout + p2.stderr)
        self.assertIn("源文件内容已变化", p2.stdout + p2.stderr)
        self.assertEqual(read_manifest(task)["status"], before["status"])
        self.assertEqual(read_manifest(task)["source"]["sha256"], before["source"]["sha256"])

    def test_custom_config_is_deep_merged(self) -> None:
        ws = Workspace("cfgmerge", {"validation": {"coverage_pass": 0.99}, "detection": {"min_words_per_book": 120}})
        self.addCleanup(ws.cleanup)
        from core.config import load_config
        cfg = load_config(str(ws.config_path))
        self.assertEqual(cfg["validation"]["coverage_pass"], 0.99)
        self.assertEqual(cfg["validation"]["coverage_warn"], 0.9)  # untouched default survives
        self.assertEqual(cfg["detection"]["min_words_per_book"], 120)
        self.assertEqual(cfg["detection"]["auto_confirm_threshold"], 0.75)
        self.assertTrue(cfg["formats"]["supported_inputs"])


if __name__ == "__main__":
    unittest.main()
