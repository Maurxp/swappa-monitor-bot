import asyncio

from swappa_monitor.config import Settings
from swappa_monitor.models import Filters, Listing, ScrapeResult
from swappa_monitor.monitor import run_watch
from swappa_monitor.notifier import format_alert
from swappa_monitor.storage import Store


class FakeScraper:
    def __init__(self, batches):
        self.batches = list(batches)

    async def fetch(self, url, max_pages=3, **kw):
        item = self.batches.pop(0)
        if isinstance(item, Exception):
            raise item
        listings, total = item
        return ScrapeResult(listings=listings, pages_loaded=1, total_reported=total)


def mk(code, price, **kw):
    return Listing(code=code, url=f"https://swappa.com/listing/view/{code}", price=price, condition="good",
                   battery=95, title="Good X - Unlocked, 128 GB, Blue", **kw)


def run(coro):
    return asyncio.run(coro)


def test_only_new_and_price_drops(tmp_path):
    s = Settings(data_dir=tmp_path)
    store = Store(s.db_path)
    w = store.add_watch("1", "https://swappa.com/listings/x", "X", Filters(max_price=500), 600)
    scraper = FakeScraper([
        ([mk("LAAA00001", 450), mk("LAAA00002", 520)], 2),          # creación (full): 1 cumple
        ([mk("LAAA00001", 450), mk("LAAA00003", 400)], 2),          # 1 nuevo
        ([mk("LAAA00001", 420), mk("LAAA00003", 400)], 2),          # bajada de precio
        ([mk("LAAA00001", 420), mk("LAAA00003", 400)], 2),          # nada
    ])
    o = run(run_watch(scraper, store, store.get_watch(w.id), s, full=True))
    assert o.matched == 1 and "LAAA00001" in o.messages[0]
    o = run(run_watch(scraper, store, store.get_watch(w.id), s))
    assert o.new == 1 and "LAAA00003" in o.messages[0] and "LAAA00001" not in o.messages[0]
    o = run(run_watch(scraper, store, store.get_watch(w.id), s))
    assert o.drops == 1 and "<s>$450</s>" in o.messages[0]
    o = run(run_watch(scraper, store, store.get_watch(w.id), s))
    assert o.messages == []


def test_health_alert_and_error_recovery(tmp_path):
    s = Settings(data_dir=tmp_path)
    store = Store(s.db_path)
    w = store.add_watch("1", "https://swappa.com/listings/x", "X", Filters(), 600)
    scraper = FakeScraper([([], 441), ([], 441)] + [RuntimeError("timeout")] * 3 + [([mk("LAAA00009", 10)], 1)])
    o = run(run_watch(scraper, store, store.get_watch(w.id), s))
    assert any("cambiado" in m for m in o.messages)           # 441 anuncios pero 0 leídos -> alerta
    o = run(run_watch(scraper, store, store.get_watch(w.id), s))
    assert o.messages == []                                     # no se repite la alerta
    for _ in range(2):                                          # fallos sueltos: sin aviso
        o = run(run_watch(scraper, store, store.get_watch(w.id), s))
        assert o.error and o.messages == []
    o = run(run_watch(scraper, store, store.get_watch(w.id), s))
    assert o.error and "No pude conectar" in o.messages[0]      # 3.er fallo seguido: aviso
    o = run(run_watch(scraper, store, store.get_watch(w.id), s))
    assert any("Ya puedo revisar" in m for m in o.messages)
    assert store.get_watch(w.id).health_alerted is False


def test_html_escaping_and_chunking(tmp_path):
    store = Store(":memory:")
    w = store.add_watch("1", "https://swappa.com/listings/x?a=1&b=2", "Tom & <Jerry>", Filters(), 600)
    many = [mk(f"LAAA{i:05d}", 100 + i, seller="<b>evil</b>") for i in range(60)]
    msgs = format_alert(w, many, [], max_items=60)
    assert all(len(m) <= 4096 for m in msgs) and len(msgs) > 1
    joined = "".join(msgs)
    assert "&lt;b&gt;evil" in joined and "Tom &amp; &lt;Jerry&gt;" in joined
    few = format_alert(w, many, [], max_items=10)
    assert len(few) == 1 and "…y 50 más" in few[0] and "a=1&amp;b=2" in few[0]


def test_due_watches_and_pause(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    w = store.add_watch("1", "u", "n", Filters(), 600)
    assert store.due_watches() == []                    # recién creada: no se duplica la búsqueda inicial
    store.update_status(w.id, last_checked=0)
    assert [x.id for x in store.due_watches()] == [w.id]
    store.set_paused(w.id, "1", True)
    assert store.due_watches() == []
    assert not store.delete_watch(w.id, "otro-chat") and store.delete_watch(w.id, "1")
