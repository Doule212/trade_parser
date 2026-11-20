"""Приём страниц из папки: полная автоматизация без контакта с защитой площадки.

Владелец открывает поиск в браузере и сохраняет страницу (Ctrl+S). Парсер
подхватывает файлы, разбирает, нормализует и кладёт в базу — дальше работает
обычная аналитика, уведомления и срез рынка.

Никакая автоматика не ходит на площадку: запрос делает человек в своём браузере,
то есть капчи просто не возникает.
"""

import pathlib
from typing import Optional

from .config import Config
from .dedup import dedupe_batch, mark_own
from .normalize import extract_specs, is_part_listing
from .pipeline import passes_profile
from .store import Store


def detect_source(html: str) -> Optional[str]:
    """Определяет источник по устойчивым признакам разметки."""
    blob = html or ""
    if 'data-marker="item"' in blob:
        return "avito"
    if "SnippetProductVerticalLayout" in blob:
        return "sitilink_util"
    if "catalog-product" in blob:
        return "dns_util"
    if "product-card__title" in blob:
        return "sitilink_util"
    if "product-tile__title" in blob:
        return "mvideo_util"
    return None


def ingest_file(config: Config, path: pathlib.Path) -> dict:
    from .adapters.avito import parse_search_page as parse_avito
    from .adapters.catalog import parse_catalog_page
    from .adapters.dns_util import parse_search_page as parse_dns

    store = Store(config.db_path())
    store.init()

    html = path.read_text(encoding="utf-8", errors="replace")
    source = detect_source(html)
    if source is None:
        return {"file": path.name, "source": None, "received": 0, "new": 0, "skipped": 0, "error": "источник не распознан"}

    source_cfg = config.source(source)
    try:
        if source == "avito":
            offers = parse_avito(html, source_cfg, source)
        elif source == "dns_util":
            offers = parse_dns(html, source_cfg, source)
        else:
            offers = parse_catalog_page(html, source_cfg, source)
    except Exception as exc:
        return {"file": path.name, "source": source, "received": 0, "new": 0, "skipped": 0, "error": str(exc)}

    profile = config.profiles[0] if config.profiles else {}
    own_cfg = config.get("own_listings") or {}
    parts_regex = str(config.data.get("parts_regex") or "")

    received = len(offers)
    prepared = []
    skipped = 0
    for offer in offers:
        extract_specs(offer)
        mark_own(offer, own_cfg)
        ok, _why = passes_profile(offer, profile, parts_regex)
        if not ok:
            skipped += 1
            continue
        prepared.append(offer)

    prepared = dedupe_batch(prepared)
    new = 0
    changed = 0
    for offer in prepared:
        _id, was_changed, is_new = store.upsert_offer(offer)
        if is_new:
            new += 1
        elif was_changed:
            changed += 1

    store.log_event("ingest", payload={"file": path.name, "source": source, "new": new})
    return {
        "file": path.name,
        "source": source,
        "received": received,
        "new": new,
        "changed": changed,
        "skipped": skipped,
        "error": None,
    }


def ingest_dir(config: Config, inbox: pathlib.Path, archive: bool = True) -> dict:
    inbox = pathlib.Path(inbox)
    inbox.mkdir(parents=True, exist_ok=True)
    done = inbox / "done"
    if archive:
        done.mkdir(exist_ok=True)

    results = []
    for path in sorted(inbox.glob("*.htm*")):
        if not path.is_file():
            continue
        result = ingest_file(config, path)
        results.append(result)
        if archive and not result.get("error"):
            path.replace(done / path.name)

    return {
        "files": len(results),
        "new": sum(r["new"] for r in results),
        "skipped": sum(r["skipped"] for r in results),
        "errors": [r for r in results if r.get("error")],
        "details": results,
    }
