"""Persistencia: alertas (watches) y anuncios ya vistos (para avisar solo lo nuevo).

- SQLite por defecto (PC, Raspberry Pi, Docker con volumen).
- PostgreSQL si hay DATABASE_URL (Heroku: el disco del dyno se borra en cada reinicio, así que SQLite
  perdería las alertas y volvería a avisar de todo).
"""
from __future__ import annotations

import json
import logging
import random
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .models import Filters, Listing, Watch

log = logging.getLogger(__name__)

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id        TEXT    NOT NULL,
    url            TEXT    NOT NULL,
    name           TEXT    NOT NULL,
    filters        TEXT    NOT NULL,
    interval_s     INTEGER NOT NULL,
    paused         INTEGER NOT NULL DEFAULT 0,
    created_at     INTEGER NOT NULL,
    last_checked   INTEGER NOT NULL DEFAULT 0,
    fail_count     INTEGER NOT NULL DEFAULT 0,
    empty_count    INTEGER NOT NULL DEFAULT 0,
    health_alerted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS seen (
    watch_id   INTEGER NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
    code       TEXT    NOT NULL,
    price      REAL,
    first_seen INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL,
    PRIMARY KEY (watch_id, code)
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE INDEX IF NOT EXISTS idx_watches_chat ON watches(chat_id);
"""

# Mismas tablas en PostgreSQL. No toca las del bot anterior (reminders, notified_listings).
PG_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS watches (
        id             BIGSERIAL PRIMARY KEY,
        chat_id        TEXT    NOT NULL,
        url            TEXT    NOT NULL,
        name           TEXT    NOT NULL,
        filters        TEXT    NOT NULL,
        interval_s     INTEGER NOT NULL,
        paused         INTEGER NOT NULL DEFAULT 0,
        created_at     BIGINT  NOT NULL,
        last_checked   BIGINT  NOT NULL DEFAULT 0,
        fail_count     INTEGER NOT NULL DEFAULT 0,
        empty_count    INTEGER NOT NULL DEFAULT 0,
        health_alerted INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS seen (
        watch_id   BIGINT NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
        code       TEXT   NOT NULL,
        price      DOUBLE PRECISION,
        first_seen BIGINT NOT NULL,
        last_seen  BIGINT NOT NULL,
        PRIMARY KEY (watch_id, code)
    )""",
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
    "CREATE INDEX IF NOT EXISTS idx_watches_chat ON watches(chat_id)",
]


class Store:
    """`Store(path)` usa SQLite; `Store(database_url="postgres://...")` usa PostgreSQL."""

    def __init__(self, path: str | Path = ":memory:", database_url: str | None = None):
        self._lock = threading.RLock()
        self.pg = bool(database_url)
        self.database_url = database_url
        self.path = str(path)
        self._conn: Any = None
        self._connect()

    # ------------------------------------------------------------------ conexión
    def _connect(self) -> None:
        if self.pg:
            import psycopg2  # solo hace falta en Heroku / con DATABASE_URL

            sslmode = "disable" if any(h in self.database_url for h in ("@localhost", "@127.0.0.1")) else "require"
            self._conn = psycopg2.connect(self.database_url, sslmode=sslmode)
            self._conn.autocommit = False
            with self._conn.cursor() as cur:
                for stmt in PG_SCHEMA:
                    cur.execute(stmt)
            self._conn.commit()
            log.info("Base de datos: PostgreSQL")
            return
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SQLITE_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # pragma: no cover
            pass

    def _run(self, sql: str, args: Iterable[Any] = (), *, fetch: str | None = None, many: bool = False):
        """Ejecuta SQL con placeholders `?` en ambos motores. fetch: None | 'one' | 'all' | 'rowcount' | 'id'."""
        with self._lock:
            for attempt in (1, 2):
                try:
                    return self._exec(sql, args, fetch, many)
                except Exception as e:
                    if not self.pg or attempt == 2 or not _is_connection_error(e):
                        if self.pg:
                            try:
                                self._conn.rollback()
                            except Exception:
                                pass
                        raise
                    log.warning("Conexión con PostgreSQL perdida (%s); reconectando", e)
                    self.close()
                    self._connect()

    def _exec(self, sql: str, args: Iterable[Any], fetch: str | None, many: bool):
        if not self.pg:
            cur = self._conn.executemany(sql, args) if many else self._conn.execute(sql, tuple(args))
            out = _fetch(cur, fetch, lambda c: c.lastrowid)
            self._conn.commit()
            return out
        from psycopg2.extras import RealDictCursor

        q = sql.replace("?", "%s")
        if fetch == "id":
            q += " RETURNING id"
        with self._conn.cursor(cursor_factory=RealDictCursor) as cur:
            if many:
                cur.executemany(q, list(args))
            else:
                cur.execute(q, tuple(args))
            out = _fetch(cur, fetch, lambda c: c.fetchone()["id"])
        self._conn.commit()
        return out

    # ------------------------------------------------------------------ meta
    def get_meta(self, key: str) -> str | None:
        r = self._run("SELECT value FROM meta WHERE key = ?", (key,), fetch="one")
        return r["value"] if r else None

    def set_meta(self, key: str, value: str) -> None:
        self._run("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                  (key, value))

    def table_exists(self, name: str) -> bool:
        if self.pg:
            r = self._run("SELECT to_regclass(?) AS t", (f"public.{name}",), fetch="one")
            return bool(r and r["t"])
        return self._run("SELECT name FROM sqlite_master WHERE type='table' AND name = ?", (name,), fetch="one") is not None

    def query(self, sql: str, args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self._run(sql, args, fetch="all")]

    # ------------------------------------------------------------------ watches
    def add_watch(self, chat_id: str, url: str, name: str, filters: Filters, interval_s: int,
                  last_checked: int | None = None) -> Watch:
        now = int(time.time())
        watch_id = self._run(
            # last_checked = ahora: evita que el scheduler la tome antes de la búsqueda inicial
            "INSERT INTO watches (chat_id, url, name, filters, interval_s, created_at, last_checked) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(chat_id), url, name, json.dumps(filters.to_dict()), int(interval_s), now,
             int(now if last_checked is None else last_checked)),
            fetch="id",
        )
        w = self.get_watch(watch_id)
        assert w is not None
        return w

    @staticmethod
    def _row_to_watch(r: Any) -> Watch:
        return Watch(
            id=r["id"], chat_id=r["chat_id"], url=r["url"], name=r["name"],
            filters=Filters.from_dict(json.loads(r["filters"])), interval_s=r["interval_s"],
            paused=bool(r["paused"]), last_checked=r["last_checked"], fail_count=r["fail_count"],
            empty_count=r["empty_count"], health_alerted=bool(r["health_alerted"]),
        )

    def get_watch(self, watch_id: int, chat_id: str | None = None) -> Watch | None:
        q, args = "SELECT * FROM watches WHERE id = ?", [watch_id]
        if chat_id is not None:
            q += " AND chat_id = ?"
            args.append(str(chat_id))
        r = self._run(q, args, fetch="one")
        return self._row_to_watch(r) if r else None

    def list_watches(self, chat_id: str | None = None) -> list[Watch]:
        if chat_id is None:
            rows = self._run("SELECT * FROM watches ORDER BY id", fetch="all")
        else:
            rows = self._run("SELECT * FROM watches WHERE chat_id = ? ORDER BY id", (str(chat_id),), fetch="all")
        return [self._row_to_watch(r) for r in rows]

    def due_watches(self, now: int | None = None) -> list[Watch]:
        now = int(now or time.time())
        return [w for w in self.list_watches() if not w.paused and now - w.last_checked >= w.interval_s]

    def delete_watch(self, watch_id: int, chat_id: str) -> bool:
        return self._run("DELETE FROM watches WHERE id = ? AND chat_id = ?", (watch_id, str(chat_id)),
                         fetch="rowcount") > 0

    def set_paused(self, watch_id: int, chat_id: str, paused: bool) -> bool:
        return self._run("UPDATE watches SET paused = ? WHERE id = ? AND chat_id = ?",
                         (int(paused), watch_id, str(chat_id)), fetch="rowcount") > 0

    def update_status(self, watch_id: int, *, last_checked: int | None = None, fail_count: int | None = None,
                      empty_count: int | None = None, health_alerted: bool | None = None) -> None:
        sets, args = [], []
        for col, val in (("last_checked", last_checked), ("fail_count", fail_count),
                         ("empty_count", empty_count), ("health_alerted", health_alerted)):
            if val is not None:
                sets.append(f"{col} = ?")
                args.append(int(val))
        if not sets:
            return
        args.append(watch_id)
        self._run(f"UPDATE watches SET {', '.join(sets)} WHERE id = ?", args)

    # ------------------------------------------------------------------ seen
    def seen_prices(self, watch_id: int) -> dict[str, float | None]:
        rows = self._run("SELECT code, price FROM seen WHERE watch_id = ?", (watch_id,), fetch="all")
        return {r["code"]: r["price"] for r in rows}

    def mark_seen(self, watch_id: int, listings: list[Listing]) -> None:
        if not listings:
            return
        now = int(time.time())
        self._run(
            """INSERT INTO seen (watch_id, code, price, first_seen, last_seen) VALUES (?,?,?,?,?)
               ON CONFLICT(watch_id, code) DO UPDATE SET price = excluded.price, last_seen = excluded.last_seen""",
            [(watch_id, l.code, l.price, now, now) for l in listings],
            many=True,
        )

    def prune_seen(self, older_than_days: int = 60) -> int:
        cutoff = int(time.time()) - older_than_days * 86400
        return self._run("DELETE FROM seen WHERE last_seen < ?", (cutoff,), fetch="rowcount")


def _fetch(cur: Any, fetch: str | None, last_id) -> Any:
    if fetch == "one":
        return cur.fetchone()
    if fetch == "all":
        return cur.fetchall()
    if fetch == "rowcount":
        return cur.rowcount
    if fetch == "id":
        return last_id(cur)
    return None


def _is_connection_error(e: Exception) -> bool:
    try:
        import psycopg2
    except ImportError:  # pragma: no cover
        return False
    return isinstance(e, (psycopg2.OperationalError, psycopg2.InterfaceError))


def open_store(settings: Any) -> Store:
    """Postgres si hay DATABASE_URL; si no, SQLite en DATA_DIR."""
    if getattr(settings, "database_url", ""):
        return Store(database_url=settings.database_url)
    return Store(settings.db_path)


def spread_start(interval_s: int) -> int:
    """last_checked aleatorio para que las alertas importadas no se revisen todas a la vez."""
    return int(time.time()) - random.randint(0, max(0, int(interval_s) - 60))
