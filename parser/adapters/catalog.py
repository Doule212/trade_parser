"""Универсальный адаптер каталога: уценка Ситилинка, М.Видео и подобные.

Одна реализация на все площадки этого типа: различия — только селекторы и
шаблон ссылки в конфиге. Никаких обходов защиты: обычная публичная витрина,
паузы между запросами, стоп при проверке.
"""

import re
from typing import Optional
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from ..models import Offer, utcnow
from ..normalize import clean_text, detect_condition
from .base import (
    EMPTY_HTML,
    FetchError,
    Fetcher,
    RateLimiter,
    SourcePaused,
    digits_or_none,
    looks_blocked,
    price_from,
    select_items,
    text_of,
)


def _region(address: Optional[str]) -> Optional[str]:
    if not address:
        return None
    return address.split(",")[0].strip() or None


def _id_from_href(href: str) -> Optional[str]:
    """Номер товара — последние цифры пути, а не все цифры ссылки подряд."""
    match = re.search(r"(\d{4,})/?(?:\?.*)?$", href or "")
    if match:
        return match.group(1)
    return digits_or_none(href)


def parse_catalog_page(html: str, cfg: dict, source_name: str) -> list[Offer]:
    blocked = looks_blocked(html)
    if blocked:
        raise SourcePaused(f"источник требует проверки: {blocked}")
    if not html or html.strip() == EMPTY_HTML:
        return []

    selectors = cfg.get("selectors") or {}
    base = str(cfg.get("base_url") or "")
    soup = BeautifulSoup(html, "html.parser")
    nodes = select_items(soup, selectors.get("item") or "")
    offers: list[Offer] = []
    seen: set[str] = set()

    for node in nodes:
        link = node.select_one(selectors.get("title") or "a")
        if link is None:
            continue
        href = link.get("href") or ""
        title = clean_text(link.get("title") or link.get_text(" ", strip=True))
        if not title:
            continue
        external_id = digits_or_none(node.get(selectors.get("id_attr") or "")) or _id_from_href(href)
        if not external_id:
            slug = href.rstrip("/").split("/")[-1]
            external_id = slug or None
        if not external_id or external_id in seen:
            continue
        seen.add(external_id)

        price = price_from(node, selectors.get("price"))
        params = text_of(node, selectors.get("params"))
        description = text_of(node, selectors.get("description"))
        address = text_of(node, selectors.get("address"))

        offers.append(
            Offer(
                source=source_name,
                external_id=external_id,
                url=urljoin(base + "/", href.lstrip("/")) if href and base else href,
                title=title,
                price=price,
                condition=detect_condition(title, params, description) or "worn",
                region=_region(address),
                delivery=None,
                seller=cfg.get("label"),
                description=description,
                params=params,
                available=True if price else None,
                observed_at=utcnow(),
            )
        )
    return offers


class CatalogAdapter:
    def __init__(self, cfg: dict, fetcher: Fetcher, name: Optional[str] = None):
        self.cfg = cfg
        self.fetcher = fetcher
        self.name = name or str(cfg.get("name") or "catalog")
        self.limiter = RateLimiter(cfg.get("min_interval_sec", 30), cfg.get("jitter_sec", 12))

    def page_url(self, profile: dict, page: int) -> str:
        template = str(self.cfg.get("url_template") or "")
        if not template:
            raise FetchError(f"для источника {self.name} не задан url_template")
        return template.format(
            query=quote_plus(str(profile.get("query") or "")),
            page=page,
            region=quote_plus(str(profile.get("region") or "")),
        )

    async def fetch_page(self, profile: dict, page: int) -> list[Offer]:
        url = self.page_url(profile, page)
        await self.limiter.wait()
        try:
            html = await self.fetcher.get(url)
        except (SourcePaused, FetchError):
            raise
        except Exception as exc:
            raise FetchError(str(exc)) from exc
        return parse_catalog_page(html, self.cfg, self.name)


def make_adapter(name: str):
    def factory(cfg: dict, fetcher: Fetcher) -> CatalogAdapter:
        return CatalogAdapter(cfg, fetcher, name)

    return factory
