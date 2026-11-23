"""Постоянный цикл: сбор → анализ рынка → уведомления.

Профили запускаются по своему интервалу (profile.interval_min), источники
внутри профиля держат собственную паузу между запросами. Состояние последнего
запуска хранится в базе, поэтому перезапуск процесса продолжает расписание
(ТЗ §237).
"""

import asyncio
import pathlib
import random
from datetime import datetime, timedelta, timezone
from typing import Optional

from .config import Config
from .ingest import ingest_dir
from .notify import Notifier
from .pipeline import ScanResult, probe_source, report_rows, scan
from .store import Store


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def profile_due(store: Store, profile: dict, default_minutes: int, force: bool = False) -> bool:
    if force:
        return True
    interval = int(profile.get("interval_min") or default_minutes)
    last = _parse_time(store.profile_last_run(str(profile.get("name"))))
    if last is None:
        return True
    return datetime.now(timezone.utc) >= last + timedelta(minutes=interval)


def _in_quiet_hours(config: Config) -> bool:
    hours = config.get("runtime", "quiet_hours") or []
    if not hours:
        return False
    hour = datetime.now().hour
    return hour in {int(h) for h in hours}


async def resume_paused(config: Config, store: Store, notifier: Notifier, profile: dict,
                        allow_probe: bool = True) -> int:
    """Пробует снять паузу с источников, у которых подошло время проверки."""
    if not allow_probe:
        return 0
    resumed = 0
    for name in profile.get("sources") or []:
        state = store.get_source_state(name)
        if state.get("enabled", 1):
            continue
        if not store.probe_due(name):
            continue
        source_cfg = config.source(name)
        probe_min = int(source_cfg.get("paused_probe_min", 30))
        if await probe_source(config, name):
            store.set_source_enabled(name, True)
            store.log_event("source_resumed", payload={"source": name})
            notifier.notify_text(f"[источник снова работает] {name} — пауза снята автоматически")
            resumed += 1
        else:
            store.set_source_paused(name, state.get("paused_reason") or "проверка", probe_in_min=probe_min)
    return resumed


def _rows(evaluations):
    """Обёртка для report_rows: строки одного профиля."""
    result = ScanResult()
    result.evaluations = list(evaluations)
    return result


async def run_cycle(
    config: Config,
    fixtures=None,
    headless: bool = True,
    notifier: Optional[Notifier] = None,
    force: bool = True,
    verbose: bool = True,
) -> dict:
    store = Store(config.db_path())
    store.init()
    notifier = notifier or Notifier(config, store)
    default_minutes = int(config.get("runtime", "cycle_minutes", default=15))
    quiet = _in_quiet_hours(config)

    summary = {"profiles": 0, "notified": 0, "offers": 0, "skipped": 0}

    inbox_cfg = config.get("runtime", "inbox")
    if inbox_cfg:
        inbox = pathlib.Path(str(inbox_cfg))
        if not inbox.is_absolute():
            inbox = pathlib.Path(config.base_dir) / inbox
        ingested = ingest_dir(config, inbox)
        summary["ingested"] = ingested["new"]
        if verbose and (ingested["files"] or ingested["new"]):
            print(f"из папки: файлов {ingested['files']}, новых {ingested['new']}")

    due_profiles = []
    for profile in config.profiles:
        if not profile_due(store, profile, default_minutes, force):
            summary["skipped"] += 1
            continue
        due_profiles.append(profile)

    if due_profiles:
        for profile in due_profiles:
            summary["resumed"] = summary.get("resumed", 0) + await resume_paused(
                config, store, notifier, profile, allow_probe=fixtures is None
            )

        # Один проход на все должные профили: браузер источника поднимается
        # один раз, а не по разу на профиль.
        result = await scan(
            config,
            only_profiles=[str(profile.get("name")) for profile in due_profiles],
            fixtures=fixtures,
            headless=headless,
        )
        summary["profiles"] = len(due_profiles)
        summary["offers"] += len(result.offers)

        for profile in due_profiles:
            name = str(profile.get("name"))
            evaluations = result.by_profile.get(name, [])
            best_by_variant: dict[str, object] = {}
            for evaluation in evaluations:
                stats = evaluation.stats
                if not stats or not stats.enough_data or stats.n < 3:
                    continue
                key = stats.variant_key
                current = best_by_variant.get(key)
                if current is None or (evaluation.profit or 0) > (current.profit or 0):
                    best_by_variant[key] = evaluation
            for evaluation in best_by_variant.values():
                stats = evaluation.stats
                store.record_market(stats.variant_key, stats.n, stats.median, stats.p25, stats.p75)

            if not quiet:
                summary["notified"] += notifier.dispatch(evaluations, profile)

            store.set_profile_last_run(name)

            if verbose:
                stamp = datetime.now().strftime("%H:%M:%S")
                print(
                    f"[{stamp}] {name}: оценок {len(evaluations)}"
                )
                rows = report_rows(_rows(evaluations), 5)
                for row in rows:
                    if row["verdict"] in ("buy", "watch"):
                        print(
                            f"    {row['verdict']:<5} {row['title'][:48]:<48} "
                            f"{row['price']} ₽ → прибыль {int(row['profit'] or 0)} ₽ "
                            f"(маржа {row['margin'] or 0:.1f}%, n={row['n']})"
                        )

        if not quiet:
            for note in dict.fromkeys(result.paused):
                notifier.notify_text(
                    f"[источник встал] {note}. Сними проверку в окне: "
                    f"<code>python -m parser unblock avito</code> — окно откроется на той же "
                    f"странице, после решения источник включится сам."
                )

    store.log_event("cycle_done", payload=summary)
    return summary


async def serve(
    config: Config,
    fixtures=None,
    once: bool = False,
    cycle_minutes: Optional[int] = None,
    headless: bool = True,
    verbose: bool = True,
    max_cycles: Optional[int] = None,
) -> None:
    interval = int(cycle_minutes or config.get("runtime", "cycle_minutes", default=15))
    jitter = int(config.get("runtime", "jitter_minutes", default=2))
    cycles = 0
    while True:
        # force только для одиночного прохода: расписание профилей
        # (profile.interval_min) не должно обходиться каждым циклом.
        await run_cycle(config, fixtures=fixtures, headless=headless, force=once, verbose=verbose)
        cycles += 1
        if once or (max_cycles is not None and cycles >= max_cycles):
            return
        pause = interval * 60 + random.uniform(0, max(0, jitter) * 60)
        if verbose:
            print(f"следующий цикл через {int(pause // 60)} мин")
        await asyncio.sleep(pause)
