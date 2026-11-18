"""Дубли, хеш содержимого, принадлежность владельцу.

Совпадение модели не означает совпадение физического экземпляра (ТЗ §87):
итог сопоставления всегда несёт уверенность.
"""

import hashlib
import re

from .models import Offer

_TOKEN_RE = re.compile(r"[0-9a-zа-я]+", re.IGNORECASE)


def content_hash(offer: Offer) -> str:
    """Хеш наблюдаемого состояния. Новый снимок пишется только при изменении."""
    parts = [
        str(offer.price),
        offer.condition or "-",
        "-" if offer.available is None else ("1" if offer.available else "0"),
        offer.title or "",
        offer.params or "",
        offer.description or "",
    ]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def tokens(text: str | None) -> set[str]:
    return {m.group(0).lower() for m in _TOKEN_RE.finditer(text or "")}


def token_set_ratio(a: str | None, b: str | None) -> float:
    left, right = tokens(a), tokens(b)
    if not left or not right:
        return 0.0
    shared = len(left & right)
    return shared / max(1, min(len(left), len(right)))


def is_probable_duplicate(left: Offer, right: Offer) -> tuple[bool, float]:
    if left.source == right.source and left.external_id == right.external_id:
        return True, 1.0
    if left.variant_key and right.variant_key and left.variant_key != right.variant_key:
        return False, 0.0

    similarity = token_set_ratio(left.title, right.title)
    price_close = False
    if left.price and right.price:
        base = max(left.price, right.price)
        price_close = abs(left.price - right.price) / base <= 0.05

    same_seller = bool(left.seller and right.seller) and left.seller.lower() == right.seller.lower()
    confidence = 0.0
    if similarity >= 0.9 and price_close:
        confidence = 0.9
    elif same_seller and price_close and similarity >= 0.6:
        confidence = 0.75
    elif similarity >= 0.95:
        confidence = 0.6
    return confidence >= 0.75, round(confidence, 2)


def mark_own(offer: Offer, own_cfg: dict | None) -> Offer:
    cfg = own_cfg or {}
    ids = {str(x) for x in cfg.get("external_ids") or []}
    urls = {str(x).rstrip("/") for x in cfg.get("urls") or []}
    names = {str(x).lower() for x in cfg.get("seller_names") or []}
    if offer.external_id in ids:
        offer.is_own = True
    if offer.url.rstrip("/") in urls:
        offer.is_own = True
    if offer.seller and offer.seller.lower() in names:
        offer.is_own = True
    return offer


def dedupe_batch(offers: list[Offer]) -> list[Offer]:
    """Убирает повторы внутри одной выборки, сохраняя порядок."""
    unique: list[Offer] = []
    for offer in offers:
        if any(is_probable_duplicate(offer, kept)[0] for kept in unique):
            continue
        unique.append(offer)
    return unique
