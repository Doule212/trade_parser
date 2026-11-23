"""Снятие проверки площадки: окно владельцу и автоподъём источника.

Автоматического решения капчи здесь нет и не будет. Капча — это механизм,
отделяющий человека от автоматики; обход ставит под удар сам аккаунт, ради
которого всё делается. Что делает этот модуль:

1. Открывает headed-браузер на той странице, где источник встал.
2. Владелец проходит проверку один раз — cookies остаются в постоянном профиле.
3. Модуль замечает, что проверка пройдена, закрывает окно и включает источник.

Время владельца — один клик раз в несколько недель, а не ручной SQL и не
перезапуск цикла.
"""

import asyncio
import time
from typing import Callable, Optional

from .adapters.base import FetchError, looks_blocked
from .config import Config
from .store import Store


async def open_for_solving(
    config: Config,
    name: str,
    timeout_sec: int = 600,
    poll_sec: float = 4.0,
    on_status: Optional[Callable[[str], None]] = None,
    fetcher=None,
) -> bool:
    """Ждёт, пока владелец пройдёт проверку. True — источник можно включать."""
    from .pipeline import _fetcher_for

    source_cfg = config.source(name)
    if not source_cfg:
        raise ValueError(f"нет источника {name}")

    store = Store(config.db_path())
    store.init()
    url = (
        store.paused_url(name)
        or (source_cfg.get("browser") or {}).get("warmup_url")
        or source_cfg.get("base_url")
    )
    if not url:
        raise ValueError(f"не знаю, какую страницу открывать для источника {name}")

    fetcher = fetcher or _fetcher_for(name, source_cfg, None, headless=False, base_dir=config.base_dir)
    status = on_status or (lambda message: print(message))

    try:
        await fetcher.open(url)
        status(f"открыл браузер: {url}")
        status(f"пройди проверку в окне. Жду до {timeout_sec // 60} мин.")

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            await asyncio.sleep(poll_sec)
            try:
                html = await fetcher.page.content()
            except Exception:
                status("окно закрыта раньше времени")
                return False
            if not looks_blocked(html):
                status("проверка пройдена, источник включаю")
                store.set_source_enabled(name, True)
                store.log_event("source_unblocked", payload={"source": name, "url": url})
                return True
        status("время вышло, проверка не пройдена")
        return False
    except FetchError as exc:
        status(f"браузер не поднялся: {exc}")
        return False
    finally:
        await fetcher.close()
