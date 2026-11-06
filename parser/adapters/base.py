"""Общая часть адаптеров: загрузка, предохранители, разбор HTML."""

from __future__ import annotations

import asyncio
import pathlib
import random
import re
import time
from typing import Optional, Protocol

from bs4 import BeautifulSoup

EMPTY_HTML = "<html><body></body></html>"

BLOCK_MARKERS = (
    "подтвердите, что вы не робот",
    "доступ ограничен",
    "проверка безопасности",
    "access denied",
    "are you a robot",
    "слишком много запросов",
    "too many requests",
    "проверка браузера",
    "заблокирован",
)

# Виджеты, которые требуют действия человека. Проверяются структурно: на живой
# странице Авито нашёлся hCaptcha, а слово «captcha» встречалось только в
# JSON-конфиге нормальной выдачи — по слову страница ложно считалась блоком.
INTERACTIVE_WIDGETS = ("image", "recaptcha_v2", "hcaptcha", "turnstile", "yandex")

LOGIN_MARKERS = (
    "войти в аккаунт",
    "войдите в аккаунт",
    "вход в аккаунт",
)


class SourceError(RuntimeError):
    """Источник недоступен или отдал неожидаемую страницу."""


class SourcePaused(SourceError):
    """CAPTCHA, проверка входа, блокировка: адаптер останавливается (ТЗ §61)."""


class FetchError(SourceError):
    """Сетевая ошибка или таймаут."""


def looks_blocked(html: str) -> Optional[str]:
    """Признак проверки: фраза стены или настоящий виджет, а не слово в конфиге."""
    blob = (html or "").lower()
    for marker in BLOCK_MARKERS:
        if marker in blob:
            return marker
    try:
        from ..captcha.detect import detect
    except ImportError:  # pragma: no cover - пакет всегда рядом
        return None
    challenge = detect(html, "")
    if challenge is not None and challenge.kind in INTERACTIVE_WIDGETS:
        return f"виджет {challenge.kind}"
    return None


def looks_logged_out(html: str) -> Optional[str]:
    blob = (html or "").lower()
    if "подтвердите, что вы не робот" in blob:
        return "captcha"
    for marker in LOGIN_MARKERS:
        if marker in blob and "выйти" not in blob:
            return marker
    return None


class RateLimiter:
    """Пауза между запросами с разбросом, отдельная для каждого источника."""

    def __init__(self, min_interval: float, jitter: float):
        self.min_interval = max(0.0, float(min_interval))
        self.jitter = max(0.0, float(jitter))
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            delay = self._last + self.min_interval - now
            if delay > 0:
                await asyncio.sleep(delay)
            if self.jitter:
                await asyncio.sleep(random.uniform(0, self.jitter))
            self._last = time.monotonic()


class CircuitBreaker:
    """Повторные ошибки снижают частоту и временно отключают источник (ТЗ §63)."""

    def __init__(self, max_errors: int, cooldown_sec: float):
        self.max_errors = max(1, int(max_errors))
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self.errors = 0
        self.open_until = 0.0

    @property
    def is_open(self) -> bool:
        return time.time() < self.open_until

    @property
    def retry_in(self) -> int:
        return max(0, int(self.open_until - time.time()))

    def success(self) -> None:
        self.errors = 0
        self.open_until = 0.0

    def failure(self) -> bool:
        """Возвращает True, если предохранитель сработал."""
        self.errors += 1
        if self.errors >= self.max_errors:
            self.open_until = time.time() + self.cooldown_sec
            return True
        return False


class Fetcher(Protocol):
    async def get(self, url: str) -> str: ...
    async def close(self) -> None: ...


class FixtureFetcher:
    """Читает страницы с диска: проверка логики без сети."""

    def __init__(self, paths: list[pathlib.Path]):
        self.paths = list(paths)
        self.calls = 0

    async def get(self, url: str) -> str:
        self.calls += 1
        if self.calls > len(self.paths):
            return EMPTY_HTML
        return pathlib.Path(self.paths[self.calls - 1]).read_text(encoding="utf-8")

    async def close(self) -> None:
        return None


class PlaywrightFetcher:
    """Живая загрузка страниц в браузере владельца.

    Никакого обхода CAPTCHA: при обнаружении проверки кидается SourcePaused
    (ТЗ §61, §179).
    """

    def __init__(
        self,
        storage_state: Optional[str] = None,
        headless: bool = True,
        timeout_ms: int = 45000,
        user_agent: Optional[str] = None,
    ):
        self.storage_state = storage_state
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.user_agent = user_agent
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None

    async def _ensure(self):
        if self._page is not None:
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # pragma: no cover - зависит от окружения
            raise FetchError(
                "playwright не установлен: pip install playwright && python -m playwright install chromium"
            ) from exc
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=self.headless)
        args = {"locale": "ru-RU", "timezone_id": "Europe/Moscow"}
        if self.user_agent:
            args["user_agent"] = self.user_agent
        if self.storage_state and pathlib.Path(self.storage_state).exists():
            args["storage_state"] = self.storage_state
        self._context = await self._browser.new_context(**args)
        self._page = await self._context.new_page()

    async def get(self, url: str) -> str:
        await self._ensure()
        try:
            await self._page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            await self._page.wait_for_timeout(random.randint(700, 2200))
            html = await self._page.content()
        except SourceError:
            raise
        except Exception as exc:
            raise FetchError(str(exc)) from exc
        blocked = looks_blocked(html)
        if blocked:
            raise SourcePaused(f"источник требует проверки: {blocked}")
        return html

    async def close(self) -> None:
        for closer, obj in (
            (lambda o: o.close(), self._context),
            (lambda o: o.close(), self._browser),
        ):
            if obj is not None:
                try:
                    await closer(obj)
                except Exception:
                    pass
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self._pw = self._browser = self._context = self._page = None


# --- разбор HTML -----------------------------------------------------------


def select_items(soup: BeautifulSoup, selector: str):
    return soup.select(selector)


def text_of(node, selector: Optional[str]) -> Optional[str]:
    if node is None or not selector:
        return None
    found = node.select_one(selector)
    if found is None:
        return None
    value = found.get_text(" ", strip=True)
    return value or None


def attr_of(node, selector: Optional[str], name: str) -> Optional[str]:
    if node is None or not selector:
        return None
    found = node.select_one(selector)
    if found is None:
        return None
    value = found.get(name)
    return value or None


def image_of(node, selector: Optional[str]) -> Optional[str]:
    """URL картинки карточки: обычный src, ленивый data-src или первый из srcset."""
    if node is None or not selector:
        return None
    try:
        found = node.select_one(selector)
    except Exception:
        return None
    if found is None:
        return None
    for attr in ("src", "data-src"):
        value = (found.get(attr) or "").strip()
        if value.startswith("http"):
            return value
    srcset = (found.get("srcset") or "").strip()
    if srcset:
        first = srcset.split(",")[0].strip().split(" ")[0].strip()
        if first.startswith("http"):
            return first
    return None


def price_from(node, selector: Optional[str]) -> Optional[int]:
    if node is None:
        return None
    if selector:
        found = node.select_one(selector)
        if found is not None:
            meta = found.select_one('[itemprop="price"]')
            if meta is not None and meta.get("content"):
                try:
                    return int(float(meta["content"]))
                except (TypeError, ValueError):
                    pass
            raw = re.sub(r"[^\d]", "", found.get_text(" ", strip=True))
            if raw:
                return int(raw)
    meta = node.select_one('[itemprop="price"]')
    if meta is not None and meta.get("content"):
        try:
            return int(float(meta["content"]))
        except (TypeError, ValueError):
            return None
    return None


def digits_or_none(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    return digits or None
