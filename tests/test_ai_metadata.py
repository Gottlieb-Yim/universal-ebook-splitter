"""AI provider abstraction, boundary cross-validation, metadata enrichment tests.

No test performs real network calls: HTTP layers are replaced with local fakes.
Therefore real vendor APIs and real Open Library / Google Books responses are
NOT covered here (documented as unverified in the test report).
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from ai import (
    AIBoundaryProposal,
    AIProvider,
    AIProviderError,
    NullProvider,
    build_boundary_request,
    create_provider,
    parse_boundary_response,
    redact_secrets,
    review_boundaries_with_ai,
)
from ai.providers import AnthropicProvider, CustomProvider, GeminiProvider, OpenAICompatibleProvider
from core.config import load_config
from core.enrichment import EnrichmentService, _clean_date
from core.models import BookMetadata
from core.metadata import MetadataManager
from engines.detector import BookDetector
from engines.epub import EpubEngine
from tests.helpers import build_fixture_epub, default_books, isbn13, make_png
from tests.testutil import Workspace


class FakeProvider(AIProvider):
    name = "fake"
    model = "fake-model"

    def __init__(self, reply: str = "", error: Exception | None = None):
        super().__init__({})
        self.reply = reply
        self.error = error
        self.calls = []

    def is_available(self) -> bool:
        return True

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        if self.error:
            raise self.error
        return self.reply


def fake_response(text: str) -> dict:
    return {"books": [{"start_unit": 0, "title": "T", "author": "A", "confidence": 0.9}], "notes": text}


class AIProviderTests(unittest.TestCase):
    def test_parse_boundary_response_variants(self) -> None:
        plain = json.dumps({"books": [
            {"start_unit": 0, "title": "One", "author": "A", "confidence": 0.9},
            {"unit_index": 3, "title_hint": "Two", "author_hint": "B", "confidence": 1.7},
            {"start_unit": 3, "title": "duplicate idx"},
            {"start_unit": 99, "title": "out of range"},
            {"start_unit": "abc"},
            "not a dict",
        ]})
        props = parse_boundary_response(plain, 6)
        self.assertEqual([p.unit_index for p in props], [0, 3])
        self.assertEqual(props[0].title_hint, "One")
        self.assertEqual(props[1].author_hint, "B")
        self.assertLessEqual(props[1].confidence, 1.0)
        # fenced markdown
        fenced = "Sure, here is my analysis:\n```json\n" + plain + "\n```\nHope it helps!"
        self.assertEqual([p.unit_index for p in parse_boundary_response(fenced, 6)], [0, 3])
        # prose-wrapped JSON
        wrapped = "Analysis first.\n" + plain + "\nThat is all."
        self.assertEqual([p.unit_index for p in parse_boundary_response(wrapped, 6)], [0, 3])
        # alternative top-level keys
        alt = json.dumps({"boundaries": [{"unit_index": 1, "confidence": 0.8}]})
        self.assertEqual([p.unit_index for p in parse_boundary_response(alt, 6)], [1])
        # errors
        for bad in ("", "   ", "no json here", "```json\n{bad}\n```", json.dumps({"result": []}), json.dumps([1, 2])):
            with self.assertRaises(AIProviderError, msg=bad):
                parse_boundary_response(bad, 6)

    def test_provider_factory_and_availability(self) -> None:
        cfg = load_config()
        cfg["ai"].update({"enabled": False, "provider": "none"})
        self.assertIsInstance(create_provider(cfg), NullProvider)
        cfg["ai"].update({"enabled": True, "provider": "none"})
        self.assertIsInstance(create_provider(cfg), NullProvider)
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in ("EBS_AI_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY",
                         "GEMINI_API_KEY", "GOOGLE_API_KEY"):
                os.environ.pop(name, None)
            for prov_name, cls in (("openai", OpenAICompatibleProvider), ("deepseek", OpenAICompatibleProvider),
                                   ("custom", CustomProvider), ("anthropic", AnthropicProvider),
                                   ("gemini", GeminiProvider)):
                c = load_config()
                c["ai"].update({"enabled": True, "provider": prov_name, "model": "", "base_url": ""})
                prov = create_provider(c)
                self.assertIsInstance(prov, cls, prov_name)
                self.assertFalse(prov.is_available(), f"{prov_name} must be unavailable without API key")
            os.environ["DEEPSEEK_API_KEY"] = "sk-test-deepseek"
            c = load_config()
            c["ai"].update({"enabled": True, "provider": "deepseek", "model": "", "base_url": ""})
            prov = create_provider(c)
            self.assertTrue(prov.is_available())
            self.assertEqual(prov.model, "deepseek-chat")
            self.assertEqual(prov.base_url, "https://api.deepseek.com/v1")
            # explicit provider argument overrides a disabled config
            self.assertTrue(create_provider(c, "openai").name == "openai")

    def test_http_providers_request_shapes_and_parsing(self) -> None:
        captured = []

        def fake_post(url, headers, payload, timeout):
            captured.append((url, headers, payload, timeout))
            if "anthropic" in url:
                return {"content": [{"type": "text", "text": "anthropic-ok"}]}
            if "generativelanguage" in url:
                return {"candidates": [{"content": {"parts": [{"text": "gemini-ok"}]}}]}
            return {"choices": [{"message": {"content": "openai-ok"}}]}

        with mock.patch.dict(os.environ, {"EBS_AI_API_KEY": "sk-shared-key"}), \
                mock.patch("ai.providers._post_json", side_effect=fake_post):
            c = load_config()
            c["ai"].update({"enabled": True, "model": "", "base_url": "", "timeout_seconds": 12})
            for name in ("openai", "deepseek", "custom", "anthropic", "gemini"):
                cfg = json.loads(json.dumps(c))
                cfg["ai"]["provider"] = name
                if name == "custom":
                    cfg["ai"]["model"] = "custom-model"
                    with mock.patch.dict(os.environ, {"EBS_AI_BASE_URL": "http://localhost:8000/v1"}):
                        prov = create_provider(cfg)
                        self.assertTrue(prov.is_available())
                        self.assertEqual(prov.complete("sys", "user"), "openai-ok")
                else:
                    prov = create_provider(cfg)
                    self.assertTrue(prov.is_available(), name)
                    text = prov.complete("sys", "user")
                    self.assertIn("-ok", text)
        self.assertEqual(len(captured), 5)
        by_url = {u: (h, p, t) for u, h, p, t in captured}
        oa = next(v for u, v in by_url.items() if u.startswith("https://api.deepseek.com/v1/chat/completions"))
        self.assertEqual(oa[0]["Authorization"], "Bearer sk-shared-key")
        self.assertEqual(oa[1]["model"], "deepseek-chat")
        self.assertEqual(oa[1]["messages"][0]["role"], "system")
        self.assertEqual(oa[2], 12)
        ant = next(v for u, v in by_url.items() if "anthropic" in u)
        self.assertEqual(ant[0]["x-api-key"], "sk-shared-key")
        self.assertIn("anthropic-version", ant[0])
        self.assertEqual(ant[1]["system"], "sys")
        gem = next(v for u, v in by_url.items() if "generativelanguage" in u)
        self.assertIn("key=sk-shared-key", next(u for u in by_url if "generativelanguage" in u))
        self.assertEqual(gem[1]["systemInstruction"]["parts"][0]["text"], "sys")
        self.assertEqual(gem[1]["contents"][0]["parts"][0]["text"], "user")

    def test_http_error_is_wrapped_as_provider_error(self) -> None:
        with mock.patch.dict(os.environ, {"EBS_AI_API_KEY": "sk-x"}):
            c = load_config()
            c["ai"].update({"enabled": True, "provider": "openai", "model": "m", "base_url": "http://127.0.0.1:9/v1"})
            prov = create_provider(c)
            with self.assertRaises(AIProviderError) as ctx:
                prov.complete("s", "u")
            self.assertTrue("Request failed" in str(ctx.exception) or "HTTP" in str(ctx.exception))

    def test_redact_secrets_and_null_provider(self) -> None:
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-super-secret-value", "DEEPSEEK_API_KEY": "dsk-secret-2"}):
            self.assertEqual(redact_secrets("error with sk-super-secret-value and dsk-secret-2"), "error with *** and ***")
        null = NullProvider()
        self.assertFalse(null.is_available())
        with self.assertRaises(AIProviderError):
            null.complete("a", "b")
        res = null.analyze_boundaries({"unit_count": 0})
        self.assertTrue(res.error)
        self.assertEqual(res.proposals, [])

    def test_analyze_boundaries_uses_prompt_templates(self) -> None:
        provider = FakeProvider(reply='```json\n{"books": [{"start_unit": 2, "title": "B", "confidence": 0.8}]}\n```')
        res = provider.analyze_boundaries({"unit_count": 5, "units": []})
        self.assertEqual([p.unit_index for p in res.proposals], [2])
        self.assertIn('"unit_count": 5', provider.calls[0][1])
        self.assertTrue(len(provider.calls[0][0]) > 50, "system prompt must be loaded from ai/prompts")
        bad = FakeProvider(reply="I cannot help with that.")
        res2 = bad.analyze_boundaries({"unit_count": 5})
        self.assertEqual(res2.proposals, [])
        self.assertIn("not valid JSON", res2.error)
        boom = FakeProvider(error=AIProviderError("network down"))
        res3 = boom.analyze_boundaries({"unit_count": 5})
        self.assertIn("network down", res3.error)


class AIDetectionIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace("ai_detect")
        self.addCleanup(self.ws.cleanup)
        self.cfg = load_config()
        self.engine = EpubEngine(self.cfg)

    def _load(self, books=None, **kw):
        path = build_fixture_epub(self.ws.input / "in.epub", books or default_books(2), **kw)
        src = self.engine.load(path)
        self.addCleanup(lambda: self.engine.close(src))
        return src

    def test_build_request_is_bounded(self) -> None:
        src = self._load()
        det = BookDetector(self.cfg).detect(src.units, src.toc)
        req = build_boundary_request(src, det, self.cfg)
        self.assertEqual(req["unit_count"], len(src.units))
        self.assertEqual(req["source_format"], "epub")
        self.assertEqual(len(req["units"]), len(src.units))
        self.assertLessEqual(sum(len(u["excerpt"]) for u in req["units"]), 7000 + 600 * len(src.units))
        for key in ("index", "title", "words", "headings", "toc_labels", "heuristic_score", "heuristic_signals", "excerpt"):
            self.assertIn(key, req["units"][0])
        self.assertTrue(req["candidates"])

    def test_ai_confirmation_of_local_boundaries(self) -> None:
        src = self._load()
        det = BookDetector(self.cfg).detect(src.units, src.toc)
        self.assertFalse(det.requires_review)
        local_idx = sorted(c.unit_index for c in det.candidates if c.strong and c.score >= 3.0)
        self.assertEqual(len(local_idx), 2)
        reply = json.dumps({"books": [{"start_unit": i, "title": f"AI Book {k + 1}", "confidence": 0.93}
                                      for k, i in enumerate(local_idx)]})
        res = review_boundaries_with_ai(src, det, self.cfg, provider=FakeProvider(reply=reply))
        self.assertTrue(res.ai_used)
        self.assertFalse(res.requires_review)
        self.assertEqual(res.mode, "multi")
        self.assertEqual(len(res.spans), 2)
        confirmed = [c for c in res.candidates if "ai-confirmed" in c.signals]
        self.assertEqual(len(confirmed), 2)
        self.assertTrue(all("ai-boundary" not in c.signals for c in res.candidates))
        self.assertFalse(any("不一致" in w for w in res.warnings))

    def test_ai_disagreement_forces_review(self) -> None:
        src = self._load()
        det = BookDetector(self.cfg).detect(src.units, src.toc)
        # AI confirms only the first boundary -> incomplete compared to local set
        reply = json.dumps({"books": [{"start_unit": 0, "title": "Only First", "confidence": 0.9}]})
        res = review_boundaries_with_ai(src, det, self.cfg, provider=FakeProvider(reply=reply))
        self.assertTrue(res.requires_review)
        self.assertTrue(any("不一致" in w for w in res.warnings))
        # AI proposing extra boundaries without local support must not force a split
        reply2 = json.dumps({"books": [{"start_unit": 1, "title": "X", "confidence": 0.95},
                                       {"start_unit": 2, "title": "Y", "confidence": 0.95}]})
        res2 = review_boundaries_with_ai(src, det, self.cfg, provider=FakeProvider(reply=reply2))
        self.assertTrue(res2.requires_review)
        self.assertTrue(any("不一致" in w for w in res2.warnings))

    def test_ai_cannot_force_split_of_single_book_or_ambiguous_collection(self) -> None:
        # 1) plain single book: AI proposing [0, 2] must not create a multi-book split
        src_single = self._load(default_books(1), single=True)
        det_single = BookDetector(self.cfg).detect(src_single.units, src_single.toc)
        self.assertEqual(det_single.mode, "single")
        reply = json.dumps({"books": [{"start_unit": 0, "title": "A", "confidence": 0.99},
                                      {"start_unit": 1, "title": "B", "confidence": 0.99}]})
        res = review_boundaries_with_ai(src_single, det_single, self.cfg, provider=FakeProvider(reply=reply))
        self.assertEqual(res.mode, "uncertain")
        self.assertTrue(res.requires_review)
        # 2) ambiguous collection: AI adding unit 0 is not backed by local strong signals
        books = default_books(2)
        books[0]["copyright"] = False
        src_amb = self._load(books)
        det_amb = BookDetector(self.cfg).detect(src_amb.units, src_amb.toc)
        self.assertTrue(det_amb.requires_review)
        reply2 = json.dumps({"books": [{"start_unit": 0, "title": "The Example Book 1", "confidence": 0.95},
                                       {"start_unit": 3, "title": "The Example Book 2", "confidence": 0.95}]})
        res2 = review_boundaries_with_ai(src_amb, det_amb, self.cfg, provider=FakeProvider(reply=reply2))
        self.assertTrue(res2.requires_review, "AI alone must not turn a weak boundary into an automatic split")
        cand0 = next(c for c in res2.candidates if c.unit_index == 0)
        self.assertIn("ai-boundary", cand0.signals)
        self.assertFalse(cand0.strong)

    def test_ai_failures_degrade_to_local_engine(self) -> None:
        src = self._load()
        det = BookDetector(self.cfg).detect(src.units, src.toc)
        baseline = [(s.start_unit, s.end_unit) for s in det.spans]
        # provider raises
        res = review_boundaries_with_ai(src, det, self.cfg, provider=FakeProvider(error=RuntimeError("boom")))
        self.assertTrue(res.ai_used)
        self.assertFalse(res.requires_review)
        self.assertEqual([(s.start_unit, s.end_unit) for s in res.spans], baseline)
        self.assertTrue(any("降级" in w for w in res.warnings))
        # provider returns garbage
        det2 = BookDetector(self.cfg).detect(src.units, src.toc)
        res2 = review_boundaries_with_ai(src, det2, self.cfg, provider=FakeProvider(reply="not json at all"))
        self.assertEqual(len(res2.spans), 2)
        self.assertTrue(any("降级" in w for w in res2.warnings))
        # enabled but no key configured
        det3 = BookDetector(self.cfg).detect(src.units, src.toc)
        cfg_no_key = load_config()
        cfg_no_key["ai"].update({"enabled": True, "provider": "openai", "model": "gpt-4o-mini", "base_url": ""})
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in ("EBS_AI_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY"):
                os.environ.pop(k, None)
            res3 = review_boundaries_with_ai(src, det3, cfg_no_key)
        self.assertEqual([(s.start_unit, s.end_unit) for s in res3.spans], baseline)
        self.assertTrue(any("未配置" in w for w in res3.warnings))
        # AI disabled entirely: result object is returned untouched
        det4 = BookDetector(self.cfg).detect(src.units, src.toc)
        cfg_off = load_config()
        cfg_off["ai"].update({"enabled": False, "provider": "none"})
        res4 = review_boundaries_with_ai(src, det4, cfg_off)
        self.assertFalse(res4.ai_used)

    def test_container_carries_no_guessed_vendor_logic(self) -> None:
        # core detection must not depend on AI at all
        src = self._load()
        det = BookDetector(self.cfg).detect(src.units, src.toc)
        self.assertEqual(len(det.spans), 2)
        self.assertFalse(det.ai_used)


class AIKeySafetyCliTests(unittest.TestCase):
    def test_failed_ai_call_degrades_and_never_leaks_key(self) -> None:
        ws = Workspace("ai_key", {"ai": {
            "enabled": True, "provider": "deepseek", "model": "deepseek-chat",
            "base_url": "http://127.0.0.1:9/v1", "timeout_seconds": 5,
        }})
        self.addCleanup(ws.cleanup)
        secret = "sk-ebs-super-secret-0123456789"
        src = build_fixture_epub(ws.input / "lone.epub", default_books(1), single=True)
        proc = ws.run_cli("split", str(src), env_extra={"EBS_AI_API_KEY": secret}, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        task = ws.latest_task()
        manifest = json.loads((task / "task.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "completed")
        self.assertTrue(any("AI" in w for w in manifest.get("warnings", [])), manifest.get("warnings"))
        self.assertEqual(len(manifest["items"]), 1)
        # the secret must not appear anywhere: stdout, logs, manifest or reports
        texts = [proc.stdout, proc.stderr]
        for base in (task, ws.logs, ws.reports):
            for p in base.rglob("*"):
                if p.is_file() and p.suffix.lower() in (".log", ".json", ".md", ".txt"):
                    texts.append(p.read_text(encoding="utf-8", errors="replace"))
        for t in texts:
            self.assertNotIn(secret, t)
        self.assertIn("降级", proc.stdout + proc.stderr + json.dumps(manifest, ensure_ascii=False))


class EnrichmentTests(unittest.TestCase):
    ISBN = "9780000000019"

    def setUp(self) -> None:
        self.requests = []
        self.png = make_png(40, 60, (9, 80, 200), noise=True)

    def _cfg(self, **meta):
        cfg = load_config()
        cfg["metadata"].update({"online_lookup": True, "cover_lookup": True, "timeout_seconds": 2})
        cfg["metadata"].update(meta)
        return cfg

    def _service(self, routes, cfg=None):
        def http_get(url, headers, timeout):
            self.requests.append((url, headers, timeout))
            for needle, response in routes:
                if needle in url:
                    return response
            return (404, "", b"")
        return EnrichmentService(cfg or self._cfg(), http_get=http_get)

    @staticmethod
    def ol_payload(isbn, **over):
        rec = {
            "title": "Enriched Title", "authors": [{"name": "Enriched Author"}],
            "publishers": [{"name": "Enriched Press"}], "publish_date": "2011-05-01",
            "subjects": [{"name": "Fiction"}, {"name": "Adventure"}], "notes": "A note.",
        }
        rec.update(over)
        return 200, "application/json", json.dumps({f"ISBN:{isbn}": rec}).encode("utf-8")

    @staticmethod
    def gb_payload(isbn, **over):
        vi = {
            "title": "Google Title", "authors": ["Google Author"], "publisher": "Google Press",
            "publishedDate": "2012-03-04", "categories": ["Poetry"], "description": "Google description",
            "industryIdentifiers": [{"type": "ISBN_13", "identifier": isbn}],
        }
        vi.update(over)
        return 200, "application/json", json.dumps({"items": [{"volumeInfo": vi}]}).encode("utf-8")

    def test_disabled_by_default(self) -> None:
        cfg = load_config()
        self.assertFalse(cfg["metadata"]["online_lookup"])
        svc = EnrichmentService(cfg, http_get=lambda *a: self.fail("no network call when disabled"))
        self.assertIsNone(svc.lookup(self.ISBN))
        self.assertIsNone(svc.fetch_cover(self.ISBN))
        self.assertEqual(self.requests, [])

    def test_openlibrary_lookup_and_fill_only_merge(self) -> None:
        svc = self._service([("openlibrary.org/api/books", self.ol_payload(self.ISBN))])
        record = svc.lookup(self.ISBN)
        self.assertEqual(record["source"], "openlibrary")
        self.assertEqual(record["published_date"], "2011-05-01")
        self.assertEqual(record["authors"], ["Enriched Author"])
        self.assertEqual(record["tags"], ["Fiction", "Adventure"])
        self.assertIn(f"ISBN:{self.ISBN}", self.requests[0][0])
        self.assertIn("User-Agent", self.requests[0][1])
        # placeholder title is filled and provenance recorded
        meta = BookMetadata(title="待确认书名 01", isbn=self.ISBN)
        svc.apply(meta, record)
        self.assertEqual(meta.title, "Enriched Title")
        self.assertEqual(meta.field_sources["title"], "openlibrary")
        self.assertEqual(meta.authors, ["Enriched Author"])
        self.assertEqual(meta.publisher, "Enriched Press")
        self.assertEqual(meta.comments, "A note.")
        self.assertEqual(meta.field_sources["tags"], "openlibrary")
        # existing local fields are never overwritten; conflicts are recorded for confirmation
        local = BookMetadata(title="A Completely Different Local Title", authors=["Local Author"],
                             publisher="Local Press", comments="Local note", isbn=self.ISBN)
        svc.apply(local, record)
        self.assertEqual(local.title, "A Completely Different Local Title")
        self.assertNotIn("title", local.field_sources)
        self.assertEqual(local.authors, ["Local Author"])
        self.assertEqual(local.publisher, "Local Press")
        self.assertEqual(local.comments, "Local note")
        self.assertTrue(any("title" in n and "不一致" in n for n in local.pending_confirmation))
        self.assertEqual(local.tags, ["Fiction", "Adventure"])
        # mismatch between record ISBN and local ISBN is rejected outright
        other = BookMetadata(title="X", isbn="9780000000026")
        svc.apply(other, record)
        self.assertEqual(other.authors, [])
        self.assertEqual(other.publisher, "")

    def test_googlebooks_fallback_and_isbn_guard(self) -> None:
        wrong = self.gb_payload("9780000000026", title="Wrong Book")
        right = self.gb_payload(self.ISBN)
        # first item belongs to another ISBN and must be skipped
        payload = {"items": [json.loads(wrong[2])["items"][0], json.loads(right[2])["items"][0]]}
        svc = self._service([("openlibrary.org/api/books", (404, "", b"")),
                             ("googleapis.com/books", (200, "application/json", json.dumps(payload).encode()))])
        record = svc.lookup(self.ISBN)
        self.assertEqual(record["source"], "googlebooks")
        self.assertEqual(record["title"], "Google Title")
        self.assertEqual(record["published_date"], "2012-03-04")
        self.assertEqual(record["publisher"], "Google Press")
        self.assertEqual(record["tags"], ["Poetry"])
        self.assertEqual(len(self.requests), 2, "openlibrary tried first, then google books")
        # a provider record whose ISBN differs from the query is discarded
        svc_bad = self._service([("openlibrary.org/api/books", self.ol_payload(self.ISBN, title="Misfiled"))])
        svc_bad._openlibrary = lambda isbn: {"source": "openlibrary", "isbn": "9780000000026", "title": "Misfiled"}
        self.assertIsNone(svc_bad.lookup(self.ISBN))
        self.assertTrue(any("不一致" in w for w in svc_bad.warnings))
        # invalid ISBN length is never sent
        self.assertIsNone(svc.lookup("12345"))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(_clean_date("2011-05-01T00:00:00Z"), "2011-05-01")
        self.assertEqual(_clean_date("2011"), "2011")

    def test_cover_fetch_validates_images_and_falls_back(self) -> None:
        routes = [
            ("covers.openlibrary.org", (200, "image/jpeg", self.png)),
        ]
        svc = self._service(routes)
        got = svc.fetch_cover(self.ISBN)
        self.assertEqual(got, (self.png, "png", "openlibrary_cover"))
        # tiny/broken bytes are rejected; Google Books image link is then used
        gb_img = make_png(80, 120, (1, 2, 3), noise=True)
        vol = self.gb_payload(self.ISBN, imageLinks={"thumbnail": "http://books.google.com/cover.png"})
        routes = [
            ("covers.openlibrary.org", (200, "image/jpeg", b"\xff\xd8\xff" + b"0" * 10)),
            ("googleapis.com/books", vol),
            ("books.google.com/cover.png", (200, "image/png", gb_img)),
        ]
        svc2 = self._service(routes)
        got2 = svc2.fetch_cover(self.ISBN)
        self.assertEqual(got2, (gb_img, "png", "googlebooks_cover"))
        # http:// image link was upgraded to https
        self.assertTrue(any(u.startswith("https://books.google.com/cover.png") for u, _, _ in self.requests))
        # cover disabled / not 13 digits -> no call
        cfg = self._cfg(cover_lookup=False)
        svc3 = self._service(routes, cfg=cfg)
        before = len(self.requests)
        self.assertIsNone(svc3.fetch_cover(self.ISBN))
        self.assertIsNone(svc3.fetch_cover("123"))
        self.assertEqual(len(self.requests), before)

    def test_metadata_manager_uses_enrichment_and_external_cover(self) -> None:
        ws = Workspace("enrich_mm")
        self.addCleanup(ws.cleanup)
        cfg = self._cfg()
        svc = self._service([
            ("openlibrary.org/api/books", self.ol_payload(self.ISBN)),
            ("covers.openlibrary.org", (200, "image/jpeg", self.png)),
        ], cfg=cfg)
        book = default_books(1)[0]
        book["cover"] = False
        path = build_fixture_epub(ws.input / "lone.epub", [book], single=True, collection_cover=False)
        engine = EpubEngine(cfg)
        src = engine.load(path)
        self.addCleanup(lambda: engine.close(src))
        det = BookDetector(cfg).detect(src.units, src.toc)
        mm = MetadataManager(cfg, enricher=svc)
        meta, cover, cover_status, warnings = mm.build(src, det.spans[0], 0, 1)
        # local title wins over the external one; a mismatch note is recorded
        self.assertEqual(meta.title, book["title"])
        self.assertTrue(any("title" in n and "不一致" in n for n in meta.pending_confirmation))
        self.assertEqual(meta.publisher, book["publisher"])
        # the fixture OPF already carries a comment: local metadata always wins over external data
        self.assertEqual(meta.comments, "A synthetic test fixture.")
        self.assertEqual(meta.field_sources["comments"], "source_metadata")
        self.assertEqual(meta.tags, ["Fiction", "Testing"])  # fixture tags kept, external tags ignored
        self.assertEqual(meta.field_sources["tags"], "source_metadata")
        self.assertEqual(cover_status, "external")
        self.assertEqual(meta.cover_status, "external")
        self.assertIn("openlibrary", meta.cover_source)
        self.assertEqual(cover, self.png)
        # with enrichment disabled the missing cover stays missing, never fabricated
        cfg_off = load_config()
        path2 = build_fixture_epub(ws.input / "lone2.epub", [book], single=True, collection_cover=False)
        src2 = engine.load(path2)
        self.addCleanup(lambda: engine.close(src2))
        det2 = BookDetector(cfg_off).detect(src2.units, src2.toc)
        meta2, cover2, status2, _ = MetadataManager(cfg_off, enricher=EnrichmentService(cfg_off)).build(
            src2, det2.spans[0], 0, 1)
        self.assertIsNone(cover2)
        self.assertEqual(status2, "missing")
        self.assertIn("cover", meta2.missing_fields)
        self.assertTrue(any("external_lookup_disabled" in n for n in meta2.pending_confirmation))


if __name__ == "__main__":
    unittest.main()
