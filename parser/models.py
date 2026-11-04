"""Сущности парсера.

Неизвестное значение — это None, а не ноль и не догадка (ТЗ §59, §278).
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Optional


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class Spec:
    """Характеристика с источником происхождения (ТЗ §85)."""

    key: str
    value: str
    provenance: str  # "params" | "title" | "description" | "page-field"
    confidence: float = 1.0
    fragment: Optional[str] = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Offer:
    source: str
    external_id: str
    url: str
    title: str
    price: Optional[int] = None
    currency: str = "RUB"
    image: Optional[str] = None
    images: list[str] = field(default_factory=list)
    category: Optional[str] = None
    condition: Optional[str] = None
    region: Optional[str] = None
    delivery: Optional[bool] = None
    seller: Optional[str] = None
    seller_id: Optional[str] = None
    description: Optional[str] = None
    params: Optional[str] = None
    available: Optional[bool] = None
    observed_at: str = field(default_factory=utcnow)
    # Данные карточки: появляются после глубокого чтения страницы объявления.
    views_total: Optional[int] = None
    views_today: Optional[int] = None
    details_at: Optional[str] = None

    specs: dict[str, Spec] = field(default_factory=dict)
    variant_key: Optional[str] = None
    is_own: bool = False
    is_part: bool = False
    price_suspicious: bool = False
    db_id: Optional[int] = None

    @property
    def key(self) -> str:
        return f"{self.source}:{self.external_id}"

    def spec(self, key: str):
        item = self.specs.get(key)
        return item.value if item else None

    def as_dict(self) -> dict:
        data = asdict(self)
        data["specs"] = {k: v.as_dict() for k, v in self.specs.items()}
        return data


@dataclass
class MarketStats:
    """Статистика по группе аналогов (ТЗ §97)."""

    variant_key: str
    n: int
    median: Optional[float]
    p25: Optional[float]
    p75: Optional[float]
    computed_at: str = field(default_factory=utcnow)
    expanded: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def enough_data(self) -> bool:
        return self.n > 0 and self.median is not None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Evaluation:
    offer: Offer
    score: Optional[int]
    confidence: int
    reasons: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    stats: Optional[MarketStats] = None
    expected_sale: Optional[float] = None
    profit: Optional[float] = None
    margin_pct: Optional[float] = None
    max_buy: Optional[float] = None
    verdict: str = "skip"  # buy | watch | skip | unverified

    @property
    def gross(self) -> float:
        return float(self.offer.price or 0)
