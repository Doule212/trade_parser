"""Аналоги, медиана, экономика и рейтинг.

Деньги считаются кодом в десятичной арифметике; модель сюда не допускается
(ТЗ §124). Недостаток данных не компенсируется высоким баллом (ТЗ §114).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from statistics import median
from typing import Iterable, Optional

from .models import Evaluation, MarketStats, Offer, utcnow
from .categories import CRITICAL, FIELD_LABELS, LAPTOP

D = Decimal
MONEY = D("0.01")


def money(value: float | Decimal | int) -> Decimal:
    return D(str(value)).quantize(MONEY, rounding=ROUND_HALF_UP)


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _fresh(offer: Offer, window_days: int) -> bool:
    stamp = _parse_time(offer.observed_at)
    if stamp is None:
        return True
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp >= datetime.now(timezone.utc) - timedelta(days=window_days)


def _price(offer: Offer) -> Optional[Decimal]:
    if offer.price is None or offer.price <= 0:
        return None
    return D(offer.price)


def base_pool(offers: Iterable[Offer], config, window_days: int) -> list[Offer]:
    """Выборка, пригодная для сравнения: без своих, запчастей, услуг и протухших."""
    placeholder_cfg = config.get("placeholder") or {}
    min_price = D(str(placeholder_cfg.get("min_price_rub", 3000)))
    pool = []
    for offer in offers:
        if offer.is_own or offer.is_part:
            continue
        price = _price(offer)
        if price is None or price < min_price:
            continue
        if not _fresh(offer, window_days):
            continue
        pool.append(offer)
    return pool


def drop_placeholders(offers: list[Offer], config) -> list[Offer]:
    """Цена-заглушка не должна формировать рынок (ТЗ §279)."""
    if not offers:
        return []
    cfg = config.get("placeholder") or {}
    factor = D(str(cfg.get("suspicious_discount", 0.35)))
    prices = [D(o.price) for o in offers if o.price]
    if not prices:
        return offers
    approx = median(prices)
    threshold = approx * factor
    return [o for o in offers if o.price and D(o.price) >= threshold]


def _region_key(value: Optional[str]) -> str:
    return " ".join((value or "").lower().replace("ё", "е").split())


def _informative(key: str) -> int:
    """Сколько полей в ключе реально заполнено, не считая категории."""
    return sum(1 for part in key.split("|")[1:] if part not in ("-", ""))


PREFIXED_KEYS = {
    "gpu", "monitor", "ram", "ssd", "mb", "cpu",
    "phone", "tablet", "console", "game", "tv", "audio", "camera", "watch",
    "printer", "network", "desktop", "peripheral",
}


def _loose_key(key: str) -> str:
    """Ключ группы пошире: без последнего поля для категорий с префиксом.

    У ноутбука остаются бренд и модель; у телефона — бренд, модель и память;
    у телевизора — бренд и диагональ. Расширять до одного бренда нельзя:
    iPhone 11 и iPhone 15 — разные товары.
    """
    parts = key.split("|")
    if parts[0] in PREFIXED_KEYS:
        return "|".join(parts[:-1])
    return "|".join(parts[:2])


def select_comparables(offer: Offer, pool: list[Offer], config) -> tuple[list[Offer], bool, list[str], bool]:
    """Возвращает (аналоги, расширена ли группа, заметки, смешаны ли состояния)."""
    notes: list[str] = []
    comp_cfg = config.get("comparables") or (config.get("evaluation") or {}).get("comparables") or {}
    min_sample = int(comp_cfg.get("min_sample", 5))
    match_region = bool(comp_cfg.get("match_region", True))

    # Ключ без единой характеристики («-|-|-|-|-») сгруппирует все неопознанные
    # карточки в один «рынок». Это хуже, чем честное «аналогов нет».
    if offer.variant_key and _informative(offer.variant_key) == 0:
        notes.append("характеристик нет: аналоги не считаются")
        return [], False, notes, False

    def is_self(candidate: Offer) -> bool:
        return candidate is offer or (
            candidate.source == offer.source and candidate.external_id == offer.external_id
        )

    others = [o for o in pool if not is_self(o)]
    same_all = [
        o for o in others if o.variant_key and offer.variant_key and o.variant_key == offer.variant_key
    ]
    same_all = drop_placeholders(same_all, config)

    # Рынок сравнивается внутри города: Набережные Челны и Москва — разные рынки,
    # общая медиана по стране даёт ложную выгоду там, где её нет (ТЗ §97).
    if match_region and offer.region:
        key = _region_key(offer.region)
        same_region = [o for o in same_all if _region_key(o.region) == key]
        if len(same_region) >= min_sample:
            same_all = same_region
            notes.append(f"регион {offer.region}: аналогов {len(same_region)}")
        elif same_region:
            notes.append(
                f"в регионе {offer.region} аналогов мало: {len(same_region)}, группа по стране"
            )
        else:
            notes.append(f"в регионе {offer.region} аналогов нет, группа по стране")

    exact = [o for o in same_all if offer.condition and o.condition == offer.condition]
    if offer.condition and len(exact) >= 3:
        return exact, False, notes, False

    mixed = True
    if offer.condition and exact:
        notes.append(
            f"аналогов с состоянием «{offer.condition}» мало: {len(exact)}, группа смешана"
        )
    elif offer.condition is None:
        notes.append("состояние предложения не указано, группа смешана")

    if len(same_all) >= min_sample or not offer.variant_key:
        if len(same_all) < min_sample:
            notes.append(f"аналогов мало: {len(same_all)}")
        return same_all, False, notes, mixed

    loose_key = _loose_key(offer.variant_key)
    if loose_key == offer.variant_key or _informative(loose_key) == 0:
        notes.append(f"аналогов мало: {len(same_all)}")
        return same_all, False, notes, mixed
    loose = [
        o for o in others
        if o.variant_key and o.variant_key != offer.variant_key and _loose_key(o.variant_key) == loose_key
    ]
    loose = drop_placeholders(loose, config)
    if match_region and offer.region:
        key = _region_key(offer.region)
        regional = [o for o in loose if _region_key(o.region) == key]
        if regional:
            loose = regional
    if len(loose) <= len(same_all):
        notes.append(f"аналогов мало: {len(same_all)}")
        return same_all, False, notes, mixed
    notes.append(
        f"группа расширена до модели {loose_key.replace('|', ' ')}: точных аналогов {len(same_all)}"
    )
    return loose, True, notes, True


def market_stats(offer: Offer, comparables: list[Offer], expanded: bool, notes: list[str],
                 max_spread: float = 0.8) -> MarketStats:
    prices = [D(o.price) for o in comparables if o.price]
    if not prices:
        return MarketStats(offer.variant_key or "-", 0, None, None, None,
                           computed_at=utcnow(), expanded=expanded, notes=notes)
    ordered = sorted(prices)
    # TODO: на выборке меньше пяти медиана гуляет от одного объявления.
    # Сейчас спасает только порог 8 в проверке разброса, мелкие группы не решены.
    value = median(ordered)
    # Широкий разброс середины означает, что в группу попали разные товары:
    # медиана по ним — не рынок (замерено на живых группах, порог в конфиге).
    if len(ordered) >= 8 and value:
        q1 = ordered[int(len(ordered) * 0.25)]
        q3 = ordered[int(len(ordered) * 0.75)]
        spread = float((q3 - q1) / value)
        if spread > max_spread:
            notes.append(
                f"разброс цен {spread:.2f} медианы: в группе разные товары, медиана не считается"
            )
            return MarketStats(
                variant_key=offer.variant_key or "-",
                n=len(ordered),
                median=None,
                p25=None,
                p75=None,
                computed_at=utcnow(),
                expanded=expanded,
                notes=notes,
            )
    p25 = ordered[max(0, int(len(ordered) * 0.25) - 1)] if len(ordered) > 1 else ordered[0]
    p75 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.75))]
    return MarketStats(
        variant_key=offer.variant_key or "-",
        n=len(ordered),
        median=float(value),
        p25=float(p25),
        p75=float(p75),
        computed_at=utcnow(),
        expanded=expanded,
        notes=notes,
    )


def condition_factor(offer: Offer, config, mixed: bool) -> tuple[Decimal, Optional[str]]:
    """Поправка к цене продажи.

    Если аналоги подобраны по тому же состоянию, поправка не нужна: медиана уже
    отражает состояние. Поправка нужна только в смешанной группе и считается
    относительно базового «б/у», чтобы не списывать состояние дважды.
    """
    factors = (config.get("evaluation") or {}).get("condition_factors") or {}
    if not mixed:
        return D(1), None
    if offer.condition is None:
        return D(1), "состояние не определено: аналоги смешаны, поправка не применялась"
    base = D(str(factors.get("used", 0.9))) or D(1)
    value = D(str(factors.get(offer.condition, float(base))))
    factor = value / base
    return factor, f"состояние «{offer.condition}»: поправка к смешанной группе ×{float(factor):.3f}"


def compute_economics(offer: Offer, stats: MarketStats, config, profile: dict, mixed: bool = False) -> dict:
    eco = config.get("economics") or {}
    evaluation_cfg = config.get("evaluation") or {}
    buy = _price(offer)
    if buy is None or not stats.enough_data:
        return {}

    factor, note = condition_factor(offer, config, mixed)
    safety = D(str(evaluation_cfg.get("sale_safety_discount", 0.03)))
    sale = money(D(str(stats.median)) * factor * (D(1) - safety))

    fee_pct = D(str(eco.get("marketplace_fee_pct", 0)))
    tax_pct = D(str(eco.get("tax_pct", 0)))
    reserve_pct = D(str(eco.get("return_reserve_pct", 0)))
    packaging = D(str(eco.get("packaging_rub", 0)))
    promo = D(str(eco.get("promo_rub", 0)))
    delivery = D(str(eco.get("delivery_rub", 0)))
    repair = D(str(eco.get("repair_reserve_rub", 0))) if offer.condition in ("worn", "for_parts") else D(0)

    fees = money(sale * fee_pct / D(100))
    tax = money(sale * tax_pct / D(100))
    reserve = money(sale * reserve_pct / D(100))

    costs = money(buy + delivery + packaging + promo + fees + tax + reserve + repair)
    profit = money(sale - costs)
    margin = float((profit / sale * D(100)) if sale else D(0))

    target = D(str(profile.get("target_margin_pct", 15)))
    max_buy = money(
        sale * (D(1) - (fee_pct + tax_pct + reserve_pct) / D(100) - target / D(100))
        - packaging - promo - delivery - repair
    )

    return {
        "sale": float(sale),
        "costs": float(costs),
        "profit": float(profit),
        "margin_pct": round(margin, 2),
        "max_buy": float(max_buy),
        "fees": float(fees),
        "tax": float(tax),
        "reserve": float(reserve),
        "note": note,
    }


def component_scores(offer: Offer, stats: MarketStats, config) -> dict[str, Optional[int]]:
    scores: dict[str, Optional[int]] = {}
    price = _price(offer)

    if stats.median and price:
        discount = (D(str(stats.median)) - price) / D(str(stats.median))
        scores["price"] = int(max(0, min(100, 50 + float(discount) * 250)))
    else:
        scores["price"] = None

    present = set(offer.specs)
    critical = CRITICAL.get(offer.category or LAPTOP, ())
    missing_critical = [key for key in critical if key not in present]
    spec_score = 100 - len(missing_critical) * 25
    if offer.category in (None, LAPTOP):
        if "battery_wear_pct" not in present:
            spec_score -= 10
        if "screen_in" not in present:
            spec_score -= 5
    scores["specs"] = int(max(0, spec_score))

    condition_map = {"new": 100, "like_new": 90, "used": 70, "worn": 45, "for_parts": 10}
    scores["condition"] = condition_map.get(offer.condition, 50)

    seller_score = 80 if offer.seller else 40
    if offer.delivery:
        seller_score += 15
    if offer.region:
        seller_score += 5
    scores["seller"] = int(min(100, seller_score))

    blob = " ".join(filter(None, [offer.title, offer.description, offer.params])).lower()
    scores["warranty"] = 100 if re.search(r"гарант", blob) else 40

    scores["liquidity"] = 90 if stats.n >= 10 else 70 if stats.n >= 5 else 50 if stats.n >= 3 else 30
    return scores


def confidence_of(offer: Offer, stats: MarketStats, scores: dict[str, Optional[int]], config) -> int:
    comp_cfg = (config.get("evaluation") or {}).get("comparables") or {}
    min_sample = int(comp_cfg.get("min_sample", 5))
    value = 100

    if stats.n < 3:
        value -= 35
    elif stats.n < min_sample:
        value -= 20
    if stats.expanded:
        value -= 10
    if offer.condition is None:
        value -= 6

    value -= 12 * len([key for key in CRITICAL.get(offer.category or LAPTOP, ()) if key not in offer.specs])
    if offer.category in (None, LAPTOP):
        if "battery_wear_pct" not in offer.specs:
            value -= 5
        if "screen_in" not in offer.specs:
            value -= 3
    if "defects" in offer.specs:
        value -= 5
    if scores.get("price") is None:
        value -= 20
    return int(max(0, min(100, value)))


def evaluate(offer: Offer, pool: list[Offer], config, profile: dict) -> Evaluation:
    comp_cfg = (config.get("evaluation") or {}).get("comparables") or {}
    window_days = int(comp_cfg.get("window_days", 21))

    usable = base_pool(pool, config, window_days)
    comparables, expanded, notes, mixed = select_comparables(offer, usable, config)
    max_spread = float(comp_cfg.get("max_spread", 0.8))
    stats = market_stats(offer, comparables, expanded, notes, max_spread=max_spread)

    scores = component_scores(offer, stats, config)
    weights = (config.get("evaluation") or {}).get("weights") or {}
    total_weight = sum(int(w) for w in weights.values()) or 1

    score_value = 0.0
    for key, weight in weights.items():
        part = scores.get(key)
        score_value += (part or 0) * int(weight)
    score = int(round(score_value / total_weight)) if stats.enough_data else None

    # Меньше трёх аналогов — рыночной цены нет: считаем вердикт «не проверено»,
    # а не подставляем «медиану» из одной позиции (ТЗ §99).
    econ = compute_economics(offer, stats, config, profile, mixed) if stats.n >= 3 else {}
    confidence = confidence_of(offer, stats, scores, config)

    missing = []
    critical = CRITICAL.get(offer.category or LAPTOP, ())
    for key in critical:
        if key not in offer.specs:
            missing.append(FIELD_LABELS.get(key, key))
    if offer.category in (None, LAPTOP):
        if "battery_wear_pct" not in offer.specs:
            missing.append("износ батареи (не указан)")
        if "screen_in" not in offer.specs:
            missing.append("диагональ экрана")

    reasons: list[str] = []
    if econ:
        reasons.append(
            f"цена {int(offer.price)} против медианы {int(stats.median)} (n={stats.n})"
        )
        if econ.get("note"):
            reasons.append(econ["note"])
    elif stats.n == 0:
        reasons.append("аналогов нет: рыночная цена не определена")
    reasons.extend(notes)
    defects = offer.specs.get("defects")
    if defects is not None:
        reasons.append(f"дефекты по карточке: {defects.value}")

    verdict = "unverified"
    if econ and stats.n >= 3:
        min_profit = float(profile.get("min_profit_rub", 0))
        min_margin = float(profile.get("min_margin_pct", 0))
        if econ["profit"] >= min_profit and econ["margin_pct"] >= min_margin:
            verdict = "buy"
        elif econ["profit"] > 0:
            verdict = "watch"
        else:
            verdict = "skip"

    return Evaluation(
        offer=offer,
        score=score,
        confidence=confidence,
        reasons=reasons,
        missing=missing,
        stats=stats,
        expected_sale=econ.get("sale"),
        profit=econ.get("profit"),
        margin_pct=econ.get("margin_pct"),
        max_buy=econ.get("max_buy"),
        verdict=verdict,
    )
