"""Сводка по базе: что собрано, что уведомлено, как двигался рынок."""

import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from parser.config import load_config  # noqa: E402
from parser.store import Store  # noqa: E402

CONFIG = pathlib.Path(__file__).resolve().parent.parent / "config.yaml"


def main() -> int:
    config = load_config(CONFIG)
    store = Store(config.db_path())
    store.init()
    with store._conn() as conn:
        offers = conn.execute("SELECT COUNT(*) AS c FROM offers").fetchone()["c"]
        specs = conn.execute("SELECT COUNT(*) AS c FROM offer_specs").fetchone()["c"]
        snapshots = conn.execute("SELECT COUNT(*) AS c FROM snapshots").fetchone()["c"]
        markets = conn.execute("SELECT COUNT(*) AS c FROM market_history").fetchone()["c"]
        notifications = conn.execute("SELECT COUNT(*) AS c FROM notifications").fetchone()["c"]
        events = conn.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"]

    print(f"база: {store.path}")
    print(f"предложений: {offers}, характеристик: {specs}, снимков: {snapshots}")
    print(f"записей рынка: {markets}, уведомлений: {notifications}, событий: {events}")

    with store._conn() as conn:
        rows = conn.execute(
            """SELECT o.title, o.price, m.median, m.n
               FROM offers o
               JOIN market_history m ON m.variant_key = o.variant_key
               WHERE o.price IS NOT NULL
               ORDER BY m.id DESC LIMIT 5"""
        ).fetchall()
    if rows:
        print("\nпоследние рынки:")
        for row in rows:
            print(f"  {row['title'][:48]:<48} {row['price']} ₽ | медиана {int(row['median'] or 0)} ₽ | n={row['n']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
