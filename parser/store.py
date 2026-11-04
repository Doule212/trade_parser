"""Хранилище: предложения, провенанс характеристик, история наблюдений, источники.

SQLite выбран для MVP; схема переносится на PostgreSQL один-в-один.
"""

from __future__ import annotations

import contextlib
import json
import pathlib
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from .dedup import content_hash
from .models import Offer, Spec, utcnow


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


SCHEMA = """
CREATE TABLE IF NOT EXISTS offers (
    id           INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    external_id  TEXT NOT NULL,
    url          TEXT,
    image        TEXT,
    images       TEXT,
    category     TEXT,
    title        TEXT,
    price        INTEGER,
    currency     TEXT,
    condition    TEXT,
    region       TEXT,
    delivery     INTEGER,
    seller       TEXT,
    description  TEXT,
    params       TEXT,
    available    INTEGER,
    variant_key  TEXT,
    is_own       INTEGER DEFAULT 0,
    is_part      INTEGER DEFAULT 0,
    views_total  INTEGER,
    views_today  INTEGER,
    details_at   TEXT,
    first_seen   TEXT,
    last_seen    TEXT,
    last_hash    TEXT,
    UNIQUE(source, external_id)
);

CREATE TABLE IF NOT EXISTS offer_specs (
    offer_id    INTEGER NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT,
    provenance  TEXT,
    confidence  REAL,
    fragment    TEXT,
    PRIMARY KEY (offer_id, key)
);

CREATE TABLE IF NOT EXISTS snapshots (
    id           INTEGER PRIMARY KEY,
    offer_id     INTEGER NOT NULL,
    observed_at  TEXT NOT NULL,
    price        INTEGER,
    condition    TEXT,
    available    INTEGER,
    content_hash TEXT NOT NULL,
    UNIQUE (offer_id, content_hash)
);

CREATE TABLE IF NOT EXISTS source_state (
    name                TEXT PRIMARY KEY,
    enabled             INTEGER DEFAULT 1,
    consecutive_errors  INTEGER DEFAULT 0,
    paused_reason       TEXT,
    paused_url          TEXT,
    next_run_at         TEXT,
    last_ok_at          TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY,
    ts       TEXT NOT NULL,
    kind     TEXT NOT NULL,
    offer_id INTEGER,
    payload  TEXT
);

CREATE TABLE IF NOT EXISTS profile_state (
    name        TEXT PRIMARY KEY,
    last_run_at TEXT
);

CREATE TABLE IF NOT EXISTS market_history (
    id           INTEGER PRIMARY KEY,
    variant_key  TEXT NOT NULL,
    computed_at  TEXT NOT NULL,
    n            INTEGER NOT NULL,
    median       REAL,
    p25          REAL,
    p75          REAL
);

CREATE TABLE IF NOT EXISTS notifications (
    id        INTEGER PRIMARY KEY,
    offer_id  INTEGER NOT NULL,
    verdict   TEXT NOT NULL,
    price     INTEGER,
    channel   TEXT NOT NULL,
    sent_at   TEXT NOT NULL,
    payload   TEXT,
    UNIQUE (offer_id, verdict, price)
);

CREATE INDEX IF NOT EXISTS idx_offers_variant ON offers (variant_key);
CREATE INDEX IF NOT EXISTS idx_snapshots_offer ON snapshots (offer_id);
"""


class Store:
    def __init__(self, path: pathlib.Path | str):
        self.path = pathlib.Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextlib.contextmanager
    def _conn(self):
        """Соединение, которое действительно закрывается: Windows держит файл."""
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init(self) -> None:
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Досоздаёт колонки, появившиеся позже: база не пересоздаётся."""
        # TODO: проверял только на sqlite 3.45, на старых сборках ALTER TABLE
        # без DEFAULT может ругаться. На живых данных не воспроизводил.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(source_state)")}
        if "paused_url" not in columns:
            conn.execute("ALTER TABLE source_state ADD COLUMN paused_url TEXT")
        offer_columns = {row["name"] for row in conn.execute("PRAGMA table_info(offers)")}
        if "image" not in offer_columns:
            conn.execute("ALTER TABLE offers ADD COLUMN image TEXT")
        if "images" not in offer_columns:
            conn.execute("ALTER TABLE offers ADD COLUMN images TEXT")
        if "category" not in offer_columns:
            conn.execute("ALTER TABLE offers ADD COLUMN category TEXT")
        for column, kind in (("views_total", "INTEGER"), ("views_today", "INTEGER"), ("details_at", "TEXT")):
            if column not in offer_columns:
                conn.execute(f"ALTER TABLE offers ADD COLUMN {column} {kind}")

    # --- предложения -------------------------------------------------------

    def upsert_offer(self, offer: Offer) -> tuple[int, bool, bool]:
        """Возвращает (id, изменилось ли наблюдаемое состояние, новое ли предложение)."""
        now = utcnow()
        is_new = False
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id, last_hash, description, params, seller, condition, region, "
                "views_total, views_today, details_at "
                "FROM offers WHERE source = ? AND external_id = ?",
                (offer.source, offer.external_id),
            ).fetchone()

            if row is None:
                digest = content_hash(offer)
                cur = conn.execute(
                    """INSERT INTO offers (source, external_id, url, image, images, category, title, price, currency,
                        condition, region, delivery, seller, description, params, available,
                        variant_key, is_own, is_part, views_total, views_today, details_at,
                        first_seen, last_seen, last_hash)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        offer.source, offer.external_id, offer.url, offer.image,
                        json.dumps(offer.images or [], ensure_ascii=False), offer.category,
                        offer.title, offer.price,
                        offer.currency, offer.condition, offer.region,
                        None if offer.delivery is None else int(offer.delivery),
                        offer.seller, offer.description, offer.params,
                        None if offer.available is None else int(offer.available),
                        offer.variant_key, int(offer.is_own), int(offer.is_part),
                        offer.views_total, offer.views_today, offer.details_at,
                        now, now, digest,
                    ),
                )
                offer_id = int(cur.lastrowid)
                changed = True
                is_new = True
            else:
                # В выдаче нет описания, характеристик и просмотров — они приходят
                # только с карточки. Пустое поле не должно стирать прочитанное.
                for field in ("description", "params", "seller", "condition", "region"):
                    if not getattr(offer, field) and row[field]:
                        setattr(offer, field, row[field])
                if offer.views_total is None:
                    offer.views_total = row["views_total"]
                if offer.views_today is None:
                    offer.views_today = row["views_today"]
                if not offer.details_at:
                    offer.details_at = row["details_at"]
                digest = content_hash(offer)
                offer_id = int(row["id"])
                changed = row["last_hash"] != digest
                conn.execute(
                    """UPDATE offers SET url=?, image=?, images=?, category=?, title=?, price=?, condition=?, region=?,
                        delivery=?, seller=?, description=?, params=?, available=?,
                        variant_key=?, is_own=?, is_part=?, views_total=?, views_today=?, details_at=?,
                        last_seen=?, last_hash=?
                       WHERE id=?""",
                    (
                        offer.url, offer.image, json.dumps(offer.images or [], ensure_ascii=False),
                        offer.category, offer.title, offer.price,
                        offer.condition, offer.region,
                        None if offer.delivery is None else int(offer.delivery),
                        offer.seller, offer.description, offer.params,
                        None if offer.available is None else int(offer.available),
                        offer.variant_key, int(offer.is_own), int(offer.is_part),
                        offer.views_total, offer.views_today, offer.details_at,
                        now, digest, offer_id,
                    ),
                )

            if changed:
                conn.execute(
                    """INSERT OR IGNORE INTO snapshots
                       (offer_id, observed_at, price, condition, available, content_hash)
                       VALUES (?,?,?,?,?,?)""",
                    (
                        offer_id, now, offer.price, offer.condition,
                        None if offer.available is None else int(offer.available), digest,
                    ),
                )
            conn.execute("DELETE FROM offer_specs WHERE offer_id = ?", (offer_id,))
            conn.executemany(
                """INSERT INTO offer_specs (offer_id, key, value, provenance, confidence, fragment)
                   VALUES (?,?,?,?,?,?)""",
                [
                    (offer_id, spec.key, spec.value, spec.provenance, spec.confidence, spec.fragment)
                    for spec in offer.specs.values()
                ],
            )
        offer.db_id = offer_id
        return offer_id, changed, is_new

    def load_offers(self, sources: Optional[Iterable[str]] = None,
                    active_only: bool = True) -> list[Offer]:
        query = "SELECT * FROM offers"
        params: list = []
        clauses = []
        if sources:
            placeholders = ",".join("?" for _ in sources)
            clauses.append(f"source IN ({placeholders})")
            params.extend(sources)
        if active_only:
            clauses.append("(available IS NULL OR available = 1)")
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY last_seen DESC"

        offers: list[Offer] = []
        with self._conn() as conn:
            rows = conn.execute(query, params).fetchall()
            for row in rows:
                specs = self._load_specs(conn, int(row["id"]))
                offers.append(self._to_offer(row, specs))
        return offers

    def _load_specs(self, conn: sqlite3.Connection, offer_id: int) -> dict[str, Spec]:
        rows = conn.execute(
            "SELECT key, value, provenance, confidence, fragment FROM offer_specs WHERE offer_id = ?",
            (offer_id,),
        ).fetchall()
        return {
            r["key"]: Spec(r["key"], r["value"], r["provenance"], r["confidence"], r["fragment"])
            for r in rows
        }

    def _to_offer(self, row: sqlite3.Row, specs: dict[str, Spec]) -> Offer:
        try:
            images = json.loads(row["images"]) if row["images"] else []
        except (json.JSONDecodeError, TypeError):
            images = []
        return Offer(
            source=row["source"],
            external_id=row["external_id"],
            url=row["url"] or "",
            title=row["title"] or "",
            price=row["price"],
            currency=row["currency"] or "RUB",
            image=row["image"],
            images=images if isinstance(images, list) else [],
            category=row["category"],
            condition=row["condition"],
            region=row["region"],
            delivery=None if row["delivery"] is None else bool(row["delivery"]),
            seller=row["seller"],
            description=row["description"],
            params=row["params"],
            available=None if row["available"] is None else bool(row["available"]),
            observed_at=row["last_seen"],
            views_total=row["views_total"],
            views_today=row["views_today"],
            details_at=row["details_at"],
            specs=specs,
            variant_key=row["variant_key"],
            is_own=bool(row["is_own"]),
            is_part=bool(row["is_part"]),
            db_id=int(row["id"]),
        )

    def snapshot_count(self, offer_id: int) -> int:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM snapshots WHERE offer_id = ?", (offer_id,)
            ).fetchone()
            return int(row["c"])

    def detailed_ids(self, source: str, external_ids: list[str]) -> set[str]:
        """Какие карточки уже прочитаны целиком: повторно их не запрашиваем."""
        ids = [value for value in external_ids if value]
        if not ids:
            return set()
        placeholders = ",".join("?" for _ in ids)
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT external_id FROM offers WHERE source = ? AND details_at IS NOT NULL "
                f"AND external_id IN ({placeholders})",
                [source, *ids],
            ).fetchall()
            return {row["external_id"] for row in rows}

    # --- состояние источников ---------------------------------------------

    def get_source_state(self, name: str) -> dict:
        with self._conn() as conn:
            conn.execute("INSERT OR IGNORE INTO source_state (name) VALUES (?)", (name,))
            row = conn.execute("SELECT * FROM source_state WHERE name = ?", (name,)).fetchone()
            return dict(row)

    def set_source_paused(self, name: str, reason: str, probe_in_min: int = 30,
                          url: Optional[str] = None) -> None:
        next_probe = (datetime.now(timezone.utc) + timedelta(minutes=max(1, probe_in_min)))
        with self._conn() as conn:
            conn.execute("INSERT OR IGNORE INTO source_state (name) VALUES (?)", (name,))
            conn.execute(
                "UPDATE source_state SET enabled = 0, paused_reason = ?, paused_url = COALESCE(?, paused_url), "
                "next_run_at = ? WHERE name = ?",
                (reason, url, next_probe.replace(microsecond=0).isoformat(), name),
            )

    def paused_url(self, name: str) -> Optional[str]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT paused_url FROM source_state WHERE name = ?", (name,)
            ).fetchone()
            return row["paused_url"] if row else None

    def probe_due(self, name: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT enabled, next_run_at FROM source_state WHERE name = ?", (name,)
            ).fetchone()
            if row is None or row["enabled"]:
                return False
            stamp = _parse_iso(row["next_run_at"])
            return stamp is None or stamp <= datetime.now(timezone.utc)

    def set_source_enabled(self, name: str, enabled: bool) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE source_state SET enabled = ?, paused_reason = NULL WHERE name = ?",
                (1 if enabled else 0, name),
            )

    def note_source_ok(self, name: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE source_state SET consecutive_errors = 0, last_ok_at = ? WHERE name = ?",
                (utcnow(), name),
            )

    def note_source_error(self, name: str, limit: int) -> int:
        with self._conn() as conn:
            conn.execute(
                "UPDATE source_state SET consecutive_errors = consecutive_errors + 1 WHERE name = ?",
                (name,),
            )
            row = conn.execute(
                "SELECT consecutive_errors FROM source_state WHERE name = ?", (name,)
            ).fetchone()
            errors = int(row["consecutive_errors"]) if row else 0
            if errors >= limit:
                conn.execute(
                    "UPDATE source_state SET enabled = 0, paused_reason = ? WHERE name = ?",
                    (f"серия ошибок: {errors}", name),
                )
            return errors

    # --- журнал ------------------------------------------------------------

    def log_event(self, kind: str, offer_id: Optional[int] = None, payload: Optional[dict] = None) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO events (ts, kind, offer_id, payload) VALUES (?,?,?,?)",
                (utcnow(), kind, offer_id, json.dumps(payload or {}, ensure_ascii=False)),
            )

    def recent_events(self, limit: int = 20) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # --- расписание и рынок ------------------------------------------------

    def profile_last_run(self, name: str) -> Optional[str]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT last_run_at FROM profile_state WHERE name = ?", (name,)
            ).fetchone()
            return row["last_run_at"] if row else None

    def set_profile_last_run(self, name: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO profile_state (name, last_run_at) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET last_run_at = excluded.last_run_at",
                (name, utcnow()),
            )

    def record_market(self, variant_key: str, n: int, median_price: Optional[float],
                      p25: Optional[float], p75: Optional[float]) -> None:
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO market_history (variant_key, computed_at, n, median, p25, p75)
                   VALUES (?,?,?,?,?,?)""",
                (variant_key, utcnow(), n, median_price, p25, p75),
            )

    def market_history(self, variant_key: str, limit: int = 20) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM market_history WHERE variant_key = ? ORDER BY id DESC LIMIT ?",
                (variant_key, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- уведомления -------------------------------------------------------

    def was_notified(self, offer_id: int, verdict: str, price: Optional[int]) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM notifications WHERE offer_id = ? AND verdict = ? "
                "AND ((price IS NULL AND ? IS NULL) OR price = ?)",
                (offer_id, verdict, price, price),
            ).fetchone()
            return row is not None

    def mark_notified(self, offer_id: int, verdict: str, price: Optional[int],
                      channel: str, payload: Optional[dict] = None) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO notifications (offer_id, verdict, price, channel, sent_at, payload) "
                "VALUES (?,?,?,?,?,?)",
                (offer_id, verdict, price, channel, utcnow(), json.dumps(payload or {}, ensure_ascii=False)),
            )

    def price_points(self, offer_id: int, limit: int = 50) -> list[int]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT price FROM snapshots WHERE offer_id = ? AND price IS NOT NULL "
                "ORDER BY id DESC LIMIT ?",
                (offer_id, limit),
            ).fetchall()
            return [int(r["price"]) for r in rows]
