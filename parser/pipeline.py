"""Сбор и расчёт: единственный вход для CLI и планировщика."""

import asyncio
import pathlib
import sys
from typing import Iterable, Optional

from .adapters import (
    CircuitBreaker,
    FetchError,
    FixtureFetcher,
    PlaywrightFetcher,
    SourceError,
    SourcePaused,
    build_adapter,
)
from .adapters.stealth import StealthFetcher
from .categories import build_variant_key as category_variant_key
from .config import Config
from .dedup import dedupe_batch, mark_own
from .evaluate import evaluate
from .item_page import apply_item_page
from .models import Evaluation, Offer, utcnow
from .normalize import extract_specs, is_part_listing
from .photos import build_reader as build_photo_reader
from .store import Store


class ScanResult:
    def __init__(self) -> None:
        self.received = 0
        self.new = 0
        self.changed = 0
        self.skipped: list[str] = []
        self.paused: list[str] = []
        self.evaluations: list[Evaluation] = []
        self.offers: list[Offer] = []
        self.by_profile: dict[str, list[Evaluation]] = {}

    def as_dict(self) -> dict:
        return {
            "received": self.received,
            "new": self.new,
            "changed": self.changed,
            "skipped": self.skipped,
            "paused": self.paused,
            "offers": len(self.offers),
            "evaluations": len(self.evaluations),
        }


def passes_profile(offer: Offer, profile: dict, parts_regex: str) -> tuple[bool, Optional[str]]:
    category = profile.get("category")
    if category and offer.category and offer.category != category:
        return False, f"другая категория: {offer.category}"

    if offer.price is not None:
        low = profile.get("price_min")
        high = profile.get("price_max")
        if low is not None and offer.price < float(low):
            return False, "ниже бюджета"
        if high is not None and offer.price > float(high):
            return False, "выше бюджета"

    blob = " ".join(filter(None, [offer.title, offer.params, offer.description])).lower()
    for word in profile.get("exclude_words") or []:
        if str(word).lower() in blob:
            return False, f"стоп-слово: {word}"
    for word in profile.get("require_words") or []:
        if str(word).lower() not in blob:
            return False, f"нет обязательного слова: {word}"

    if offer.is_part or is_part_listing(offer, parts_regex):
        return False, "запчасть или услуга"
    return True, None


def _resolve(path_value: Optional[str], base_dir) -> Optional[str]:
    if not path_value:
        return None
    path = pathlib.Path(str(path_value))
    return str(path if path.is_absolute() else pathlib.Path(base_dir) / path)


def _fetcher_for(source_name: str, source_cfg: dict, fixtures: Optional[list[pathlib.Path]],
                 headless: bool, base_dir=None, captcha_cfg: Optional[dict] = None):
    if fixtures:
        return FixtureFetcher(fixtures)

    browser_cfg = source_cfg.get("browser") or {}
    if browser_cfg:
        headless_flag = bool(browser_cfg.get("headless", True)) if headless else False
        return StealthFetcher(
            user_data_dir=_resolve(browser_cfg.get("user_data_dir"), base_dir),
            headless=headless_flag,
            channel=browser_cfg.get("channel"),
            proxy=browser_cfg.get("proxy") or None,
            warmup_url=browser_cfg.get("warmup_url"),
            warmup=bool(browser_cfg.get("warmup", True)),
            humanize=bool(browser_cfg.get("humanize", True)),
            captcha_retries=int(browser_cfg.get("captcha_retries", 1)),
            captcha_cfg=captcha_cfg,
            wait_for_selector=browser_cfg.get("wait_for"),
            wait_for_ms=int(browser_cfg.get("wait_for_ms", 8000)),
        )

    storage = _resolve(source_cfg.get("storage_state"), base_dir) if source_cfg.get("storage_state") else None
    return PlaywrightFetcher(storage_state=storage, headless=headless)


def profile_pool(store: Store, profile: dict) -> list[Offer]:
    """Выборка профиля: источники плюс своя категория, если она задана.

    У строк, собранных до появления категорий, поле пустое. Пересобираем их
    из заголовка: иначе они попадают во все профили сразу и портят медиану
    чужими характеристиками.
    """
    pool = store.load_offers(sources=profile.get("sources"))
    category = profile.get("category")
    if not category:
        return pool
    selected: list[Offer] = []
    for offer in pool:
        if offer.category is None:
            extract_specs(offer)
        if offer.category == category:
            selected.append(offer)
    return selected


async def scan(
    config: Config,
    profile_name: Optional[str] = None,
    source_names: Optional[Iterable[str]] = None,
    fixtures: Optional[list[pathlib.Path]] = None,
    headless: bool = True,
    max_pages_override: Optional[int] = None,
    only_profiles: Optional[Iterable[str]] = None,
) -> ScanResult:
    store = Store(config.db_path())
    store.init()
    result = ScanResult()

    if profile_name:
        profiles = [config.profile(profile_name)]
    elif only_profiles:
        profiles = [config.profile(name) for name in only_profiles]
    else:
        profiles = config.profiles
    if not profiles:
        raise SourceError("нет активных профилей поиска")

    own_cfg = config.get("own_listings") or {}
    parts_regex = str(config.data.get("parts_regex") or "")
    photo_reader = build_photo_reader(config.get("photos"))
    fetchers: dict[str, object] = {}

    for profile in profiles:
        for source_name in profile.get("sources") or []:
            if source_names and source_name not in list(source_names):
                continue
            source_cfg = config.source(source_name)
            if not source_cfg:
                result.skipped.append(f"{source_name}: нет настроек источника")
                continue
            if not source_cfg.get("enabled", True):
                result.skipped.append(f"{source_name}: отключён в конфигурации")
                continue

            state = store.get_source_state(source_name)
            if not state.get("enabled", 1):
                reason = state.get("paused_reason") or "нет причины"
                result.paused.append(f"{source_name}: {reason}")
                continue

            limit = int(source_cfg.get("max_errors_before_pause", 3))
            breaker = CircuitBreaker(limit, float(source_cfg.get("cooldown_min", 45)) * 60)
            pages = int(max_pages_override or source_cfg.get("max_pages", 1))
            fetcher = None if fixtures else fetchers.get(source_name)
            if fetcher is None:
                fetcher = _fetcher_for(source_name, source_cfg, fixtures, headless, config.base_dir,
                                       config.get("captcha"))
                if not fixtures:
                    # Браузер один на источник: профилей много, а запуск
                    # Chrome стоит секунды и лишний трафик заметности.
                    fetchers[source_name] = fetcher
            adapter_cfg = dict(source_cfg)
            if fixtures:
                # Сохранённые страницы — не сеть: пауза между запросами здесь
                # только растягивает тесты и ручные прогоны.
                adapter_cfg["min_interval_sec"] = 0
                adapter_cfg["jitter_sec"] = 0
            adapter = build_adapter(source_name, adapter_cfg, fetcher)

            try:
                batch: list[Offer] = []
                paused_url: Optional[str] = None
                for page in range(1, pages + 1):
                    if breaker.is_open:
                        result.paused.append(f"{source_name}: пауза ещё {breaker.retry_in} с")
                        break
                    try:
                        offers = await adapter.fetch_page(profile, page)
                    except SourcePaused as exc:
                        paused_url = adapter.page_url(profile, page)
                        store.set_source_paused(
                            source_name,
                            str(exc),
                            probe_in_min=int(source_cfg.get("paused_probe_min", 30)),
                            url=paused_url,
                        )
                        store.log_event("source_paused", payload={"source": source_name, "reason": str(exc)})
                        result.paused.append(f"{source_name}: {exc}")
                        break
                    except FetchError as exc:
                        store.note_source_error(source_name, limit)
                        store.log_event("source_error", payload={"source": source_name, "error": str(exc)})
                        if breaker.failure():
                            result.paused.append(f"{source_name}: серия ошибок ({exc})")
                            break
                        continue
                    except SourceError as exc:
                        store.note_source_error(source_name, limit)
                        result.skipped.append(f"{source_name}: {exc}")
                        break

                    breaker.success()
                    store.note_source_ok(source_name)
                    if not offers:
                        break
                    batch.extend(offers)
            finally:
                if fixtures:
                    await fetcher.close()
                elif sys.exc_info()[0] is not None:
                    # Исключение выше: не оставляем браузер висеть.
                    await fetcher.close()
                    fetchers.pop(source_name, None)

            prepared: list[Offer] = []
            for offer in batch:
                extract_specs(offer)
                mark_own(offer, own_cfg)
                ok, why = passes_profile(offer, profile, parts_regex)
                if not ok:
                    result.skipped.append(f"{offer.title[:40]}: {why}")
                    continue
                if photo_reader is not None and offer.images:
                    conflicts = await asyncio.to_thread(photo_reader.read_offer, offer)
                    if conflicts:
                        store.log_event(
                            "spec_conflict",
                            None,
                            {"offer": offer.key, "conflicts": conflicts[:5]},
                        )
                        offer.variant_key = category_variant_key(offer.category, offer.specs)
                prepared.append(offer)

            # Глубокое чтение карточки: характеристики, состояние, продавец,
            # просмотры. Только для короткого списка кандидатов и только в
            # сети — фикстуры остаются мгновенными.
            details_cfg = source_cfg.get("deep_read") or {}
            if not fixtures and details_cfg.get("enabled") and hasattr(adapter, "fetch_item"):
                budget = max(0, int(details_cfg.get("max_per_cycle", 0)))
                known = store.detailed_ids(source_name, [o.external_id for o in prepared])
                candidates = [
                    o for o in prepared
                    if o.external_id not in known and not o.details_at and not o.description
                ]
                candidates.sort(key=lambda o: (o.price is None, o.price or 0))
                for offer in candidates[:budget]:
                    try:
                        details = await adapter.fetch_item(offer)
                    except SourcePaused as exc:
                        probe = int(source_cfg.get("paused_probe_min", 30))
                        store.set_source_paused(
                            source_name, str(exc), probe_in_min=probe, url=offer.url
                        )
                        store.log_event(
                            "source_paused", payload={"source": source_name, "reason": str(exc)}
                        )
                        result.paused.append(f"{source_name}: {exc}")
                        break
                    except (FetchError, SourceError) as exc:
                        store.note_source_error(source_name, limit)
                        store.log_event(
                            "item_error",
                            payload={"source": source_name, "url": offer.url, "error": str(exc)},
                        )
                        break
                    if details is None:
                        continue
                    conflicts = apply_item_page(offer, details)
                    if conflicts:
                        store.log_event(
                            "spec_conflict",
                            None,
                            {"offer": offer.key, "conflicts": conflicts[:5]},
                        )
                    store.log_event(
                        "item_read", None, {"offer": offer.key, "views": offer.views_total}
                    )

            prepared = dedupe_batch(prepared)
            result.received += len(batch)

            for offer in prepared:
                _, changed, is_new = store.upsert_offer(offer)
                if is_new:
                    result.new += 1
                elif changed:
                    result.changed += 1
                store.log_event("offer_seen", offer.db_id, {"source": offer.source, "changed": changed})

            result.offers.extend(prepared)

        pool = profile_pool(store, profile)
        profile_evaluations: list[Evaluation] = []
        for offer in pool:
            evaluation = evaluate(offer, pool, config, profile)
            if evaluation.verdict != "skip" or evaluation.score is not None:
                profile_evaluations.append(evaluation)
        result.evaluations.extend(profile_evaluations)
        result.by_profile[str(profile.get("name"))] = profile_evaluations

    for cached in fetchers.values():
        try:
            await cached.close()
        except Exception:
            pass

    result.evaluations.sort(
        key=lambda e: (e.verdict == "buy", e.verdict == "watch", e.profit or 0),
        reverse=True,
    )
    store.log_event("scan_done", payload=result.as_dict())
    return result


async def probe_source(config: Config, name: str) -> bool:
    """Проверка одной страницей: снята ли защита. Ничего не пишет в базу."""
    source_cfg = config.source(name)
    if not source_cfg:
        return False
    fetcher = _fetcher_for(name, source_cfg, None, True, config.base_dir, config.get("captcha"))
    profile = config.profiles[0] if config.profiles else {}
    try:
        adapter = build_adapter(name, source_cfg, fetcher)
        await adapter.fetch_page(profile, 1)
        return True
    except SourcePaused:
        return False
    except Exception:
        return False
    finally:
        try:
            await fetcher.close()
        except Exception:
            pass


def report_rows(result: ScanResult, limit: int = 20) -> list[dict]:
    rows = []
    for evaluation in result.evaluations[:limit]:
        offer = evaluation.offer
        rows.append(
            {
                "verdict": evaluation.verdict,
                "title": offer.title[:64],
                "price": offer.price,
                "sale": evaluation.expected_sale,
                "profit": evaluation.profit,
                "margin": evaluation.margin_pct,
                "score": evaluation.score,
                "confidence": evaluation.confidence,
                "n": evaluation.stats.n if evaluation.stats else 0,
                "source": offer.source,
                "url": offer.url,
                "missing": evaluation.missing,
                "reasons": evaluation.reasons,
            }
        )
    return rows
