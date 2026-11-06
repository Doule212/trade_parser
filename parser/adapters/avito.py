"""Адаптер Авито: поиск по HTML-выдаче.

Работает с публичной страницей в авторизованной сессии владельца. Проверки
входа и CAPTCHA не обходятся: адаптер останавливается (ТЗ §61).
"""

import re
from typing import Optional
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from ..models import Offer, utcnow
from ..item_page import ItemDetails, parse_item_page
from ..normalize import clean_text, detect_condition
from .base import (
    EMPTY_HTML,
    FetchError,
    Fetcher,
    RateLimiter,
    SourcePaused,
    digits_or_none,
    image_of,
    looks_blocked,
    price_from,
    select_items,
    text_of,
)

DEFAULT_BASE = "https://www.avito.ru"
# Галерея карточки: Авито кладёт адрес каждого фото в data-marker.
GALLERY_RE = re.compile(r'data-marker="slider-image/image-(https://[^"]+)"')
MAX_GALLERY = 10


def gallery_of(node) -> list[str]:
    """Все фото карточки в порядке слайдера, без повторов."""
    seen: list[str] = []
    try:
        html = str(node)
    except Exception:
        return seen
    for url in GALLERY_RE.findall(html):
        if url not in seen:
            seen.append(url)
    return seen[:MAX_GALLERY]

REGION_SLUGS = {
    "москва": "moskva",
    "санкт-петербург": "sankt-peterburg",
    "новосибирск": "novosibirsk",
    "екатеринбург": "ekaterinburg",
    "казань": "kazan",
    "набережные челны": "naberezhnye_chelny",
    "нижний новгород": "nizhniy_novgorod",
    "челябинск": "chelyabinsk",
    "самара": "samara",
    "омск": "omsk",
    "ростов-на-дону": "rostov-na-donu",
    "уфа": "ufa",
    "красноярск": "krasnoyarsk",
    "россия": "rossiya",
}


def search_url(source_cfg: dict, profile: dict, page: int) -> str:
    base = str(source_cfg.get("base_url") or DEFAULT_BASE).rstrip("/")
    region = str(profile.get("region") or "Россия")
    slug = profile.get("region_slug") or REGION_SLUGS.get(region.strip().lower(), "rossiya")
    path = f"{base}/{slug}"
    category = str(profile.get("category_slug") or "").strip("/")
    if category:
        path = f"{path}/{category}"
    params = [("q", str(profile.get("query") or ""))]
    if profile.get("price_min"):
        params.append(("pmin", str(int(profile["price_min"]))))
    if profile.get("price_max"):
        params.append(("pmax", str(int(profile["price_max"]))))
    if page > 1:
        params.append(("p", str(page)))
    query = "&".join(f"{key}={quote_plus(value)}" for key, value in params if value)
    return f"{path}?{query}" if query else path


def extract_external_id(href: str) -> Optional[str]:
    if not href:
        return None
    tail = href.rstrip("/").split("?")[0]
    digits = "".join(ch for ch in tail.split("_")[-1] if ch.isdigit())
    return digits or None


def _region_from(address: Optional[str]) -> Optional[str]:
    if not address:
        return None
    head = address.split(",")[0].strip()
    return head or None


def _delivery(params: Optional[str], description: Optional[str]) -> Optional[bool]:
    blob = " ".join(filter(None, [params, description])).lower()
    if not blob:
        return None
    if "самовывоз" in blob and "доставк" not in blob:
        return False
    if "доставк" in blob:
        return True
    return None


def parse_search_page(html: str, source_cfg: dict, source_name: str = "avito") -> list[Offer]:
    """Разбирает страницу выдачи. Пустые поля остаются None."""
    blocked = looks_blocked(html)
    if blocked:
        raise SourcePaused(f"источник требует проверки: {blocked}")
    if not html or html.strip() == EMPTY_HTML:
        return []

    selectors = source_cfg.get("selectors") or {}
    soup = BeautifulSoup(html, "html.parser")
    nodes = select_items(soup, selectors.get("item") or '[data-marker="item"]')
    base = str(source_cfg.get("base_url") or DEFAULT_BASE)
    offers: list[Offer] = []
    seen = set()

    for node in nodes:
        title_node = node.select_one(selectors.get("title") or 'a[data-marker="item-title"]')
        if title_node is None:
            continue
        href = title_node.get("href") or ""
        title = clean_text(title_node.get("title") or title_node.get_text(" ", strip=True))
        if not title:
            continue
        external_id = digits_or_none(node.get(selectors.get("id_attr") or "data-item-id"))
        external_id = external_id or extract_external_id(href)
        if not external_id or external_id in seen:
            continue
        seen.add(external_id)

        price = price_from(node, selectors.get("price"))
        params = text_of(node, selectors.get("params"))
        description = text_of(node, selectors.get("description"))
        address = text_of(node, selectors.get("address"))
        seller = text_of(node, selectors.get("seller"))
        condition = detect_condition(params, description, title)
        gallery = gallery_of(node)

        offers.append(
            Offer(
                source=source_name,
                external_id=external_id,
                url=urljoin(base + "/", href.lstrip("/")) if href else "",
                title=title,
                price=price,
                condition=condition,
                region=_region_from(address),
                delivery=_delivery(params, description),
                seller=seller,
                description=description,
                params=params,
                image=image_of(node, selectors.get("image")) or (gallery[0] if gallery else None),
                images=gallery,
                available=True if price else None,
                observed_at=utcnow(),
            )
        )
    return offers


class AvitoSource:
    name = "avito"

    def __init__(self, cfg: dict, fetcher: Fetcher):
        self.cfg = cfg
        self.fetcher = fetcher
        self.limiter = RateLimiter(cfg.get("min_interval_sec", 25), cfg.get("jitter_sec", 10))

    def page_url(self, profile: dict, page: int) -> str:
        return search_url(self.cfg, profile, page)

    # TODO: на 3-4 странице авито стабильно кидает капчу, пауза в 25 секунд
    # не помогает. Пока max_pages в профиле стоит 2, глубже не лезем.
    async def fetch_page(self, profile: dict, page: int) -> list[Offer]:
        url = self.page_url(profile, page)
        await self.limiter.wait()
        try:
            html = await self.fetcher.get(url)
        except SourcePaused:
            raise
        except FetchError:
            raise
        except Exception as exc:  # сеть, таймаут, закрытый браузер
            raise FetchError(str(exc)) from exc
        return parse_search_page(html, self.cfg, self.name)

    async def fetch_item(self, offer: Offer) -> Optional[ItemDetails]:
        """Читает страницу объявления: характеристики, состояние, продавец, просмотры.

        Отдельный запрос на карточку, поэтому вызывается только для короткого
        списка кандидатов и с той же паузой, что и выдача.
        """
        if not offer.url:
            return None
        await self.limiter.wait()
        try:
            html = await self.fetcher.get(offer.url)
        except (SourcePaused, FetchError):
            raise
        except Exception as exc:
            raise FetchError(str(exc)) from exc
        return parse_item_page(html)
