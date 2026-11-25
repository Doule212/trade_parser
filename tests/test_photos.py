"""Проверки чтения характеристик с фотографий карточки."""

import asyncio
import os
import unittest

from parser.models import Offer
from parser.photos import FIELDS, PhotoReader, build_reader, merge, parse_answer


def offer(**kwargs) -> Offer:
    return Offer(
        source="avito",
        external_id="1",
        url="",
        title="Ноутбук",
        price=30000,
        **kwargs,
    )


class TestParse(unittest.TestCase):
    def test_plain_json(self):
        data = parse_answer(
            '{"kind":"system","cpu":"i5-13420H","ram_gb":16,"storage_gb":512,"gpu":null}'
        )
        self.assertEqual(data["cpu"], "i5-13420H")
        self.assertEqual(data["ram_gb"], 16)
        self.assertIsNone(data["gpu"])

    def test_json_inside_text(self):
        data = parse_answer('Вот результат:\n```json\n{"kind":"cpu_z","cpu":"Ryzen 5 5500U"}\n```')
        self.assertEqual(data["cpu"], "Ryzen 5 5500U")

    def test_garbage_returns_empty(self):
        self.assertEqual(parse_answer("не могу прочитать"), {})
        self.assertEqual(parse_answer(""), {})


class TestMerge(unittest.TestCase):
    def test_new_fields_come_from_photo(self):
        target = offer()
        conflicts = merge(target, {"cpu": "i5-13420H", "ram_gb": 16}, "photo:1")
        self.assertEqual(conflicts, [])
        self.assertEqual(target.spec("cpu"), "i5-13420H")
        self.assertEqual(target.spec("ram_gb"), "16")
        self.assertEqual(target.specs["cpu"].provenance, "photo")

    def test_conflict_is_recorded_not_overwritten(self):
        target = offer()
        merge(target, {"cpu": "i5-1035G1"}, "photo:1")
        conflicts = merge(target, {"cpu": "i5-13420H"}, "photo:2")

        self.assertEqual(len(conflicts), 1)
        self.assertIn("i5-1035G1", conflicts[0])
        self.assertIn("i5-13420H", conflicts[0])
        # Текст не подменён: рядом лежит значение с фото и упавшая уверенность.
        self.assertEqual(target.spec("cpu"), "i5-1035G1")
        self.assertEqual(target.spec("cpu_photo"), "i5-13420H")
        self.assertLessEqual(target.specs["cpu"].confidence, 0.5)

    def test_empty_values_are_ignored(self):
        target = offer()
        merge(target, {"cpu": None, "gpu": "", "ram_gb": "null"}, "photo:1")
        self.assertEqual(target.specs, {})

    def test_numbers_compared_without_units(self):
        target = offer()
        merge(target, {"ram_gb": "16"}, "photo:1")
        conflicts = merge(target, {"ram_gb": "16 ГБ"}, "photo:2")
        self.assertEqual(conflicts, [])


class FakeReader(PhotoReader):
    def __init__(self, answers: list[dict]):
        super().__init__({"enabled": True, "max_images": 3})
        self.answers = list(answers)
        self.seen: list[str] = []

    def _inline(self, image_url: str) -> str:
        """В тестах сеть не нужна: подставляем готовый data URL."""
        return "data:image/png;base64,AA=="

    def _raw(self, body: bytes) -> dict:
        self.seen.append("call")
        answer = self.answers.pop(0) if self.answers else {"choices": []}
        return answer


class TestReader(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["TEST_PHOTO_KEY"] = "k"

    def tearDown(self) -> None:
        os.environ.pop("TEST_PHOTO_KEY", None)

    def _reader(self, answers: list[dict]) -> FakeReader:
        reader = FakeReader(answers)
        reader.key_env = "TEST_PHOTO_KEY"
        return reader

    def test_reads_screenshot_and_merges(self):
        reader = self._reader(
            [{"choices": [{"message": {"content": '{"kind":"system","cpu":"i5-13420H"}'}}]}]
        )
        target = offer(images=["https://img/1.jpg"])
        conflicts = reader.read_offer(target)
        self.assertEqual(conflicts, [])
        self.assertEqual(target.spec("cpu"), "i5-13420H")

    def test_plain_photo_is_skipped(self):
        reader = self._reader([{"choices": [{"message": {"content": '{"kind":"photo"}'}}]}])
        target = offer(images=["https://img/1.jpg"])
        self.assertEqual(reader.read_offer(target), [])
        self.assertEqual(target.specs, {})

    def test_image_limit_respected(self):
        reader = self._reader([{"choices": [{"message": {"content": '{"kind":"photo"}'}}]}] * 5)
        target = offer(images=["https://img/1.jpg", "https://img/2.jpg", "https://img/3.jpg",
                               "https://img/4.jpg"])
        reader.read_offer(target)
        self.assertEqual(len(reader.seen), 3)

    def test_network_error_is_silent(self):
        class Broken(PhotoReader):
            def _raw(self, body: bytes) -> dict:
                raise OSError("сеть недоступна")

        reader = Broken({"enabled": True})
        reader.key_env = "TEST_PHOTO_KEY"
        target = offer(images=["https://img/1.jpg"])
        self.assertEqual(reader.read_offer(target), [])
        self.assertEqual(target.specs, {})

    def test_disabled_without_key(self):
        self.assertIsNone(build_reader({"enabled": True, "api_key_env": "NO_SUCH_KEY"}))
        self.assertIsNone(build_reader({"enabled": False}))


class TestSessionHeader(unittest.TestCase):
    def test_session_header_generated_once(self):
        reader = PhotoReader({"enabled": True, "session_header": "x-opencode-session"})
        self.assertTrue(reader.session_id.startswith("ses_"))
        first = reader.session_id
        self.assertEqual(reader.session_id, first)

    def test_header_sent_with_request(self):
        import urllib.request

        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"choices":[{"message":{"content":"{}"}}]}'

        def fake_urlopen(request, timeout=None):
            captured.update(request.headers)
            return FakeResponse()

        original = urllib.request.urlopen
        urllib.request.urlopen = fake_urlopen
        try:
            reader = PhotoReader(
                {
                    "enabled": True,
                    "session_header": "x-opencode-session",
                    "api_key_env": "TEST_PHOTO_KEY",
                    "base_url": "https://example.invalid",
                }
            )
            reader._raw(b"{}")
        finally:
            urllib.request.urlopen = original

        self.assertEqual(captured.get("X-opencode-session"), reader.session_id)


class TestModelGuard(unittest.TestCase):
    def test_expected_model_passes(self):
        reader = PhotoReader({"model": "deepseek-v4.1-flash"})
        reader.last_model = "deepseek-v4.1-flash"
        self.assertTrue(reader._same_model())

    def test_substituted_model_detected(self):
        reader = PhotoReader({"model": "deepseek-v4.1-flash"})
        reader.last_model = "deepseek-v4-pro"
        self.assertFalse(reader._same_model())
        reader.mismatches = 1
        self.assertEqual(reader.mismatches, 1)

    def test_provider_prefix_is_ignored(self):
        reader = PhotoReader({"model": "opencode-go/deepseek-v4.1-flash"})
        reader.last_model = "deepseek-v4.1-flash"
        self.assertTrue(reader._same_model())

    def test_lower_confidence_on_substitution(self):
        os.environ["TEST_PHOTO_KEY"] = "k"
        try:
            reader = FakeReader([
                {"model": "deepseek-v4-pro",
                 "choices": [{"message": {"content": '{"kind":"system","cpu":"i5-13420H"}'}}]}
            ])
            reader.key_env = "TEST_PHOTO_KEY"
            target = offer(images=["https://img/1.jpg"])
            reader.read_offer(target)
        finally:
            os.environ.pop("TEST_PHOTO_KEY", None)
        self.assertEqual(reader.mismatches, 1)
        self.assertLess(target.specs["cpu"].confidence, 0.8)


if __name__ == "__main__":
    unittest.main()
