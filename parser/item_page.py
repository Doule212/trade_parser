"""Разбор страницы объявления Авито: характеристики, состояние, продавец, спрос.

Разметка снята с живой карточки 24.11.2026. Что реально есть на странице:

    [data-marker="item-view/item-params"]        два блока: «О ноутбуке» и
                                                 «Характеристики», пары ключ-значение
    [data-marker="item-view/item-description"]   полное описание
    [data-marker="seller-info/name"]             имя продавца
    [data-marker="item-view/total-views"]        просмотров всего
    [data-marker="item-view/today-views"]        просмотров сегодня
    [data-marker="item-view/item-date"]          дата публикации
    [data-marker="item-view/item-price"]         цена карточки

В поисковой выдаче этих данных нет: там только заголовок, цена, фото и адрес.
Поэтому характеристики берутся с карточки, а не угадываются по заголовку.

Ценность чужих проектов здесь в одном: и TechBot, и avito-sdk читают карточку
целиком, а не только выдачу. Разбор ниже написан под сегодняшнюю разметку,
проверен на сохранённой странице (fixtures/avito_item.html).
"""

import re
from dataclasses import dataclass, field
from typing import Optional

from bs4 import BeautifulSoup

from .categories import build_variant_key
from .models import Offer, Spec, utcnow
from .normalize import clean_text, extract_specs

PARAMS_MARKER = '[data-marker="item-view/item-params"]'
DESCRIPTION_MARKER = '[data-marker="item-view/item-description"]'
SELLER_MARKER = '[data-marker="seller-info/name"]'
VIEWS_MARKER = '[data-marker="item-view/total-views"]'
VIEWS_TODAY_MARKER = '[data-marker="item-view/today-views"]'
DATE_MARKER = '[data-marker="item-view/item-date"]'
PRICE_MARKER = '[data-marker="item-view/item-price"]'
TITLE_MARKER = '[data-marker="item-view/title-info"]'

CLEAN_VALUES = ("без дефектов", "нет", "-", "отсутствуют", "не указано")
DEFECT_KEYS = ("экран", "корпус", "состояние клавиатуры")

CONDITION_MAP = {
    "новое": "new",
    "новый": "new",
    "отличное": "like_new",
    "хорошее": "used",
    "удовлетворительное": "worn",
    "плохое": "worn",
    "требует ремонта": "worn",
    "не работает": "for_parts",
    "на запчасти": "for_parts",
}

# Поля карточки → ключи характеристик. Ключ сравнивается без хвоста «, гб».
PAGE_FIELDS = {
    "производитель": "brand",
    "бренд": "brand",
    "модель": "model",
    "процессор": "cpu",
    "модель процессора": "cpu",
    "оперативная память": "ram_gb",
    "объем оперативной памяти": "ram_gb",
    "объем накопителей": "storage_gb",
    "объем накопителя": "storage_gb",
    "конфигурация накопителей": "storage_type",
    "диагональ": "screen_in",
    "диагональ экрана": "screen_in",
    "операционная система": "os",
    "видеокарта": "gpu",
    "объем видеопамяти": "vram_gb",
    "разрешение экрана": "resolution",
    "частота обновления": "refresh_hz",
    "тип матрицы": "panel",
    "сокет": "socket",
    "чипсет": "chipset",
    "тип памяти": "ram_type",
}

GENERIC_VALUES = ("другая", "другой", "другое", "-", "нет")


@dataclass
class ItemDetails:
    title: Optional[str] = None
    price: Optional[int] = None
    description: Optional[str] = None
    seller: Optional[str] = None
    params: dict[str, str] = field(default_factory=dict)
    views_total: Optional[int] = None
    views_today: Optional[int] = None
    published: Optional[str] = None
    condition: Optional[str] = None
    defects: list[str] = field(default_factory=list)


def _digits(value: Optional[str]) -> Optional[int]:
    number = re.sub(r"\D", "", value or "")
    return int(number) if number else None


def _clean_key(raw: str) -> str:
    key = clean_text(raw).lower().rstrip(":").strip()
    key = re.sub(r",\s*(гб|gb|гц|hz|мм|mm)$", "", key).strip()
    return key


def _parse_params(soup: BeautifulSoup) -> dict[str, str]:
    params: dict[str, str] = {}
    for block in soup.select(PARAMS_MARKER):
        for item in block.select("li"):
            row = item.find("p")
            if row is None:
                continue
            text = clean_text(row.get_text(" ", strip=True))
            if ":" not in text:
                continue
            raw_key, raw_value = text.split(":", 1)
            key = _clean_key(raw_key)
            value = clean_text(raw_value)
            if key and value:
                params[key] = value
    return params


def parse_item_page(html: str) -> ItemDetails:
    """Разбирает карточку. Отсутствующее поле остаётся None, не подставляется."""
    soup = BeautifulSoup(html or "", "html.parser")
    details = ItemDetails()

    title = soup.select_one(TITLE_MARKER)
    if title is not None:
        details.title = clean_text(title.get_text(" ", strip=True)) or None

    price = soup.select_one(PRICE_MARKER) or soup.select_one('[itemprop="price"]')
    if price is not None:
        details.price = _digits(price.get("content") or price.get_text(" ", strip=True))

    description = soup.select_one(DESCRIPTION_MARKER)
    if description is not None:
        details.description = clean_text(description.get_text(" ", strip=True)) or None

    seller = soup.select_one(SELLER_MARKER)
    if seller is not None:
        details.seller = clean_text(seller.get_text(" ", strip=True)) or None

    views = soup.select_one(VIEWS_MARKER)
    details.views_total = _digits(views.get_text(" ", strip=True)) if views is not None else None

    views_today = soup.select_one(VIEWS_TODAY_MARKER)
    if views_today is not None:
        details.views_today = _digits(views_today.get_text(" ", strip=True))

    date = soup.select_one(DATE_MARKER)
    if date is not None:
        details.published = clean_text(date.get_text(" ", strip=True)).lstrip("·").strip() or None

    details.params = _parse_params(soup)

    condition = details.params.get("состояние")
    if condition:
        details.condition = CONDITION_MAP.get(condition.lower())

    for key in DEFECT_KEYS:
        value = details.params.get(key)
        if not value:
            continue
        if value.lower() in CLEAN_VALUES:
            continue
        details.defects.append(f"{key}: {value}")

    return details


def _page_text(details: ItemDetails) -> str:
    return " | ".join(f"{key}: {value}" for key, value in details.params.items())


def _structured_specs(details: ItemDetails) -> dict[str, str]:
    specs: dict[str, str] = {}
    for raw_key, value in details.params.items():
        field_name = PAGE_FIELDS.get(raw_key)
        if not field_name:
            continue
        clean = clean_text(value)
        if not clean or clean.lower() in GENERIC_VALUES:
            continue
        if field_name == "ram_gb" or field_name == "storage_gb" or field_name == "vram_gb":
            clean = re.sub(r"[^\d]", "", clean)
            if not clean:
                continue
        specs[field_name] = clean
    return specs


def apply_item_page(offer: Offer, details: ItemDetails) -> list[str]:
    """Переносит данные карточки в предложение, возвращает расхождения.

    Порядок важен: сначала текст (описание и параметры), затем нормализация
    по нему, затем точные поля карточки — они сильнее регулярки по заголовку.
    """
    conflicts: list[str] = []

    if details.price and offer.price and details.price != offer.price:
        conflicts.append(f"price: в выдаче {offer.price}, в карточке {details.price}")
    if details.price:
        offer.price = details.price

    if details.description:
        offer.description = details.description
    page_text = _page_text(details)
    if page_text:
        offer.params = page_text
    if details.seller:
        offer.seller = details.seller
    offer.views_total = details.views_total
    offer.views_today = details.views_today
    offer.details_at = utcnow()
    if details.condition and offer.condition is None:
        offer.condition = details.condition

    extract_specs(offer)

    for key, value in _structured_specs(details).items():
        existing = offer.specs.get(key)
        if existing is None:
            offer.specs[key] = Spec(key, value, "page", 0.97, f"карточка: {key}")
            continue
        if existing.value.strip().lower() != value.strip().lower():
            conflicts.append(f"{key}: в тексте «{existing.value}», в карточке «{value}»")
            offer.specs[f"{key}_page"] = Spec(
                f"{key}_page", value, "page", 0.97, f"карточка: {key}"
            )

    if details.defects:
        offer.specs["defects"] = Spec(
            "defects", "; ".join(details.defects), "page", 0.95, "карточка: состояние"
        )

    offer.variant_key = build_variant_key(offer.category, offer.specs)
    return conflicts
