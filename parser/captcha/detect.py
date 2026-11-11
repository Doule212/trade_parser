"""Распознавание типа проверки по HTML страницы.

Разметка всех площадок разная, но признаки проверок устойчивые: атрибут
`data-sitekey`, имя скрипта, класс виджета. Всё это собрано здесь, чтобы
добавление новой площадки не трогало решатели.
"""

import re
from typing import Optional
from urllib.parse import urljoin

from .base import Challenge

IMAGE_RE = re.compile(
    r"""<img[^>]+src=["']([^"']*(?:captch|captch|firecaptcha|smartcaptcha)[^"']*)["']""",
    re.IGNORECASE,
)
RENDER_RE = re.compile(r"""recaptcha/(?:api|enterprise)\.js\?render=([\w-]+)""", re.IGNORECASE)

RECAPTCHA_MARKERS = ("g-recaptcha",)
HCAPTCHA_MARKERS = ("h-captcha",)
TURNSTILE_MARKERS = ("cf-turnstile",)
YANDEX_MARKERS = ("smart-captcha", "smartcaptcha", "captcha.yandex")

SITEKEY_ATTR = re.compile(r"""data-sitekey=["']([^"']+)["']""", re.IGNORECASE)
SITEKEY_ASSIGN = re.compile(r"""sitekey["']?\s*[:=]\s*["']([^"']+)["']""", re.IGNORECASE)
INVISIBLE_ATTR = re.compile(r"""data-size=["']invisible["']""", re.IGNORECASE)


def _sitekey(html: str, marker: str, radius: int = 900) -> Optional[str]:
    """Ищет sitekey рядом с маркером виджета.

    `data-sitekey` может стоять как в самом теге, так и в конфиге скрипта
    рядом с ним, поэтому окно поиска шире одного тега.
    """
    for match in re.finditer(re.escape(marker), html, re.IGNORECASE):
        window = html[max(0, match.start() - radius): match.end() + radius]
        found = SITEKEY_ATTR.search(window) or SITEKEY_ASSIGN.search(window)
        if found:
            return found.group(1)
    return None


def _has(html: str, marker: str) -> bool:
    return marker.lower() in (html or "").lower()


def detect(html: str, page_url: str) -> Optional[Challenge]:
    """Возвращает описание проверки или None, если проверки на странице нет."""
    blob = html or ""

    render = RENDER_RE.search(blob)
    if render:
        return Challenge("recaptcha_v3", page_url, sitekey=render.group(1))

    for marker in RECAPTCHA_MARKERS:
        if _has(blob, marker):
            key = _sitekey(blob, marker)
            if key:
                invisible = bool(INVISIBLE_ATTR.search(blob))
                return Challenge("recaptcha_v2", page_url, sitekey=key, invisible=invisible)

    for marker in HCAPTCHA_MARKERS:
        if _has(blob, marker):
            key = _sitekey(blob, marker)
            if key:
                return Challenge("hcaptcha", page_url, sitekey=key)

    for marker in TURNSTILE_MARKERS:
        if _has(blob, marker):
            key = _sitekey(blob, marker)
            if key:
                return Challenge("turnstile", page_url, sitekey=key)

    for marker in YANDEX_MARKERS:
        if _has(blob, marker):
            key = _sitekey(blob, marker)
            if key:
                return Challenge("yandex", page_url, sitekey=key)

    image = IMAGE_RE.search(blob)
    if image:
        return Challenge("image", page_url, image_url=urljoin(page_url, image.group(1)))

    return None
