"""Despliegue en Heroku: Postgres opcional, importación de `reminders` y caché de páginas."""
import asyncio
import os

import pytest

from swappa_monitor.config import Settings
from swappa_monitor.legacy import META_KEY, import_from_same_db, reminders_to_watches
from swappa_monitor.models import Filters, Listing, ScrapeResult
from swappa_monitor.scraper import SwappaScraper
from swappa_monitor.storage import Store

URL = "https://swappa.com/listings/apple-iphone-15"


def legacy_rows():
    base = {"chat_id": "111", "url": URL, "max_price": 420.0, "min_battery": 97, "frequency_seconds": 900}
    return [
        dict(base, id=1, condition="Good", device_name="iPhone 15"),
        dict(base, id=2, condition="Mint", device_name="iPhone 15"),       # se une con la anterior
        dict(base, id=3, condition="Mint", device_name="iPhone 15"),       # duplicada exacta
        dict(base, id=4, chat_id="222", condition="good", device_name=None),  # otro chat: aparte
        {"id": 5, "chat_id": "111", "url": "https://swappa.com/listings/apple-airpods-3rd-gen", "max_price": 75.0,
         "min_battery": 0, "frequency_seconds": 60, "condition": "Used", "device_name": "AirPods 3rd Gen"},
        {"id": 6, "chat_id": "111", "url": "https://example.com/x", "max_price": 1, "min_battery": 0,
         "frequency_seconds": 900, "condition": "Good", "device_name": "x"},
    ]


def test_reminders_grouped_by_condition():
    watches, warnings = reminders_to_watches(legacy_rows(), 600)
    assert len(watches) == 3
    a = next(w for w in watches if w["chat_id"] == "111" and w["url"] == URL)
    assert a["filters"].conditions == ["mint", "good"] and a["count"] == 3 and a["interval_s"] == 900
    b = next(w for w in watches if w["chat_id"] == "222")
    assert b["name"] == "Apple iPhone 15" and b["filters"].conditions == ["good"]
    airpods = next(w for w in watches if "airpods" in w["url"])
    assert airpods["filters"].conditions == [] and airpods["interval_s"] == 600   # mínimo 10 min
    assert any("Used" in w for w in warnings) and any("example.com" in w for w in warnings)


def test_import_from_same_db_runs_once(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    store._run("CREATE TABLE reminders (id INTEGER, chat_id TEXT, url TEXT, max_price REAL, condition TEXT, "
               "min_battery INTEGER, frequency_seconds INTEGER, device_name TEXT)")
    for r in legacy_rows():
        store._run("INSERT INTO reminders VALUES (?,?,?,?,?,?,?,?)",
                   (r["id"], r["chat_id"], r["url"], r["max_price"], r["condition"], r["min_battery"],
                    r["frequency_seconds"], r["device_name"]))
    assert import_from_same_db(store, 600) == 3
    assert store.get_meta(META_KEY)
    assert import_from_same_db(store, 600) == 0          # no se duplica en el siguiente arranque
    assert len(store.list_watches()) == 3


def test_import_without_legacy_table(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    assert import_from_same_db(store, 600) == 0 and store.list_watches() == []


def test_fetch_cache_shares_same_url(tmp_path):
    sc = SwappaScraper(Settings(data_dir=tmp_path))
    calls = []

    async def fake_start():
        return None

    async def fake_fetch(url, pages, stop_above=None):
        calls.append(url)
        return ScrapeResult(listings=[Listing(code="LAAA00001", url="u", price=1)], pages_loaded=1)

    sc.start, sc._fetch_uncached = fake_start, fake_fetch

    async def go():
        a = await sc.fetch(URL, 3)
        a.listings.clear()                      # el que llama puede modificar su copia
        b = await sc.fetch(URL, 3)
        c = await sc.fetch(URL + "-pro", 3)
        d = await sc.fetch(URL, 3, use_cache=False)
        return b, c, d

    b, _, _ = asyncio.run(go())
    assert calls == [URL, URL + "-pro", URL] and len(b.listings) == 1


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="sin TEST_DATABASE_URL (PostgreSQL)")
def test_postgres_store_roundtrip():
    store = Store(database_url=os.environ["TEST_DATABASE_URL"])
    w = store.add_watch("1", URL, "X", Filters(max_price=500, conditions=["good"]), 600)
    assert store.get_watch(w.id, "1").filters.conditions == ["good"]
    store.mark_seen(w.id, [Listing(code="LAAA00001", url="u", price=450.0)])
    store.mark_seen(w.id, [Listing(code="LAAA00001", url="u", price=420.0)])
    assert store.seen_prices(w.id) == {"LAAA00001": 420.0}
    store.update_status(w.id, last_checked=5, fail_count=2, health_alerted=True)
    got = store.get_watch(w.id)
    assert got.fail_count == 2 and got.health_alerted and w.id in [x.id for x in store.due_watches()]
    assert store.set_paused(w.id, "1", True) and not store.due_watches()
    store.set_meta("k", "v"); store.set_meta("k", "v2")
    assert store.get_meta("k") == "v2"
    assert store.delete_watch(w.id, "1") and store.seen_prices(w.id) == {}
    store.close()


def test_pairs_with_condition_in_url_share_one_search():
    rows = [{"chat_id": "5", "url": f"{URL}?condition={c}&carrier=unlocked&color=&sort=price_low", "max_price": 420.0,
             "min_battery": 95, "frequency_seconds": 900, "condition": c.capitalize(), "device_name": "iPhone 15"}
            for c in ("good", "mint")]
    rows.append(dict(rows[0], chat_id="6"))                     # mismo URL, otro chat: se conserva tal cual
    watches, _ = reminders_to_watches(rows, 600)
    assert len(watches) == 2
    merged = next(w for w in watches if w["chat_id"] == "5")
    assert merged["url"] == f"{URL}?carrier=unlocked&sort=price_low"
    assert merged["filters"].conditions == ["mint", "good"]
    single = next(w for w in watches if w["chat_id"] == "6")
    assert single["url"] == rows[0]["url"] and single["filters"].conditions == ["good"]
