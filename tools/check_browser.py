"""Проверка браузерного слоя без выхода в интернет.

Загружает локальную фикстуру, снимает отпечаток и прогоняет парсер.
Печатает, что видит страница: webdriver, плагины, языки, Chrome-объект.
"""

import asyncio
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from parser.adapters.avito import parse_search_page  # noqa: E402
from parser.adapters.stealth import StealthFetcher  # noqa: E402
from parser.config import load_config  # noqa: E402

PROBE = """() => ({
  webdriver: navigator.webdriver,
  plugins: navigator.plugins.length,
  languages: navigator.languages,
  hardwareConcurrency: navigator.hardwareConcurrency,
  hasChrome: typeof window.chrome === 'object',
  webglVendor: (() => {
    const c = document.createElement('canvas').getContext('webgl');
    return c ? c.getParameter(37445) : null;
  })()
})"""


async def main() -> int:
    config = load_config(ROOT / "config.yaml")
    source_cfg = config.source("avito")
    browser_cfg = source_cfg.get("browser") or {}
    data_dir = ROOT / "data" / "profile-check"

    channel = browser_cfg.get("channel") or None
    fetcher = StealthFetcher(
        user_data_dir=str(data_dir),
        headless=True,
        channel=channel,
        warmup=False,
        humanize=True,
    )
    url = (ROOT / "fixtures" / "avito_search.html").resolve().as_uri()
    try:
        html = await fetcher.get(url)
    except Exception as exc:
        print(f"канал '{channel}' не поднялся: {exc}")
        await fetcher.close()
        fetcher = StealthFetcher(user_data_dir=str(data_dir), headless=True, channel=None,
                                 warmup=False, humanize=True)
        html = await fetcher.get(url)

    fingerprint = await fetcher._page.evaluate(PROBE)
    offers = parse_search_page(html, source_cfg)
    await fetcher.close()

    print(f"html: {len(html)} символов")
    print(f"отпечаток: {fingerprint}")
    print(f"разобрано карточек: {len(offers)}")
    return 0 if len(offers) == 10 and fingerprint.get("webdriver") is None else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
