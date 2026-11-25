"""Проверки приёмочных сценариев из ТЗ §19 на фикстурах."""

import asyncio
import copy
import pathlib
import tempfile
import unittest

from parser.adapters.avito import parse_search_page
from parser.adapters.dns_util import parse_search_page as parse_dns
from parser.config import Config, load_config
from parser.dedup import dedupe_batch, mark_own
from parser.evaluate import evaluate
from parser.normalize import extract_specs, is_part_listing
from parser.pipeline import passes_profile, scan
from parser.store import Store

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(ROOT / "config.yaml")
        self.source_cfg = self.config.source("avito")
        raw = copy.deepcopy(self.config.data)
        self.tmp = tempfile.TemporaryDirectory()
        raw["database"] = str(pathlib.Path(self.tmp.name) / "test.sqlite3")
        self.temp_config = Config(raw, base_dir=pathlib.Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def parsed(self):
        offers = parse_search_page(read("avito_search.html"), self.source_cfg)
        parts_regex = str(self.config.data["parts_regex"])
        own = self.config.get("own_listings")
        for offer in offers:
            extract_specs(offer)
            mark_own(offer, own)
            offer.is_part = is_part_listing(offer, parts_regex)
        return offers


class TestParsing(Base):
    def test_all_items_found(self):
        self.assertEqual(len(self.parsed()), 10)

    def test_card_image_extracted(self):
        html = """
        <div data-marker="item" data-item-id="7777777777">
          <a data-marker="item-title" href="/moskva/noutbuk_7777777777" title="MacBook Air M1">MacBook Air M1</a>
          <span data-marker="item-price"><meta itemprop="price" content="30000">30 000 ₽</span>
          <img itemprop="image" src="https://c70.img.avito.st/image/1/1.abc">
        </div>
        """
        offers = parse_search_page(html, self.source_cfg)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0].image, "https://c70.img.avito.st/image/1/1.abc")

    def test_image_missing_stays_none(self):
        offers = {o.external_id: o for o in self.parsed()}
        self.assertIsNone(offers["3111111111"].image)

    def test_unknown_battery_is_absent_not_zero(self):
        offers = {o.external_id: o for o in self.parsed()}
        lenovo = offers["3222222222"]
        self.assertNotIn("battery_wear_pct", lenovo.specs)
        self.assertEqual(lenovo.spec("battery_wear_pct"), None)
        macbook = offers["3111111111"]
        self.assertEqual(macbook.spec("battery_wear_pct"), "92")
        self.assertEqual(macbook.spec("battery_cycles"), "74")

    def test_specs_have_provenance(self):
        offers = {o.external_id: o for o in self.parsed()}
        cpu = offers["3111111111"].specs["cpu"]
        self.assertEqual(cpu.value, "m1")
        self.assertIn(cpu.provenance, ("params", "title", "description"))
        self.assertTrue(cpu.fragment)

    def test_intel_model_not_truncated(self):
        offers = {o.external_id: o for o in self.parsed()}
        self.assertEqual(offers["3222222222"].spec("cpu"), "i5-10210u")
        self.assertEqual(offers["3222222222"].spec("cpu_gen"), "10")
        dns = parse_dns(read("dns_util.html"), self.config.source("dns_util"))
        for offer in dns:
            extract_specs(offer)
        self.assertEqual(dns[1].spec("cpu"), "i5-1135g7")
        self.assertEqual(dns[1].spec("cpu_gen"), "11")

    def test_parts_and_own_flagged(self):
        offers = {o.external_id: o for o in self.parsed()}
        self.assertTrue(offers["3333333333"].is_part)
        self.assertTrue(offers["3555555555"].is_own)
        self.assertFalse(offers["3111111111"].is_part)

    def test_dns_parse(self):
        items = parse_dns(read("dns_util.html"), self.config.source("dns_util"))
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].price, 34999)
        self.assertEqual(items[0].external_id, "3001234")


class TestDedup(Base):
    def test_repost_removed(self):
        offers = self.parsed()
        unique = dedupe_batch(offers)
        self.assertEqual(len(unique), 9)
        ids = {o.external_id for o in unique}
        self.assertNotIn("3111111199", ids)

    def test_profile_filters(self):
        profile = self.config.profile("Ноутбуки до 70k")
        parts_regex = str(self.config.data["parts_regex"])
        offers = {o.external_id: o for o in self.parsed()}
        self.assertTrue(passes_profile(offers["3111111111"], profile, parts_regex)[0])
        self.assertFalse(passes_profile(offers["3333333333"], profile, parts_regex)[0])
        self.assertFalse(passes_profile(offers["3444444444"], profile, parts_regex)[0])


class TestCatalogSources(Base):
    def test_sitilink_fixture(self):
        from parser.adapters.catalog import parse_catalog_page

        items = parse_catalog_page(read("sitilink_util.html"), self.config.source("sitilink_util"), "sitilink_util")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].price, 28990)
        self.assertEqual(items[0].external_id, "7700123")

    def test_mvideo_fixture_and_specs(self):
        from parser.adapters.catalog import parse_catalog_page

        items = parse_catalog_page(read("mvideo_util.html"), self.config.source("mvideo_util"), "mvideo_util")
        self.assertEqual(len(items), 2)
        for item in items:
            extract_specs(item)
        self.assertEqual(items[0].spec("cpu"), "i5-1235u")
        self.assertEqual(items[1].spec("ram_gb"), "8")
        self.assertEqual(items[1].price, 33999)

    def test_ingest_recognises_new_sources(self):
        from parser.ingest import detect_source

        self.assertEqual(detect_source(read("sitilink_util.html")), "sitilink_util")
        self.assertEqual(detect_source(read("mvideo_util.html")), "mvideo_util")
        self.assertEqual(detect_source(read("avito_search.html")), "avito")


class TestEvaluation(Base):
    def _pool(self):
        offers = []
        for offer in dedupe_batch(self.parsed()):
            ok, _ = passes_profile(
                offer, self.config.profile("Ноутбуки до 70k"), str(self.config.data["parts_regex"])
            )
            if ok:
                offers.append(offer)
        return offers

    def test_comparables_exclude_own_parts_placeholder(self):
        pool = self._pool()
        target = next(o for o in pool if o.external_id == "3111111111")
        evaluation = evaluate(target, pool, self.config, self.config.profile("Ноутбуки до 70k"))
        self.assertEqual(evaluation.stats.n, 4)
        titles = [o.external_id for o in pool if o.price and o.price < 3000]
        self.assertEqual(titles, [])

    def test_low_sample_gives_low_confidence(self):
        pool = self._pool()
        lenovo = next(o for o in pool if o.external_id == "3222222222")
        evaluation = evaluate(lenovo, pool, self.config, self.config.profile("Ноутбуки до 70k"))
        self.assertEqual(evaluation.stats.n, 0)
        self.assertEqual(evaluation.verdict, "unverified")
        self.assertLessEqual(evaluation.confidence, 65)

    def test_profit_calculated_in_decimal(self):
        pool = self._pool()
        target = next(o for o in pool if o.external_id == "3111111111")
        evaluation = evaluate(target, pool, self.config, self.config.profile("Ноутбуки до 70k"))
        self.assertIsNotNone(evaluation.profit)
        self.assertGreater(evaluation.profit, 0)
        self.assertGreater(evaluation.max_buy, 0)
        self.assertEqual(evaluation.missing, [])

    def test_comparables_stay_in_region(self):
        """Набережные Челны и Москва — разные рынки, общая медиана врёт."""
        from parser.models import Offer

        raw = copy.deepcopy(self.config.data)
        raw["evaluation"]["comparables"]["min_sample"] = 1
        cfg = Config(raw, base_dir=pathlib.Path(self.tmp.name))

        def make(external_id: str, price: int, region: str) -> Offer:
            offer = Offer(
                source="avito",
                external_id=external_id,
                url="",
                title="MacBook Air M1 8/256",
                price=price,
                condition="used",
                region=region,
                params='Ноутбук, 13.3", Apple M1, 8 ГБ, 256 ГБ SSD',
            )
            return extract_specs(offer)

        target = make("1", 35000, "Набережные Челны")
        local = make("2", 40000, "Набережные Челны")
        capital = make("3", 60000, "Москва")

        evaluation = evaluate(target, [target, local, capital], cfg, cfg.profile("Ноутбуки до 70k"))

        self.assertEqual(evaluation.stats.n, 1)
        self.assertIn("Набережные Челны", " ".join(evaluation.reasons))


class TestCategories(Base):
    """Категории не должны попадать в аналоги друг друга."""

    def _offer(self, title: str, price: int) -> object:
        from parser.models import Offer

        return extract_specs(
            Offer(source="avito", external_id=title[:8], url="", title=title, price=price)
        )

    def test_detection(self):
        from parser.categories import detect_category

        self.assertEqual(detect_category("Ноутбук Acer Aspire 5"), "laptop")
        self.assertEqual(detect_category("Монитор Dell 27"), "monitor")
        self.assertEqual(detect_category("Видеокарта RTX 3060"), "gpu")
        self.assertEqual(detect_category("Оперативная память DDR4 16GB"), "ram")
        self.assertEqual(detect_category("Накопитель NVMe 512"), "ssd")
        self.assertEqual(detect_category("Материнская плата B550"), "motherboard")
        self.assertIsNone(detect_category("просто железо"))

    def test_unknown_category_keeps_laptop_specs(self):
        # В заголовке нет слова «ноутбук»: категория остаётся неизвестной,
        # профиль её не отбрасывает, разбор идёт по ноутбучной схеме.
        offer = self._offer("HP ProBook 640 G2 i5-6200U/8/512 SSD", 10000)
        self.assertIsNone(offer.category)
        self.assertEqual(offer.spec("cpu"), "i5-6200u")

    def test_gpu_specs_and_key(self):
        offer = self._offer("Видеокарта MSI GeForce RTX 3060 12 ГБ GDDR6", 20000)
        self.assertEqual(offer.category, "gpu")
        self.assertEqual(offer.spec("gpu_model"), "rtx-3060")
        self.assertEqual(offer.spec("vram_gb"), "12")
        self.assertEqual(offer.variant_key, "gpu|msi|rtx-3060|12")

    def test_monitor_specs_and_key(self):
        offer = self._offer('Монитор Dell 27" 2560x1440 144Hz IPS', 15000)
        self.assertEqual(offer.category, "monitor")
        self.assertEqual(offer.spec("screen_in"), "27")
        self.assertEqual(offer.spec("resolution"), "2560x1440")
        self.assertEqual(offer.spec("refresh_hz"), "144")
        self.assertEqual(offer.variant_key, "monitor|dell|27|2560x1440|144")

    def test_ram_key(self):
        offer = self._offer("Оперативная память Kingston DDR4 16GB 3200MHz", 4000)
        self.assertEqual(offer.category, "ram")
        self.assertEqual(offer.spec("ram_gb"), "16")
        self.assertEqual(offer.variant_key, "ram|ddr4|16|3200")

    def test_ssd_key(self):
        offer = self._offer("Накопитель NVMe Samsung 980 512GB", 3500)
        self.assertEqual(offer.category, "ssd")
        self.assertEqual(offer.spec("storage_gb"), "512")
        self.assertEqual(offer.variant_key, "ssd|512|nvme")

    def test_categories_do_not_share_comparables(self):
        laptop = self._offer("Ноутбук Acer Aspire 5 i5-1135G7 8/512", 30000)
        monitor = self._offer('Монитор Dell 27" 2560x1440 144Hz IPS', 30000)
        self.assertNotEqual(laptop.variant_key, monitor.variant_key)

        profile = self.config.profile("Ноутбуки до 70k")
        evaluation = evaluate(laptop, [laptop, monitor], self.config, profile)
        # Монитор не должен попасть в аналоги ноутбука: остаётся только сам ноутбук.
        self.assertEqual(evaluation.stats.n, 0)

    def test_profile_rejects_other_category(self):
        monitor = self._offer('Монитор Dell 27" 2560x1440 144Hz IPS', 15000)
        ok, why = passes_profile(monitor, self.config.profile("Ноутбуки до 70k"),
                                 str(self.config.data["parts_regex"]))
        self.assertFalse(ok)
        self.assertIn("категория", why)


class TestPipeline(Base):
    def test_scan_twice_is_idempotent(self):
        first = asyncio.run(
            scan(self.temp_config, fixtures=[FIXTURES / "avito_search.html"], source_names=["avito"])
        )
        self.assertGreaterEqual(first.new, 1)
        store = Store(self.temp_config.db_path())
        offer = next(o for o in store.load_offers() if o.external_id == "3111111111")
        self.assertEqual(store.snapshot_count(offer.db_id), 1)

        second = asyncio.run(
            scan(self.temp_config, fixtures=[FIXTURES / "avito_search.html"], source_names=["avito"])
        )
        self.assertEqual(second.new, 0)
        self.assertEqual(second.changed, 0)
        offers = store.load_offers()
        self.assertEqual(len([o for o in offers if o.external_id == "3111111111"]), 1)
        self.assertEqual(store.snapshot_count(offer.db_id), 1)

    def test_blocked_page_pauses_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocked = pathlib.Path(tmp) / "blocked.html"
            blocked.write_text("<html><body>Подтвердите, что вы не робот</body></html>", encoding="utf-8")
            with self.assertRaises(Exception) as ctx:
                parse_search_page(blocked.read_text(encoding="utf-8"), self.source_cfg)
            self.assertIn("проверки", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
