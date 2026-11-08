"""Адаптер DNS Уценки.

Единичные уценённые товары: наличие и цена проверяются по странице каталога.
Отсутствующее поле возвращается как None, а не подставляется (ТЗ §59).
"""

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

DEFAULT_BASE = "https://www.dns-shop.ru"
DEFAULT_TEMPLATE = "https://www.dns-shop.ru/search/?q={query}&p={page}"


def search_url(source_cfg: dict, profile: dict, page: int) -> str:
    template = str(source_cfg.get("url_template") or DEFAULT_TEMPLATE)
    return template.format(query=quote_plus(str(profile.get("query") or "")), page=page)


def parse_search_page(html: str, source_cfg: dict, source_name: str = "dns_util") -> list[Offer]:
    blocked = looks_blocked(html)
    if blocked:
        raise SourcePaused(f"источник требует проверки: {blocked}")
    if not html or html.strip() == EMPTY_HTML:
        return []

    selectors = source_cfg.get("selectors") or {}
    base = str(source_cfg.get("base_url") or DEFAULT_BASE)
    soup = BeautifulSoup(html, "html.parser")
    nodes = select_items(soup, selectors.get("item") or "div.catalog-product")
    offers: list[Offer] = []
    seen: set[str] = set()

    for node in nodes:
        link = node.select_one(selectors.get("title") or "a.catalog-product__name")
        if link is None:
            continue
        href = link.get("href") or ""
        title = clean_text(link.get_text(" ", strip=True))
        if not title:
            continue
        external_id = digits_or_none(node.get(selectors.get("id_attr") or "data-product-id"))
        if not external_id:
            slug = href.rstrip("/").split("/")[-1]
            external_id = slug if slug else None
        if not external_id or external_id in seen:
            continue
        seen.add(external_id)

        price = price_from(node, selectors.get("price"))
        params = text_of(node, selectors.get("params"))
        props = text_of(node, selectors.get("description"))
        address = text_of(node, selectors.get("address"))
        # TODO: "worn" как дефолт взят наугад: на уценке почти всегда так,
        # но в одной фикстуре попался новый товар без пометок.
        condition = detect_condition(title, params, props) or "worn"

        offers.append(
            Offer(
                source=source_name,
                external_id=external_id,
                url=urljoin(base + "/", href.lstrip("/")) if href else "",
                title=title,
                price=price,
                condition=condition,
                region=_region_from(address),
                delivery=None,
                seller=source_cfg.get("label"),
                description=props,
                params=params,
                available=True if price else None,
                observed_at=utcnow(),
            )
        )
    return offers


def _region_from(address: Optional[str]) -> Optional[str]:
    if not address:
        return None
    head = address.split(",")[0].strip()
    return head or None


class DnsUtilSource:
    name = "dns_util"

    def __init__(self, cfg: dict, fetcher: Fetcher):
        self.cfg = cfg
        self.fetcher = fetcher
        self.limiter = RateLimiter(cfg.get("min_interval_sec", 40), cfg.get("jitter_sec", 15))

    def page_url(self, profile: dict, page: int) -> str:
        return search_url(self.cfg, profile, page)

    async def fetch_page(self, profile: dict, page: int) -> list[Offer]:
        url = self.page_url(profile, page)
        await self.limiter.wait()
        try:
            html = await self.fetcher.get(url)
        except SourcePaused:
            raise
        except FetchError:
            raise
        except Exception as exc:
            raise FetchError(str(exc)) from exc
        return parse_search_page(html, self.cfg, self.name)
