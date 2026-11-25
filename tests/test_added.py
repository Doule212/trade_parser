"""Проверки того, что взято из чужих проектов и починено по замерам.

Каждый тест держится на факте: живая разметка карточки Авито, замер разброса
цен, поведение расписания и порогов уведомлений.
"""

import asyncio
import copy
import pathlib
import tempfile
import unittest
from unittest import mock

from parser.categories import detect_category
from parser.config import Config, load_config
from parser.evaluate import evaluate
from parser.item_page import apply_item_page, parse_item_page
from parser.models import Evaluation, Offer, Spec, utcnow
from parser.normalize import extract_specs, parse_brand_model
from parser.notify import Notifier
from parser.pipeline import profile_pool
from parser.store import Store
import parser.daemon as daemon

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


class FakeSender:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> bool:
        self.messages.append(text)
        return True


class FakeStore:
    def __init__(self, points: list[int] | None = None):
        self.points = points or []
        self.sent: list[tuple] = []
        self.events: list[tuple] = []

    def was_notified(self, *args) -> bool:
        return False

    def mark_notified(self, *args) -> None:
        self.sent.append(args)

    def price_points(self, offer_id: int, limit: int = 50) -> list[int]:
        return list(self.points)

    def log_event(self, *args, **kwargs) -> None:
        self.events.append(args)


def make_offer(title: str, price: int, **specs) -> Offer:
    offer = Offer(
        source="test",
        external_id=str(abs(hash(title + str(price))) % 10**9),
        url="",
        title=title,
        price=price,
        region="Набережные Челны",
        condition="used",
        observed_at=utcnow(),
    )
    offer.specs = {key: Spec(key, str(value), "title", 0.9, title) for key, value in specs.items()}
    return offer


class TestItemPage(unittest.TestCase):
    def setUp(self) -> None:
        self.html = (FIXTURES / "avito_item.html").read_text(encoding="utf-8")

    def test_fields_from_live_markup(self):
        details = parse_item_page(self.html)
        self.assertEqual(details.price, 11904)
        self.assertEqual(details.seller, "AAA+ Ноутбуки Без Обмана")
        self.assertEqual(details.views_total, 30221)
        self.assertEqual(details.views_today, 98)
        self.assertEqual(details.condition, "like_new")
        self.assertEqual(details.params.get("оперативная память"), "8")
        self.assertEqual(details.params.get("объем накопителей"), "256")
        self.assertGreater(len(details.description or ""), 500)

    def test_apply_fills_specs_and_variant(self):
        details = parse_item_page(self.html)
        offer = Offer(
            source="avito", external_id="8441292765", url="https://www.avito.ru/x",
            title="Ноутбук Xiaomi Redmi Book 16", price=11000, observed_at=utcnow(),
        )
        conflicts = apply_item_page(offer, details)
        self.assertTrue(any("price" in item for item in conflicts))
        self.assertEqual(offer.price, 11904)
        self.assertEqual(offer.seller, "AAA+ Ноутбуки Без Обмана")
        self.assertEqual(offer.views_total, 30221)
        self.assertEqual(offer.spec("ram_gb"), "8")
        self.assertEqual(offer.spec("storage_gb"), "256")
        self.assertEqual(offer.specs["ram_gb"].provenance, "page")
        self.assertEqual(offer.category, "laptop")
        self.assertIn("|8|256", offer.variant_key or "")

    def test_defect_is_not_written_as_clean(self):
        html = (
            '<div data-marker="item-view/item-params"><ul>'
            '<li><p><span>Состояние<span>: </span></span>Хорошее</p></li>'
            '<li><p><span>Экран<span>: </span></span>Трещина в углу</p></li>'
            "</ul></div>"
        )
        details = parse_item_page(html)
        self.assertEqual(details.condition, "used")
        self.assertEqual(details.defects, ["экран: Трещина в углу"])

    def test_clean_state_is_not_a_defect(self):
        details = parse_item_page(self.html)
        self.assertEqual(details.defects, [])


class TestCategoriesAndBrands(unittest.TestCase):
    def test_gpu_without_word_is_gpu(self):
        self.assertEqual(detect_category("MSI GeForce RTX 5050 8G shadow 2X OC"), "gpu")
        self.assertEqual(detect_category("Видеокарта Palit RTX 3060 Ti"), "gpu")

    def test_generic_brand_is_unknown(self):
        self.assertEqual(parse_brand_model("Ноутбуки с офисов Москвы"), (None, None))
        self.assertEqual(parse_brand_model("Ноутбук asus в Одинцово")[1], None)

    def test_category_scores_are_category_aware(self):
        config = load_config(ROOT / "config.yaml")
        gpu_profile = config.profile("Видеокарты до 40k")
        target = make_offer("Видеокарта MSI GeForce RTX 3060 Ti", 15000,
                            brand="MSI", gpu_model="rtx-3060-ti", vram_gb=8)
        target.category = "gpu"
        target.variant_key = "gpu|msi|rtx-3060-ti|8"
        pool = [target]
        for index in range(6):
            item = make_offer("Видеокарта MSI GeForce RTX 3060 Ti", 28000 + index * 500,
                              brand="MSI", gpu_model="rtx-3060-ti", vram_gb=8)
            item.category = "gpu"
            item.variant_key = "gpu|msi|rtx-3060-ti|8"
            pool.append(item)
        result = evaluate(target, pool, config, gpu_profile)
        self.assertGreaterEqual(result.confidence, 90)
        self.assertEqual(result.verdict, "buy")
        self.assertNotIn("процессор", result.missing)


class TestProfileIsolation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = load_config(ROOT / "config.yaml")
        raw = copy.deepcopy(base.data)
        raw["database"] = str(pathlib.Path(self.tmp.name) / "iso.sqlite3")
        self.config = Config(raw, base_dir=pathlib.Path(self.tmp.name))
        self.store = Store(self.config.db_path())
        self.store.init()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _add(self, title: str, price: int, external_id: str) -> Offer:
        offer = Offer(source="avito", external_id=external_id, url="", title=title,
                      price=price, region="Набережные Челны", observed_at=utcnow())
        offer.category = None
        self.store.upsert_offer(offer)
        return offer

    def test_unclassified_laptop_does_not_enter_gpu_pool(self):
        self._add("Ноутбук HP ProBook 640 G2 i5-6200U/8/512", 20000, "1")
        self._add("MSI GeForce RTX 3060 Ti", 30000, "2")

        gpu_pool = profile_pool(self.store, self.config.profile("Видеокарты до 40k"))
        titles = [offer.title for offer in gpu_pool]
        self.assertEqual(titles, ["MSI GeForce RTX 3060 Ti"])

        laptop_pool = profile_pool(self.store, self.config.profile("Ноутбуки до 70k"))
        self.assertEqual([offer.title for offer in laptop_pool],
                         ["Ноутбук HP ProBook 640 G2 i5-6200U/8/512"])


class TestNotifyThresholds(unittest.TestCase):
    def _notifier(self, store):
        return Notifier(Config({}, base_dir=ROOT), store, sender=FakeSender())

    def test_profile_thresholds_are_used(self):
        offer = make_offer("Ноутбук HP ProBook", 20000)
        offer.db_id = 1
        evaluation = Evaluation(offer=offer, score=70, confidence=52, verdict="buy",
                                profit=2500.0, margin_pct=15.0)
        store = FakeStore()
        notifier = self._notifier(store)

        self.assertEqual(notifier.dispatch([evaluation]), 0)
        self.assertEqual(notifier.dispatch([evaluation], {"min_confidence": 50, "min_profit_rub": 1500}), 1)
        self.assertEqual(len(notifier.sender.messages), 1)

    def test_drop_compares_with_previous_not_history_max(self):
        offer = make_offer("Видеокарта RX 580", 10000)
        offer.db_id = 7
        evaluation = Evaluation(offer=offer, score=50, confidence=60, verdict="watch")
        store = FakeStore(points=[10000, 9000, 12000])
        notifier = self._notifier(store)

        # 12000 — это старый максимум; предыдущее наблюдение 9000, цена выросла.
        self.assertEqual(notifier.dispatch([evaluation]), 0)

        store.points = [8000, 10000]
        offer.price = 8000
        self.assertEqual(notifier.dispatch([evaluation]), 1)


class TestSchedule(unittest.TestCase):
    def test_serve_path_honours_profile_interval(self):
        tmp = tempfile.TemporaryDirectory()
        base = load_config(ROOT / "config.yaml")
        raw = copy.deepcopy(base.data)
        raw["database"] = str(pathlib.Path(tmp.name) / "sched.sqlite3")
        config = Config(raw, base_dir=pathlib.Path(tmp.name))
        store = Store(config.db_path())
        store.init()
        for profile in config.profiles:
            store.set_profile_last_run(profile["name"])

        calls: list = []

        async def fake_scan(cfg, profile_name=None, **kwargs):
            calls.append(kwargs.get("only_profiles"))
            class Result:
                received = new = changed = 0
                skipped: list = []
                paused: list = []
                evaluations: list = []
                offers: list = []
                by_profile: dict = {}
            return Result()

        async def fake_resume(*args, **kwargs):
            return 0

        notifier = Notifier(config, store, sender=FakeSender())
        with mock.patch.object(daemon, "scan", fake_scan), mock.patch.object(daemon, "resume_paused", fake_resume):
            asyncio.run(daemon.run_cycle(config, fixtures=[FIXTURES / "avito_search.html"],
                                         notifier=notifier, verbose=False, force=False))
            self.assertEqual(calls, [])
            asyncio.run(daemon.run_cycle(config, fixtures=[FIXTURES / "avito_search.html"],
                                         notifier=notifier, verbose=False, force=True))
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(calls[0]), len(config.profiles))
        tmp.cleanup()


class TestDetailPersistence(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(pathlib.Path(self.tmp.name) / "detail.sqlite3")
        self.store.init()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_enrichment_survives_plain_card_reread(self):
        detailed = Offer(source="avito", external_id="42", url="", title="Ноутбук HP",
                         price=20000, description="полное описание", params="Процессор: i5",
                         seller="Продавец", condition="like_new", views_total=100,
                         views_today=3, details_at=utcnow(), observed_at=utcnow())
        self.store.upsert_offer(detailed)
        self.assertEqual(self.store.detailed_ids("avito", ["42"]), {"42"})

        # Следующий цикл: в выдаче только заголовок и цена, полей карточки нет.
        plain = Offer(source="avito", external_id="42", url="", title="Ноутбук HP",
                      price=20000, observed_at=utcnow())
        _id, changed, is_new = self.store.upsert_offer(plain)
        self.assertFalse(is_new)
        self.assertFalse(changed)

        loaded = self.store.load_offers(sources=["avito"])[0]
        self.assertEqual(loaded.description, "полное описание")
        self.assertEqual(loaded.seller, "Продавец")
        self.assertEqual(loaded.views_total, 100)
        self.assertEqual(loaded.condition, "like_new")
        self.assertIsNotNone(loaded.details_at)


class TestTechnoCategories(unittest.TestCase):
    def test_detection_table(self):
        cases = {
            "iPhone 13 Pro Max 256 ГБ": "phone",
            "Планшет Apple iPad Air 5 64 ГБ": "tablet",
            "Ноутбук ASUS TUF Gaming A15": "laptop",
            "PlayStation 5 Slim 1 ТБ": "console",
            "GTA 6 для PlayStation 5": "game",
            "Sony PlayStation 4 + 196 игры в комплекте": "console",
            "Покупка любых игр на PS4 PS5": "game",
            "Любые игры на Xbox": "game",
            "Ps4 pro прошитая с играми": "console",
            "Call of Duty: Modern Warfare 4 PS5, EA Play": "game",
            "Игровой ноутбук ASUS TUF": "laptop",
            "Подписка PS Plus 12 месяцев": "game",
            "Телевизор Samsung 55 QLED": "tv",
            "Монитор AOC 24G2SPAE": "monitor",
            "Наушники Sony WH-1000XM5": "audio",
            "Apple Watch Series 8 45 мм": "watch",
            "Фотоаппарат Canon EOS R6": "camera",
            "Принтер HP LaserJet Pro": "printer",
            "Роутер Keenetic Giga": "network",
            "Системный блок Ryzen 5 5600": "desktop",
            "Клавиатура Logitech G Pro X": "peripheral",
            "MSI GeForce RTX 3060 Ti": "gpu",
        }
        for title, expected in cases.items():
            self.assertEqual(detect_category(title), expected, title)

    def test_phone_specs(self):
        offer = Offer(source="t", external_id="1", url="", title="Samsung Galaxy S21 Ultra 12/256",
                      price=20000, observed_at=utcnow())
        offer.category = detect_category(offer.title)
        extract_specs(offer)
        self.assertEqual(offer.category, "phone")
        self.assertEqual(offer.spec("storage_gb"), "256")
        self.assertEqual(offer.spec("ram_gb"), "12")
        self.assertTrue((offer.variant_key or "").startswith("phone|samsung|galaxy s21 ultra|"))

    def test_console_tv_camera_network_keys(self):
        samples = {
            "PlayStation 5 Slim 1 ТБ": ("console|sony|playstation 5 slim|1024", "model", "PlayStation 5 Slim"),
            "Телевизор Samsung 55\" QLED 4K": ("tv|samsung|55|3840x2160|qled", "screen_in", "55"),
            "Фотоаппарат Canon EOS R6 байонет RF": ("camera|canon|eos r6|rf", "mount", "RF"),
            "Роутер Keenetic Giga Wi-Fi 6": ("network|keenetic|giga|6", "wifi", "6"),
        }
        for title, (key, field_name, value) in samples.items():
            offer = Offer(source="t", external_id="1", url="", title=title, price=10000,
                          observed_at=utcnow())
            offer.category = detect_category(title)
            extract_specs(offer)
            self.assertEqual(offer.variant_key, key, title)
            self.assertEqual(offer.spec(field_name), value, title)

    def test_no_cross_category_comparables(self):
        offers = []
        for title, price in (("iPhone 13 128 ГБ", 40000), ("Планшет Apple iPad Air 5 64 ГБ", 30000)):
            offer = Offer(source="t", external_id=title, url="", title=title, price=price,
                          observed_at=utcnow())
            offer.category = detect_category(title)
            extract_specs(offer)
            offers.append(offer)
        self.assertNotEqual(offers[0].variant_key.split("|")[0], offers[1].variant_key.split("|")[0])

    def test_profiles_cover_all_categories(self):
        from parser.categories import ALL

        config = load_config(ROOT / "config.yaml")
        names = [profile["name"] for profile in config.profiles]
        self.assertEqual(len(names), len(set(names)))
        categories = [profile.get("category") for profile in config.profiles]
        self.assertEqual(len(categories), len(set(categories)))
        for profile in config.profiles:
            self.assertIn(profile.get("category"), ALL, profile["name"])
            self.assertTrue(profile.get("query") or profile.get("category_slug"), profile["name"])


class TestSlowMath(unittest.TestCase):
    def test_wide_spread_kills_median(self):
        config = load_config(ROOT / "config.yaml")
        profile = config.profile("Ноутбуки до 70k")
        target = make_offer("Ноутбук HP ProBook 640 G2", 20000,
                            brand="HP", model="ProBook", cpu="i5-6200u", ram_gb=8, storage_gb=512)
        target.variant_key = "hp|probook|i5-6200u|8|512"
        pool = [target]
        prices = [20000, 22000, 24000, 26000, 70000, 75000, 80000, 85000]
        for index, price in enumerate(prices):
            item = make_offer("Ноутбук HP ProBook 640 G2", price,
                              brand="HP", model="ProBook", cpu="i5-6200u", ram_gb=8, storage_gb=512)
            item.external_id = f"x{index}"
            item.variant_key = "hp|probook|i5-6200u|8|512"
            pool.append(item)
        result = evaluate(target, pool, config, profile)
        self.assertFalse(result.stats.enough_data)
        self.assertEqual(result.verdict, "unverified")
        self.assertTrue(any("разные товары" in note for note in result.stats.notes))


if __name__ == "__main__":
    unittest.main()
