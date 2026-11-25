"""Проверки слоя снятия проверки: распознавание, цена, вставка, цепочка.

Сеть не трогается: транспорт сервиса подменяется, страница — заглушка.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import pathlib
import unittest

from parser.captcha import (
    CaptchaError,
    CaptchaSolverChain,
    Challenge,
    ServiceSolver,
    Solution,
    build_solver,
    detect,
)
from parser.captcha.browser import apply_solution

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"

BLOCKED = '<html><body><h1>Подтвердите, что вы не робот</h1></body></html>'
CLEAN = '<html><body><div data-marker="item"></div></body></html>'


class FakeRequest:
    def __init__(self, payload: bytes):
        self.payload = payload

    async def get(self, url: str):
        return FakeResponse(self.payload)


class FakeResponse:
    def __init__(self, payload: bytes):
        self.payload = payload

    async def body(self) -> bytes:
        return self.payload


class FakeContext:
    def __init__(self, payload: bytes = b"\x89PNG\r\n\x1a\n"):
        self.request = FakeRequest(payload)


class FakePage:
    def __init__(self, pages: list[str]):
        self.pages = pages
        self.index = 0
        self.evaluated: list[tuple] = []
        self.clicked: list[str] = []
        self.waits: list[int] = []
        self.context = FakeContext()

    async def content(self) -> str:
        value = self.pages[min(self.index, len(self.pages) - 1)]
        self.index += 1
        return value

    async def evaluate(self, script: str, arg=None):
        self.evaluated.append((script, arg))
        return 1

    async def click(self, selector: str) -> None:
        self.clicked.append(selector)

    async def wait_for_timeout(self, ms: int) -> None:
        self.waits.append(ms)


class EchoSolver:
    """Подставной решатель: возвращает заданный токен и пишет, что видел."""

    name = "echo"

    def __init__(self, token: str = "aBcD", kinds=("image",), fail: bool = False):
        self.token = token
        self.kinds = kinds
        self.fail = fail
        self.seen: list[str] = []

    def supports(self, challenge) -> bool:
        return challenge.kind in self.kinds

    async def solve(self, challenge) -> Solution:
        self.seen.append(challenge.kind)
        if self.fail:
            raise CaptchaError("решатель отказал")
        return Solution(self.token, challenge.kind, self.name, 0.001)


class FakeService(ServiceSolver):
    def __init__(self, cfg: dict, answers: list[dict]):
        super().__init__(cfg)
        self.answers = list(answers)
        self.calls: list[tuple] = []

    async def _post(self, path: str, fields: dict) -> dict:
        self.calls.append((path, fields))
        if not self.answers:
            return {"status": 0, "request": "CAPCHA_NOT_READY"}
        return self.answers.pop(0)


SERVICE_CFG = {
    "base_url": "https://example.invalid",
    "api_key_env": "TEST_CAPTCHA_KEY",
    "poll_sec": 0,
    "timeout_sec": 3,
    "price_usd": {"recaptcha_v2": 0.001},
    "max_price_usd": 0.01,
    "methods": {"recaptcha_v2": "userrecaptcha"},
}


class TestDetect(unittest.TestCase):
    def test_image(self):
        html = '<html><body><img src="/captcha/image?t=1"></body></html>'
        challenge = detect(html, "https://www.avito.ru/moskva")
        self.assertIsNotNone(challenge)
        self.assertEqual(challenge.kind, "image")
        self.assertEqual(challenge.image_url, "https://www.avito.ru/captcha/image?t=1")
        self.assertTrue(challenge.solvable)

    def test_recaptcha_v2(self):
        html = '<div class="g-recaptcha" data-sitekey="6LcV2KEY"></div>'
        challenge = detect(html, "https://site.ru/")
        self.assertEqual(challenge.kind, "recaptcha_v2")
        self.assertEqual(challenge.sitekey, "6LcV2KEY")
        self.assertFalse(challenge.invisible)

    def test_recaptcha_v2_invisible(self):
        html = '<div class="g-recaptcha" data-sitekey="6LcV2KEY" data-size="invisible"></div>'
        challenge = detect(html, "https://site.ru/")
        self.assertTrue(challenge.invisible)

    def test_recaptcha_v3(self):
        html = '<script src="https://www.google.com/recaptcha/api.js?render=6LcV3KEY"></script>'
        challenge = detect(html, "https://site.ru/")
        self.assertEqual(challenge.kind, "recaptcha_v3")
        self.assertEqual(challenge.sitekey, "6LcV3KEY")

    def test_hcaptcha(self):
        html = '<div class="h-captcha" data-sitekey="hc-1"></div>'
        self.assertEqual(detect(html, "https://site.ru/").kind, "hcaptcha")

    def test_turnstile(self):
        html = '<div class="cf-turnstile" data-sitekey="ts-1"></div>'
        self.assertEqual(detect(html, "https://site.ru/").kind, "turnstile")

    def test_yandex(self):
        html = '<div class="smart-captcha" data-sitekey="ys-1"></div>'
        self.assertEqual(detect(html, "https://site.ru/").kind, "yandex")

    def test_clean_fixture_has_no_challenge(self):
        html = (FIXTURES / "avito_search.html").read_text(encoding="utf-8")
        self.assertIsNone(detect(html, "https://www.avito.ru/moskva"))

    def test_blocked_page_without_widget_is_unknown(self):
        self.assertIsNone(detect(BLOCKED, "https://site.ru/"))


class TestService(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["TEST_CAPTCHA_KEY"] = "test-key"

    def tearDown(self) -> None:
        os.environ.pop("TEST_CAPTCHA_KEY", None)

    def _challenge(self):
        return detect('<div class="g-recaptcha" data-sitekey="6LcV2KEY"></div>', "https://site.ru/login")

    def test_token_returned_after_pending(self):
        solver = FakeService(
            SERVICE_CFG,
            [
                {"status": 1, "request": "42"},
                {"status": 0, "request": "CAPCHA_NOT_READY"},
                {"status": 1, "request": "TOKEN-42"},
            ],
        )
        solution = asyncio.run(solver.solve(self._challenge()))
        self.assertEqual(solution.token, "TOKEN-42")
        self.assertEqual(solution.cost_usd, 0.001)

        submit = solver.calls[0][1]
        self.assertEqual(submit["method"], "userrecaptcha")
        self.assertEqual(submit["googlekey"], "6LcV2KEY")
        self.assertEqual(submit["pageurl"], "https://site.ru/login")
        self.assertEqual(submit["key"], "test-key")

    def test_price_limit_blocks_expensive_kind(self):
        cfg = {**SERVICE_CFG, "price_usd": {"recaptcha_v2": 1.0}, "max_price_usd": 0.01}
        solver = FakeService(cfg, [{"status": 1, "request": "1"}])
        challenge = self._challenge()
        self.assertFalse(solver.supports(challenge))
        with self.assertRaises(CaptchaError) as ctx:
            asyncio.run(solver.solve(challenge))
        self.assertIn("лимит", str(ctx.exception))
        self.assertEqual(solver.calls, [])

    def test_missing_key_is_reported(self):
        os.environ.pop("TEST_CAPTCHA_KEY", None)
        solver = FakeService(SERVICE_CFG, [])
        challenge = self._challenge()
        self.assertFalse(solver.supports(challenge))
        with self.assertRaises(CaptchaError) as ctx:
            asyncio.run(solver.solve(challenge))
        self.assertIn("TEST_CAPTCHA_KEY", str(ctx.exception))

    def test_service_error_is_not_retried_forever(self):
        solver = FakeService(SERVICE_CFG, [{"status": 0, "request": "ERROR_WRONG_USER_KEY"}])
        with self.assertRaises(CaptchaError) as ctx:
            asyncio.run(solver.solve(self._challenge()))
        self.assertIn("ERROR_WRONG_USER_KEY", str(ctx.exception))


class TestApply(unittest.TestCase):
    def _challenge(self):
        return Challenge("image", "https://site.ru/", image_url="https://site.ru/captcha/i.png")

    def test_token_lands_in_configured_field(self):
        page = FakePage([CLEAN])
        solution = Solution("aBcD", "image", "echo")
        ok = asyncio.run(
            apply_solution(page, self._challenge(), solution, 'input[name="captcha"]')
        )
        self.assertTrue(ok)
        self.assertEqual(page.evaluated[0][1][1], "aBcD")
        self.assertIn('input[name="captcha"]', page.evaluated[0][1][0])

    def test_submit_clicked_when_configured(self):
        page = FakePage([CLEAN])
        solution = Solution("aBcD", "image", "echo")
        asyncio.run(
            apply_solution(page, self._challenge(), solution, 'input[name="captcha"]', "#submit")
        )
        self.assertEqual(page.clicked, ["#submit"])


class TestChain(unittest.TestCase):
    def _chain(self, pages: list[str], solver: EchoSolver, attempts: int = 2) -> CaptchaSolverChain:
        chain = CaptchaSolverChain({"attempts": attempts, "settle_ms": 0})
        chain.solvers = [solver]
        chain.is_blocked = lambda html: "не робот" if "не робот" in html else None
        return chain

    def test_solves_image_and_reports(self):
        html = '<html><body><h1>Подтвердите, что вы не робот</h1><img src="/captcha/i.png"></body></html>'
        page = FakePage([html, CLEAN])
        solver = EchoSolver()
        events: list[str] = []
        chain = self._chain([html, CLEAN], solver)
        chain.on_event = lambda kind, payload: events.append(kind)

        ok = asyncio.run(chain.handle(page, "https://site.ru/moskva"))

        self.assertTrue(ok)
        self.assertEqual(chain.solved, 1)
        self.assertAlmostEqual(chain.spent_usd, 0.001)
        self.assertEqual(solver.seen, ["image"])
        self.assertIn("solved", events)
        self.assertTrue(page.evaluated)

    def test_gives_up_after_attempts(self):
        html = '<html><body><h1>Подтвердите, что вы не робот</h1><img src="/captcha/i.png"></body></html>'
        page = FakePage([html])
        solver = EchoSolver()
        chain = self._chain([html], solver, attempts=2)
        ok = asyncio.run(chain.handle(page, "https://site.ru/moskva"))
        self.assertFalse(ok)
        self.assertEqual(chain.solved, 0)
        self.assertEqual(len(solver.seen), 2)

    def test_rejected_token_does_not_count(self):
        html = '<html><body><h1>Подтвердите, что вы не робот</h1><img src="/captcha/i.png"></body></html>'
        page = FakePage([html, html])
        chain = self._chain([html, html], EchoSolver(), attempts=1)
        self.assertFalse(asyncio.run(chain.handle(page, "https://site.ru/moskva")))

    def test_no_solver_available_returns_false(self):
        html = '<html><body><h1>Подтвердите, что вы не робот</h1><img src="/captcha/i.png"></body></html>'
        page = FakePage([html])
        chain = self._chain([html], EchoSolver(kinds=("hcaptcha",)))
        self.assertFalse(asyncio.run(chain.handle(page, "https://site.ru/moskva")))


class TestBuild(unittest.TestCase):
    def test_disabled_returns_none(self):
        self.assertIsNone(build_solver({"enabled": False, "strategy": "chain"}))

    def test_local_strategy_builds_local_solver(self):
        chain = build_solver({"enabled": True, "strategy": "local", "local": {"enabled": True}})
        self.assertIsNotNone(chain)
        self.assertEqual([s.name for s in chain.solvers], ["local"])

    def test_service_strategy_builds_service_solver(self):
        chain = build_solver(
            {"enabled": True, "strategy": "service", "service": {"enabled": True, "poll_sec": 1}}
        )
        self.assertEqual([s.name for s in chain.solvers], ["service"])

    def test_chain_order_local_then_service(self):
        chain = build_solver(
            {"enabled": True, "strategy": "chain", "local": {"enabled": True}, "service": {"enabled": True}}
        )
        self.assertEqual([s.name for s in chain.solvers], ["local", "service"])


class TestLocalOcr(unittest.TestCase):
    def _render(self, text: str) -> bytes:
        from PIL import Image, ImageDraw, ImageFont

        image = Image.new("RGB", (160, 60), (245, 245, 245))
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.truetype("arial.ttf", 40)
        except OSError:
            self.skipTest("нет arial.ttf: рендер недетерминирован, замер откладывается")
        draw.text((12, 8), text, font=font, fill=(20, 20, 20))
        draw.line([(0, 44), (160, 18)], fill=(120, 120, 120), width=1)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def test_reads_rendered_captcha(self):
        import base64

        from parser.captcha.local import LocalImageSolver

        if not LocalImageSolver.installed():
            self.skipTest("ddddocr не установлен")
        payload = base64.b64encode(self._render("AB12")).decode("ascii")
        challenge = Challenge(
            "image", "https://site.ru/", image_url="https://site.ru/captcha/i.png", image_b64=payload
        )
        solution = asyncio.run(LocalImageSolver({}).solve(challenge))
        self.assertEqual(solution.token.upper(), "AB12")
        self.assertEqual(solution.cost_usd, 0.0)

    def test_bad_model_reports_error(self):
        from parser.captcha.local import LocalImageSolver

        solver = LocalImageSolver({"model_path": "нет-такого-файла.onnx"})
        challenge = Challenge("image", "https://site.ru/", image_b64="AAAA")
        with self.assertRaises(CaptchaError):
            asyncio.run(solver.solve(challenge))

    def test_unknown_model_name_rejected(self):
        from parser.captcha.local import LocalImageSolver

        solver = LocalImageSolver({"model": "turbo"})
        challenge = Challenge("image", "https://site.ru/", image_b64="AAAA")
        with self.assertRaises(CaptchaError) as ctx:
            asyncio.run(solver.solve(challenge))
        self.assertIn("turbo", str(ctx.exception))

    def test_beta_model_loads(self):
        from parser.captcha.local import LocalImageSolver

        if not LocalImageSolver.installed():
            self.skipTest("ddddocr не установлен")
        self.assertIsNotNone(LocalImageSolver({"model": "beta"})._load())

    def test_case_normalised_when_configured(self):
        import base64

        from parser.captcha.local import LocalImageSolver

        if not LocalImageSolver.installed():
            self.skipTest("ddddocr не установлен")
        payload = base64.b64encode(self._render("AB12")).decode("ascii")
        challenge = Challenge("image", "https://site.ru/", image_b64=payload)
        solution = asyncio.run(LocalImageSolver({"case": "upper"}).solve(challenge))
        self.assertEqual(solution.token, solution.token.upper())


class TestBlockMarkers(unittest.TestCase):
    """Проверка на живом HTML Авито: слово в конфиге — не блокировка."""

    def test_config_flag_is_not_a_block(self):
        from parser.adapters.base import looks_blocked

        html = (
            '<html><body><script>window.__cfg={"recaptcha_enabled":true}</script>'
            "<div>выдача объявлений</div></body></html>"
        )
        self.assertIsNone(looks_blocked(html))

    def test_hcaptcha_widget_is_a_block(self):
        from parser.adapters.base import looks_blocked

        html = '<div class="h-captcha" data-sitekey="k"></div>'
        self.assertEqual(looks_blocked(html), "виджет hcaptcha")

    def test_recaptcha_v3_script_alone_is_not_a_block(self):
        from parser.adapters.base import looks_blocked

        html = '<script src="https://www.google.com/recaptcha/api.js?render=KEY"></script>'
        self.assertIsNone(looks_blocked(html))

    def test_ip_wall_phrase_matches(self):
        from parser.adapters.base import looks_blocked

        self.assertEqual(
            looks_blocked("<h1>Доступ ограничен: проблема с IP</h1>"), "доступ ограничен"
        )


class TestVote(unittest.TestCase):
    def test_agreement_gives_full_confidence(self):
        from parser.captcha.local import LocalImageSolver

        token, confidence = LocalImageSolver.vote(["AB12", "ab12", "AB12"])
        self.assertEqual(token, "AB12")
        self.assertEqual(confidence, 1.0)

    def test_partial_agreement_lowers_confidence(self):
        from parser.captcha.local import LocalImageSolver

        token, confidence = LocalImageSolver.vote(["AB12", "AB12", "ABl2"])
        self.assertEqual(token, "AB12")
        self.assertEqual(confidence, 0.67)

    def test_full_disagreement_is_low(self):
        from parser.captcha.local import LocalImageSolver

        _, confidence = LocalImageSolver.vote(["AB12", "CD34", "EF56"])
        self.assertEqual(confidence, 0.33)

    def test_empty_is_error(self):
        from parser.captcha.local import LocalImageSolver

        with self.assertRaises(CaptchaError):
            LocalImageSolver.vote([])


class StubOcr:
    def __init__(self, answers: list[str]):
        self.answers = list(answers)

    def classification(self, image: bytes) -> str:
        return self.answers.pop(0) if self.answers else ""


class TestLocalVariants(unittest.TestCase):
    def _solver(self, answers: list[str]):
        from parser.captcha.local import LocalImageSolver

        solver = LocalImageSolver({"variants": 3})
        solver._ocr = StubOcr(answers)
        return solver

    def test_variants_vote_and_confidence(self):
        import base64

        from unittest import mock

        challenge = Challenge("image", "https://site.ru/", image_b64=base64.b64encode(b"\x89PNG").decode())
        solver = self._solver(["AB12", "AB12", "ABl2"])
        with mock.patch("parser.captcha.local.variants", return_value=[b"a", b"b", b"c"]):
            solution = asyncio.run(solver.solve(challenge))
        self.assertEqual(solution.token, "AB12")
        self.assertEqual(solution.confidence, 0.67)

    def test_variant_crash_does_not_kill_solver(self):
        import base64

        from unittest import mock

        class FlakyOcr(StubOcr):
            def classification(self, image: bytes) -> str:
                value = super().classification(image)
                if value == "boom":
                    raise RuntimeError("сломалось")
                return value

        solver = self._solver([])
        solver._ocr = FlakyOcr(["boom", "AB12", "AB12"])
        challenge = Challenge("image", "https://site.ru/", image_b64=base64.b64encode(b"\x89PNG").decode())
        with mock.patch("parser.captcha.local.variants", return_value=[b"a", b"b", b"c"]):
            solution = asyncio.run(solver.solve(challenge))
        self.assertEqual(solution.token, "AB12")
        self.assertEqual(solution.confidence, 1.0)


class TestPreprocess(unittest.TestCase):
    def test_garbage_returns_original(self):
        from parser.captcha.preprocess import variants

        payload = b"not an image at all"
        self.assertEqual(variants(payload), [payload])

    def test_real_image_gives_several_variants(self):
        from parser.captcha.preprocess import variants

        payload = base64.b64encode(self._png()).decode()
        self._check_variants(variants(base64.b64decode(payload)))

    def _png(self) -> bytes:
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (150, 50), (250, 250, 250))
        draw = ImageDraw.Draw(image)
        draw.text((10, 15), "AB12", fill=(10, 10, 10))
        draw.line([(0, 30), (150, 20)], fill=(100, 100, 100), width=1)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def _check_variants(self, result):
        try:
            import cv2  # noqa: F401
        except ImportError:
            self.assertEqual(len(result), 1)
            return
        self.assertGreaterEqual(len(result), 2)

    def test_dark_background_is_flipped_before_otsu(self):
        from PIL import Image, ImageDraw

        from parser.captcha.preprocess import variants

        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("OpenCV не установлен")

        image = Image.new("RGB", (150, 50), (15, 15, 15))
        ImageDraw.Draw(image).text((20, 12), "AB12", fill=(240, 240, 240))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")

        first = variants(buffer.getvalue(), 1)[0]
        decoded = cv2.imdecode(np.frombuffer(first, np.uint8), cv2.IMREAD_GRAYSCALE)
        self.assertGreater(float(decoded.mean()), 127.0)

    def test_small_image_is_scaled_to_target(self):
        from PIL import Image

        from parser.captcha.preprocess import variants

        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("OpenCV не установлен")

        image = Image.new("RGB", (80, 30), (250, 250, 250))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")

        second = variants(buffer.getvalue(), 2, target_side=300)[1]
        decoded = cv2.imdecode(np.frombuffer(second, np.uint8), cv2.IMREAD_GRAYSCALE)
        self.assertGreaterEqual(max(decoded.shape), 290)


class FakeVision:
    def __init__(self, answer: dict):
        self.answer = answer
        self.bodies: list[bytes] = []

    async def __call__(self, body: bytes) -> dict:
        self.bodies.append(body)
        return self.answer


class TestVision(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["TEST_VISION_KEY"] = "key"

    def tearDown(self) -> None:
        os.environ.pop("TEST_VISION_KEY", None)

    def _solver(self, answer: dict):
        from parser.captcha.vision import VisionSolver

        solver = VisionSolver({"api_key_env": "TEST_VISION_KEY", "model": "test-model"})
        fake = FakeVision(answer)
        solver._post = fake  # type: ignore[assignment]
        return solver, fake

    def _challenge(self):
        return Challenge("image", "https://site.ru/", image_b64=base64.b64encode(b"\x89PNG\r\n\x1a\n").decode())

    def test_reads_code_and_counts_cost(self):
        answer = {
            "choices": [{"message": {"content": "Код: AB12"}}],
            "usage": {"prompt_tokens": 800, "completion_tokens": 12},
        }
        solver, fake = self._solver(answer)
        solution = asyncio.run(solver.solve(self._challenge()))
        self.assertEqual(solution.token, "AB12")
        self.assertEqual(solution.confidence, 1.0)
        # 800 × $0.15/1e6 + 12 × $0.60/1e6
        self.assertAlmostEqual(solution.cost_usd, 0.0001272, places=8)
        body = json.loads(fake.bodies[0].decode("utf-8"))
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["temperature"], 0)
        self.assertIn("data:image/png;base64,", body["messages"][0]["content"][1]["image_url"]["url"])

    def test_two_candidates_lower_confidence(self):
        answer = {"choices": [{"message": {"content": "AB12 или AB12Q"}}], "usage": {}}
        solver, _ = self._solver(answer)
        solution = asyncio.run(solver.solve(self._challenge()))
        self.assertEqual(solution.token, "AB12Q")
        self.assertEqual(solution.confidence, 0.6)

    def test_requires_key(self):
        os.environ.pop("TEST_VISION_KEY", None)
        solver, _ = self._solver({"choices": []})
        self.assertFalse(solver.supports(self._challenge()))
        with self.assertRaises(CaptchaError):
            asyncio.run(solver.solve(self._challenge()))


class TestEvalTool(unittest.TestCase):
    def test_distance(self):
        from tools.captcha_eval import distance

        self.assertEqual(distance("AB12", "AB12"), 0)
        self.assertEqual(distance("AB12", "AB1Z"), 1)
        self.assertEqual(distance("", "ABC"), 3)

    def test_label_strips_series(self):
        from tools.captcha_eval import label_of

        self.assertEqual(label_of("AB12"), "AB12")
        self.assertEqual(label_of("AB12_01"), "AB12")

    def test_load_samples_from_folder(self):
        import tempfile

        from tools.captcha_eval import load_samples

        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            (folder / "AB12.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (folder / "CD34.html").write_text(
                '<img src="data:image/png;base64,AAECAw==">', encoding="utf-8"
            )
            (folder / "remote.html").write_text(
                '<img src="https://www.avito.ru/captcha/image">', encoding="utf-8"
            )
            (folder / "note.txt").write_text("не картинка", encoding="utf-8")

            samples, skipped = load_samples(folder)

        self.assertEqual([s["expected"] for s in samples], ["AB12", "CD34"])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["file"], "remote.html")

    def test_summary_counts_chars(self):
        from tools.captcha_eval import summarise

        rows = [
            {"file": "a", "expected": "AB12", "token": "AB12", "ms": 100, "solver": "local",
             "confidence": 1.0, "error": None},
            {"file": "b", "expected": "CD34", "token": "CD3X", "ms": 200, "solver": "local",
             "confidence": 0.3, "error": None},
            {"file": "c", "expected": "EF56", "token": None, "ms": 5, "solver": None,
             "confidence": None, "error": "нет решателя"},
        ]
        summary = summarise(rows)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["answered"], 2)
        self.assertEqual(summary["exact"], 1)
        self.assertEqual(summary["exact_pct"], 50.0)
        self.assertEqual(summary["exact_ci"], 1)
        self.assertEqual(summary["char_pct"], 87.5)
        self.assertEqual(summary["mean_ms"], 150)

    def test_case_difference_counted_separately(self):
        from tools.captcha_eval import summarise

        rows = [
            {"file": "a", "expected": "AB12", "token": "ab12", "ms": 10, "solver": "local",
             "confidence": 1.0, "error": None},
        ]
        summary = summarise(rows)
        self.assertEqual(summary["exact"], 0)
        self.assertEqual(summary["exact_ci"], 1)
        self.assertEqual(summary["char_pct"], 100.0)


class TestAudioChallenge(unittest.TestCase):
    """Аудио-капча: висит с ноября, руки не дошли."""

    @unittest.skip("recaptcha audio отдаёт 403 без прокси, доступ не завели")
    def test_audio_solves_after_token(self):
        html = '<html><body><div class="rc-audiochallenge"></div></body></html>'
        challenge = detect(html, "https://site.ru/")
        self.assertIsNotNone(challenge)
        self.assertEqual(challenge.kind, "audio")


if __name__ == "__main__":
    unittest.main()
