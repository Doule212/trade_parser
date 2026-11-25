"""Автоматика: цикл по расписанию, уведомления, история рынка."""

import asyncio
import copy
import pathlib
import tempfile
import unittest

from parser.config import Config, load_config
from parser.daemon import profile_due, run_cycle
from parser.evaluate import evaluate
from parser.models import Offer
from parser.notify import Notifier
from parser.normalize import extract_specs
from parser.store import Store

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "fixtures" / "avito_search.html"


class FakeSender:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> bool:
        self.messages.append(text)
        return True


class AutomationBase(unittest.TestCase):
    def setUp(self) -> None:
        base = load_config(ROOT / "config.yaml")
        raw = copy.deepcopy(base.data)
        self.tmp = tempfile.TemporaryDirectory()
        raw["database"] = str(pathlib.Path(self.tmp.name) / "auto.sqlite3")
        self.config = Config(raw, base_dir=pathlib.Path(self.tmp.name))
        self.store = Store(self.config.db_path())
        self.store.init()

    def tearDown(self) -> None:
        self.tmp.cleanup()


class TestCycle(AutomationBase):
    def test_first_cycle_sends_notification_once(self):
        sender = FakeSender()
        notifier = Notifier(self.config, self.store, sender=sender)
        summary = asyncio.run(run_cycle(self.config, fixtures=[FIXTURE], notifier=notifier, verbose=False))
        self.assertEqual(summary["notified"], 1)
        self.assertIn("находка", sender.messages[0])
        self.assertIn("MacBook", sender.messages[0])

        second = asyncio.run(
            run_cycle(self.config, fixtures=[FIXTURE], notifier=notifier, verbose=False, force=True)
        )
        self.assertEqual(second["notified"], 0)

    def test_market_history_recorded(self):
        notifier = Notifier(self.config, self.store, sender=FakeSender())
        asyncio.run(run_cycle(self.config, fixtures=[FIXTURE], notifier=notifier, verbose=False))
        history = self.store.market_history("apple|air|m1|8|256")
        self.assertGreaterEqual(len(history), 1)
        self.assertGreaterEqual(history[0]["n"], 3)
        self.assertIsNotNone(history[0]["median"])

    def test_profile_interval_respected(self):
        profile = self.config.profiles[0]
        self.assertTrue(profile_due(self.store, profile, 15))
        self.store.set_profile_last_run(profile["name"])
        self.assertFalse(profile_due(self.store, profile, 15))

        # Профилей теперь несколько (ноутбуки, видеокарты, мониторы):
        # отмечаем все, иначе соседние категории пойдут в проход.
        for item in self.config.profiles:
            self.store.set_profile_last_run(item["name"])

        summary = asyncio.run(
            run_cycle(
                self.config,
                fixtures=[FIXTURE],
                notifier=Notifier(self.config, self.store, sender=FakeSender()),
                force=False,
                verbose=False,
            )
        )
        self.assertEqual(summary["profiles"], 0)
        self.assertEqual(summary["skipped"], len(self.config.profiles))


class TestSourceRecovery(AutomationBase):
    def test_pause_schedules_probe(self):
        self.store.set_source_paused("avito", "captcha", probe_in_min=30)
        state = self.store.get_source_state("avito")
        self.assertEqual(state["enabled"], 0)
        self.assertFalse(self.store.probe_due("avito"))

        with self.store._conn() as conn:
            conn.execute(
                "UPDATE source_state SET next_run_at = ? WHERE name = ?",
                ("2020-01-01T00:00:00+00:00", "avito"),
            )
        self.assertTrue(self.store.probe_due("avito"))

    def test_fetcher_selection(self):
        from parser.adapters import FixtureFetcher
        from parser.adapters.stealth import StealthFetcher
        from parser.pipeline import _fetcher_for

        stealth = _fetcher_for("avito", self.config.source("avito"), None, True, self.config.base_dir)
        self.assertIsInstance(stealth, StealthFetcher)
        fixture = _fetcher_for("avito", self.config.source("avito"), [FIXTURE], True, self.config.base_dir)
        self.assertIsInstance(fixture, FixtureFetcher)


class TestUnblock(AutomationBase):
    def _fake_fetcher(self, pages: list[str]):
        class FakePage:
            def __init__(self, contents):
                self.contents = contents
                self.index = 0

            async def content(self):
                value = self.contents[min(self.index, len(self.contents) - 1)]
                self.index += 1
                return value

        class FakeFetcher:
            def __init__(self, contents):
                self.page = FakePage(contents)
                self.opened = None
                self.closed = False

            async def open(self, url):
                self.opened = url

            async def close(self):
                self.closed = True

        return FakeFetcher(pages)

    def test_owner_solves_and_source_resumes(self):
        from parser.unblock import open_for_solving

        self.store.set_source_paused("avito", "captcha", probe_in_min=30,
                                     url="https://www.avito.ru/moskva?q=ноутбук")
        fetcher = self._fake_fetcher(
            ["<html>Подтвердите, что вы не робот</html>", "<html><div data-marker='item'></div></html>"]
        )
        statuses: list[str] = []
        ok = asyncio.run(
            open_for_solving(
                self.config, "avito", timeout_sec=5, poll_sec=0.01,
                on_status=statuses.append, fetcher=fetcher,
            )
        )
        self.assertTrue(ok)
        self.assertTrue(fetcher.closed)
        self.assertEqual(fetcher.opened, "https://www.avito.ru/moskva?q=ноутбук")
        self.assertEqual(self.store.get_source_state("avito")["enabled"], 1)
        self.assertTrue(any("проверка пройдена" in s for s in statuses))

    def test_timeout_keeps_pause(self):
        from parser.unblock import open_for_solving

        self.store.set_source_paused("avito", "captcha", probe_in_min=30, url="https://www.avito.ru/")
        # Настоящая проверка — виджет, а не слово «captcha» в разметке:
        # слово само по себе блокировкой больше не считается.
        fetcher = self._fake_fetcher(['<html><div class="h-captcha" data-sitekey="k"></div></html>'])
        ok = asyncio.run(
            open_for_solving(
                self.config, "avito", timeout_sec=0.05, poll_sec=0.01,
                on_status=lambda _m: None, fetcher=fetcher,
            )
        )
        self.assertFalse(ok)
        self.assertEqual(self.store.get_source_state("avito")["enabled"], 0)

    def test_paused_url_survives_migration(self):
        self.store.set_source_paused("dns_util", "проверка", url="https://www.dns-shop.ru/x")
        self.assertEqual(self.store.paused_url("dns_util"), "https://www.dns-shop.ru/x")
        self.store.init()
        self.assertEqual(self.store.paused_url("dns_util"), "https://www.dns-shop.ru/x")


class TestIngest(AutomationBase):
    def test_saved_page_is_parsed_and_archived(self):
        from parser.ingest import ingest_dir

        inbox = pathlib.Path(self.tmp.name) / "inbox"
        inbox.mkdir()
        (inbox / "avito.html").write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

        summary = ingest_dir(self.config, inbox)
        self.assertEqual(summary["files"], 1)
        self.assertEqual(summary["new"], 6)
        self.assertTrue((inbox / "done" / "avito.html").exists())

        again = ingest_dir(self.config, inbox)
        self.assertEqual(again["files"], 0)

    def test_unknown_page_reports_error(self):
        from parser.ingest import ingest_dir

        inbox = pathlib.Path(self.tmp.name) / "inbox2"
        inbox.mkdir()
        (inbox / "random.html").write_text("<html><body>ничего</body></html>", encoding="utf-8")
        summary = ingest_dir(self.config, inbox)
        self.assertEqual(summary["files"], 1)
        self.assertEqual(len(summary["errors"]), 1)
        self.assertIn("не распознан", summary["errors"][0]["error"])
        self.assertTrue((inbox / "random.html").exists())


class TestPriceDrop(AutomationBase):
    def _offer(self, price: int) -> Offer:
        offer = Offer(
            source="avito",
            external_id="drophunt1",
            url="https://www.avito.ru/moskva/x_1",
            title="MacBook Air M1 8/256",
            price=price,
            condition="used",
            params='Ноутбук, 13.3", Apple M1, 8 ГБ, 256 ГБ SSD',
            description="батарея 90%",
        )
        return extract_specs(offer)

    def test_drop_is_detected_and_not_duplicated(self):
        first = self._offer(45000)
        self.store.upsert_offer(first)
        second = self._offer(35000)
        self.store.upsert_offer(second)
        stored = next(o for o in self.store.load_offers() if o.external_id == "drophunt1")
        self.assertEqual(self.store.snapshot_count(stored.db_id), 2)

        sender = FakeSender()
        notifier = Notifier(self.config, self.store, sender=sender)
        evaluation = evaluate(stored, self.store.load_offers(), self.config, self.config.profiles[0])
        self.assertEqual(notifier._price_drop(evaluation), (45000, 35000))
        notifier.dispatch([evaluation])
        self.assertEqual(len(sender.messages), 1)
        self.assertIn("цена упала", sender.messages[0])
        notifier.dispatch([evaluation])
        self.assertEqual(len(sender.messages), 1)


class FakePhotoSender:
    def __init__(self) -> None:
        self.messages: list[str] = []
        self.photos: list[tuple[str, str]] = []

    def send(self, text: str) -> bool:
        self.messages.append(text)
        return True

    def send_photo(self, photo: str, caption: str) -> bool:
        self.photos.append((photo, caption))
        return True


class TestPhotoNotification(AutomationBase):
    def _find(self, image):
        from parser.models import Evaluation, Offer

        offer = Offer(
            source="avito",
            external_id="photo1",
            url="https://www.avito.ru/moskva/x_1",
            title="MacBook Air M1 8/256",
            price=35000,
            image=image,
        )
        self.store.upsert_offer(offer)
        stored = next(o for o in self.store.load_offers() if o.external_id == "photo1")
        return Evaluation(offer=stored, score=80, confidence=90, profit=5000, verdict="buy")

    def test_find_goes_as_photo_with_caption(self):
        sender = FakePhotoSender()
        notifier = Notifier(self.config, self.store, sender=sender)
        image = "https://c70.img.avito.st/image/1/1.abc"

        notifier.dispatch([self._find(image)])

        self.assertEqual(len(sender.photos), 1)
        photo, caption = sender.photos[0]
        self.assertEqual(photo, image)
        self.assertIn("MacBook", caption)
        self.assertEqual(sender.messages, [])

    def test_without_image_falls_back_to_text(self):
        sender = FakePhotoSender()
        notifier = Notifier(self.config, self.store, sender=sender)
        notifier.dispatch([self._find(None)])
        self.assertEqual(sender.photos, [])
        self.assertEqual(len(sender.messages), 1)

    def test_sender_without_photo_support_still_sends(self):
        sender = FakeSender()
        notifier = Notifier(self.config, self.store, sender=sender)
        notifier.dispatch([self._find("https://c70.img.avito.st/image/1/1.abc")])
        self.assertEqual(len(sender.messages), 1)

    def test_image_survives_round_trip(self):
        self._find("https://c70.img.avito.st/image/1/1.abc")
        stored = next(o for o in self.store.load_offers() if o.external_id == "photo1")
        self.assertEqual(stored.image, "https://c70.img.avito.st/image/1/1.abc")


class TestTelegramProxy(unittest.TestCase):
    def test_proxy_passed_from_config(self):
        import os

        from parser.notify import TelegramSender, build_sender

        os.environ["TRADE_BOT_TOKEN"] = "test"
        try:
            sender = TelegramSender("t", "1", proxy="http://127.0.0.1:8080")
            self.assertEqual(sender.proxy, "http://127.0.0.1:8080")

            built = build_sender(
                {
                    "channel": "telegram",
                    "telegram": {"token_env": "TRADE_BOT_TOKEN", "chat_id": "1",
                                 "proxy": "http://127.0.0.1:8080"},
                }
            )
            self.assertEqual(getattr(built, "proxy", None), "http://127.0.0.1:8080")
        finally:
            os.environ.pop("TRADE_BOT_TOKEN", None)

    def test_without_proxy_uses_direct_connection(self):
        from parser.notify import TelegramSender

        self.assertEqual(TelegramSender("t", "1").proxy, "")


if __name__ == "__main__":
    unittest.main()