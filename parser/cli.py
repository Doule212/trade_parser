"""Командная строка парсера."""

import argparse
import asyncio
import json
import pathlib
import sys

from .config import ConfigError, load_config
from .daemon import serve
from .evaluate import evaluate
from .pipeline import profile_pool, report_rows, scan
from .store import Store

DEFAULT_CONFIG = pathlib.Path(__file__).resolve().parent.parent / "config.yaml"


def fmt(value, digits: int = 0, dash: str = "—") -> str:
    if value is None:
        return dash
    if digits:
        return f"{value:,.{digits}f}".replace(",", " ")
    return f"{int(round(value)):,}".replace(",", " ")


def print_table(rows: list[dict]) -> None:
    if not rows:
        print("находок нет: выборка пуста или все предложения исключены")
        return
    header = f"{'ВЕРДИКТ':<10}{'ЦЕНА':>8}{'ПРОДАЖА':>9}{'ПРИБЫЛЬ':>9}{'МАРЖА':>7}{'БАЛЛ':>6}{'УВЕР':>6}{'N':>4}  ТОВАР"
    print(header)
    print("-" * len(header))
    for row in rows:
        print(
            f"{row['verdict']:<10}{fmt(row['price']):>8}{fmt(row['sale']):>9}"
            f"{fmt(row['profit']):>9}{fmt(row['margin'], 0):>7}{fmt(row['score']):>6}"
            f"{fmt(row['confidence']):>6}{row['n']:>4}  {row['title']}"
        )


def print_details(rows: list[dict], limit: int = 5) -> None:
    for row in rows[:limit]:
        if row["verdict"] not in ("buy", "watch"):
            continue
        print()
        print(f"[{row['verdict']}] {row['title']}")
        print(f"  источник: {row['source']}  {row['url']}")
        print(f"  цена: {fmt(row['price'])} ₽ | продажа: {fmt(row['sale'])} ₽ | прибыль: {fmt(row['profit'])} ₽"
              f" | маржа: {fmt(row['margin'], 1)}% | n={row['n']}")
        if row["missing"]:
            print(f"  нет данных: {', '.join(row['missing'])}")
        for reason in row["reasons"]:
            print(f"  причина: {reason}")


async def cmd_scan(args) -> int:
    config = load_config(args.config)
    fixtures = [pathlib.Path(p) for p in args.fixture] if args.fixture else None
    if fixtures:
        for path in fixtures:
            if not path.exists():
                print(f"нет файла: {path}", file=sys.stderr)
                return 2
    result = await scan(
        config,
        profile_name=args.profile,
        source_names=args.source,
        fixtures=fixtures,
        headless=not args.headed,
        max_pages_override=args.pages,
    )
    if args.json:
        print(json.dumps(
            {
                "summary": result.as_dict(),
                "rows": report_rows(result, args.top),
            },
            ensure_ascii=False,
            indent=2,
        ))
        return 0

    print(f"получено карточек: {result.received}, новых: {result.new}, изменённых: {result.changed}")
    if result.paused:
        for note in result.paused:
            print(f"источник на паузе: {note}")
    if result.skipped and args.verbose:
        print(f"исключено: {len(result.skipped)}")
        for note in result.skipped[:5]:
            print(f"  - {note}")
    print()
    rows = report_rows(result, args.top)
    print_table(rows)
    print_details(rows)
    return 0


def cmd_report(args) -> int:
    config = load_config(args.config)
    store = Store(config.db_path())
    store.init()
    profiles = [config.profile(args.profile)] if args.profile else config.profiles
    all_rows: list[dict] = []
    for profile in profiles:
        pool = profile_pool(store, profile)
        evaluations = [evaluate(offer, pool, config, profile) for offer in pool]
        evaluations.sort(key=lambda e: (e.verdict == "buy", e.profit or 0), reverse=True)
        for evaluation in evaluations[: args.top]:
            offer = evaluation.offer
            all_rows.append(
                {
                    "verdict": evaluation.verdict,
                    "title": offer.title[:64],
                    "price": offer.price,
                    "sale": evaluation.expected_sale,
                    "profit": evaluation.profit,
                    "margin": evaluation.margin_pct,
                    "score": evaluation.score,
                    "confidence": evaluation.confidence,
                    "n": evaluation.stats.n if evaluation.stats else 0,
                    "source": offer.source,
                    "url": offer.url,
                    "missing": evaluation.missing,
                    "reasons": evaluation.reasons,
                }
            )
    if args.json:
        print(json.dumps(all_rows, ensure_ascii=False, indent=2))
        return 0
    print_table(all_rows)
    print_details(all_rows)
    return 0


async def cmd_serve(args) -> int:
    config = load_config(args.config)
    fixtures = [pathlib.Path(p) for p in args.fixture] if args.fixture else None
    if fixtures:
        for path in fixtures:
            if not path.exists():
                print(f"нет файла: {path}", file=sys.stderr)
                return 2
    await serve(
        config,
        fixtures=fixtures,
        once=args.once,
        cycle_minutes=args.cycle,
        headless=not args.headed,
        verbose=not args.quiet,
        max_cycles=args.cycles,
    )
    return 0


def cmd_unblock(args) -> int:
    from .unblock import open_for_solving

    config = load_config(args.config)
    ok = asyncio.run(open_for_solving(config, args.name, timeout_sec=args.timeout))
    if ok:
        print("готово: источник включён")
        return 0
    print("не вышло: источник остался на паузе", file=sys.stderr)
    return 1


def cmd_ingest(args) -> int:
    from .ingest import ingest_dir

    config = load_config(args.config)
    inbox = pathlib.Path(args.dir) if args.dir else (config.base_dir / "inbox")
    summary = ingest_dir(config, inbox, archive=not args.keep)
    print(f"файлов: {summary['files']}, новых предложений: {summary['new']}, "
          f"исключено: {summary['skipped']}")
    for error in summary["errors"]:
        print(f"  ошибка: {error['file']} — {error['error']}")
    return 0


def cmd_sources(args) -> int:
    config = load_config(args.config)
    store = Store(config.db_path())
    store.init()
    for name in (config.get("sources") or {}):
        state = store.get_source_state(name)
        status = "включён" if state.get("enabled", 1) else "на паузе"
        reason = f" ({state['paused_reason']})" if state.get("paused_reason") else ""
        errors = state.get("consecutive_errors") or 0
        print(f"{name:<10} {status:<10} ошибок подряд: {errors}{reason}")
    return 0


def cmd_reset_source(args) -> int:
    config = load_config(args.config)
    store = Store(config.db_path())
    store.init()
    store.set_source_enabled(args.name, True)
    print(f"{args.name}: включён заново")
    return 0


def cmd_init(args) -> int:
    config = load_config(args.config)
    store = Store(config.db_path())
    store.init()
    print(f"база готова: {store.path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="parser", description="Сбор и оценка предложений")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="путь к config.yaml")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="собрать выдачу и оценить")
    p_scan.add_argument("--profile", help="имя профиля (по умолчанию все активные)")
    p_scan.add_argument("--source", action="append", help="источник, можно повторять")
    p_scan.add_argument("--fixture", action="append", help="HTML-файл вместо сети, можно повторять")
    p_scan.add_argument("--pages", type=int, help="переопределить число страниц")
    p_scan.add_argument("--headed", action="store_true", help="браузер с окном")
    p_scan.add_argument("--top", type=int, default=15)
    p_scan.add_argument("--json", action="store_true")
    p_scan.add_argument("--verbose", action="store_true")
    p_scan.set_defaults(func=cmd_scan)

    p_report = sub.add_parser("report", help="пересчитать из базы")
    p_report.add_argument("--profile")
    p_report.add_argument("--top", type=int, default=20)
    p_report.add_argument("--json", action="store_true")
    p_report.set_defaults(func=cmd_report)

    p_sources = sub.add_parser("sources", help="состояние источников")
    p_sources.set_defaults(func=cmd_sources)

    p_serve = sub.add_parser("serve", help="постоянный цикл с уведомлениями")
    p_serve.add_argument("--once", action="store_true", help="один цикл и выход")
    p_serve.add_argument("--cycle", type=int, help="интервал цикла в минутах")
    p_serve.add_argument("--cycles", type=int, help="остановиться после N циклов")
    p_serve.add_argument("--fixture", action="append", help="HTML-файл вместо сети")
    p_serve.add_argument("--headed", action="store_true")
    p_serve.add_argument("--quiet", action="store_true")
    p_serve.set_defaults(func=cmd_serve)

    sub.add_parser("watch", help="синоним serve").set_defaults(func=cmd_serve)

    p_reset = sub.add_parser("reset-source", help="снять паузу с источника")
    p_reset.add_argument("name")
    p_reset.set_defaults(func=cmd_reset_source)

    p_unblock = sub.add_parser("unblock", help="открыть страницу проверки и дождаться решения")
    p_unblock.add_argument("name")
    p_unblock.add_argument("--timeout", type=int, default=600, help="секунд ждать проверку")
    p_unblock.set_defaults(func=cmd_unblock)

    p_ingest = sub.add_parser("ingest", help="разобрать сохранённые страницы из папки")
    p_ingest.add_argument("--dir", help="папка с HTML (по умолчанию ./inbox)")
    p_ingest.add_argument("--keep", action="store_true", help="не переносить файлы в done/")
    p_ingest.set_defaults(func=cmd_ingest)

    p_init = sub.add_parser("init", help="создать базу")
    p_init.set_defaults(func=cmd_init)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Windows-консоль по умолчанию cp1252: кириллическая таблица падала
    # с UnicodeEncodeError ещё до вывода строки.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        if asyncio.iscoroutinefunction(args.func):
            return asyncio.run(args.func(args))
        return args.func(args)
    except ConfigError as exc:
        print(f"конфигурация: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("остановлено", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
