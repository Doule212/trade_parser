"""Браузер для площадок с антиботом.

Что реально снижает детект — по фактам, а не по легендам:

1. Постоянный профиль (`user_data_dir`): cookies, localStorage и отпечаток не
   меняются между запусками. Новая сессия каждый раз — самый заметный признак.
2. Настоящий Chrome (`channel: chrome`), а не bundled Chromium: UA, TLS и
   набор фич совпадают с обычным пользователем.
3. Снятые маркеры автоматизации: `navigator.webdriver`, `chrome.runtime`,
   отсутствие плагинов и нулевые `hardwareConcurrency` — самые частые хуки.
4. Один аккаунт = один профиль = один IP. Ротация прокси ускоряет бан:
   у живого пользователя адрес не меняется каждые 10 минут.
5. Человеческий ритм: пауза после загрузки, скролл, движение мыши, прогрев
   главной страницы перед поиском.

Чего это не делает: капчу не решает и защиту не ломает. При проверке адаптер
встаёт и ждёт владельца — сессия в том же профиле снимается одним кликом,
после чего источник поднимается пробой.
"""

import pathlib
import random
from typing import Optional

from ..captcha import build_solver
from .base import FetchError, SourcePaused, looks_blocked

STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'plugins', {
  get: () => [1, 2, 3, 4, 5],
});
Object.defineProperty(navigator, 'languages', {
  get: () => ['ru-RU', 'ru', 'en-US', 'en'],
});
window.chrome = window.chrome || { runtime: {} };
const originalQuery = window.navigator.permissions.query;
window.navigator.permissions.query = (parameters) => (
  parameters.name === 'notifications'
    ? Promise.resolve({ state: Notification.permission })
    : originalQuery(parameters)
);
Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 });
const getParameter = WebGLRenderingContext.prototype.getParameter;
WebGLRenderingContext.prototype.getParameter = function (parameter) {
  if (parameter === 37445) { return 'Intel Inc.'; }
  if (parameter === 37446) { return 'Intel Iris OpenGL Engine'; }
  return getParameter.call(this, parameter);
};
"""

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)


class StealthFetcher:
    def __init__(
        self,
        user_data_dir: Optional[str] = None,
        headless: bool = False,
        channel: Optional[str] = "chrome",
        proxy: Optional[str] = None,
        user_agent: Optional[str] = DEFAULT_UA,
        warmup_url: Optional[str] = None,
        warmup: bool = True,
        humanize: bool = True,
        timeout_ms: int = 45000,
        captcha_retries: int = 1,
        captcha_cfg: Optional[dict] = None,
        wait_for_selector: Optional[str] = None,
        wait_for_ms: int = 8000,
    ):
        self.user_data_dir = user_data_dir
        self.headless = headless
        self.channel = channel or None
        self.proxy = proxy or None
        self.user_agent = user_agent
        self.warmup_url = warmup_url
        self.warmup = warmup
        self.humanize = humanize
        self.timeout_ms = timeout_ms
        self.captcha_retries = max(0, int(captcha_retries))
        self.captcha_cfg = captcha_cfg or {}
        self.solver = build_solver(self.captcha_cfg, is_blocked=looks_blocked)
        self.wait_for_selector = wait_for_selector or None
        self.wait_for_ms = max(0, int(wait_for_ms))
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._warmed = False

    async def _ensure(self) -> None:
        if self._page is not None:
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # pragma: no cover
            raise FetchError(
                "playwright не установлен: pip install playwright && python -m playwright install chromium"
            ) from exc

        self._pw = await async_playwright().start()
        args = [
            "--disable-blink-features=AutomationControlled",
            "--no-default-browser-check",
            "--no-first-run",
            "--disable-features=IsolateOrigins,site-per-process",
        ]
        common = {
            "headless": self.headless,
            "args": args,
            "locale": "ru-RU",
            "timezone_id": "Europe/Moscow",
            "viewport": {"width": 1366, "height": 768},
            "user_agent": self.user_agent,
            "ignore_https_errors": False,
        }
        if self.proxy:
            common["proxy"] = {"server": self.proxy}
        if self.channel:
            common["channel"] = self.channel

        try:
            if self.user_data_dir:
                pathlib.Path(self.user_data_dir).mkdir(parents=True, exist_ok=True)
                self._context = await self._pw.chromium.launch_persistent_context(
                    self.user_data_dir, **common
                )
            else:
                launch = {"headless": self.headless, "args": args}
                if self.channel:
                    launch["channel"] = self.channel
                self._browser = await self._pw.chromium.launch(**launch)
                ctx_args = {k: v for k, v in common.items() if k not in ("headless", "args", "channel")}
                self._context = await self._browser.new_context(**ctx_args)
        except Exception as exc:
            raise FetchError(f"браузер не запустился: {exc}") from exc

        await self._context.add_init_script(STEALTH_JS)
        pages = self._context.pages
        self._page = pages[0] if pages else await self._context.new_page()

    async def _human_pause(self) -> None:
        if not self.humanize:
            return
        await self._page.wait_for_timeout(random.randint(600, 1800))

    async def _human_activity(self) -> None:
        if not self.humanize:
            return
        try:
            for _ in range(random.randint(1, 3)):
                await self._page.mouse.move(
                    random.randint(120, 1200), random.randint(120, 700), steps=random.randint(8, 22)
                )
                await self._page.wait_for_timeout(random.randint(120, 500))
            await self._page.mouse.wheel(0, random.randint(300, 1200))
            await self._page.wait_for_timeout(random.randint(500, 1500))
        except Exception:
            pass

    async def _warm(self) -> None:
        if self._warmed or not self.warmup or not self.warmup_url:
            self._warmed = True
            return
        try:
            await self._page.goto(self.warmup_url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            await self._human_pause()
            await self._human_activity()
        except Exception:
            pass
        self._warmed = True

    async def open(self, url: str) -> None:
        """Открыть страницу как человек, не проверяя блокировку (окно для владельца)."""
        await self._ensure()
        await self._warm()
        try:
            await self._page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
            await self._human_pause()
        except Exception as exc:
            raise FetchError(str(exc)) from exc

    @property
    def page(self):
        return self._page

    async def _wait_for_content(self) -> None:
        """Ждёт появления карточек: часть страниц дорисовывается после загрузки.

        Замер на живом Авито: страница города отдаёт `data-marker="item"`
        только через несколько секунд после domcontentloaded.
        """
        if not self.wait_for_selector:
            return
        try:
            await self._page.wait_for_selector(self.wait_for_selector, timeout=self.wait_for_ms)
        except Exception:
            # Не появились — не ошибка: страница может быть пустой выдачей.
            pass

    async def get(self, url: str) -> str:
        await self._ensure()
        await self._warm()

        for attempt in range(self.captcha_retries + 1):
            try:
                await self._page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                await self._human_pause()
                await self._human_activity()
                await self._wait_for_content()
                html = await self._page.content()
            except SourcePaused:
                raise
            except Exception as exc:
                raise FetchError(str(exc)) from exc

            blocked = looks_blocked(html)
            if not blocked:
                return html

            # Проверка опознана: сначала пробуем снять её автоматически.
            # Любой сбой слоя решателя возвращает прежнее поведение — пауза
            # источника, а не исключение посреди цикла.
            if self.solver is not None:
                try:
                    if await self.solver.handle(self._page, url):
                        return await self._page.content()
                except Exception:
                    blocked = looks_blocked(await self._page.content()) or blocked

            if attempt >= self.captcha_retries:
                raise SourcePaused(f"источник требует проверки: {blocked}")
            # Одна попытка «прийти снова как человек»: пауза и повторный заход.
            await self._page.wait_for_timeout(random.randint(15000, 40000))
            await self._human_activity()
        raise SourcePaused("источник требует проверки: повтор не помог")

    async def close(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self._pw = self._browser = self._context = self._page = None
