"""Textos y botones del bot, con un Telegram simulado (sin red)."""
import asyncio
import re
from types import SimpleNamespace

import pytest

from swappa_monitor.bot import MonitorBot, help_keyboard
from swappa_monitor.config import Settings
from swappa_monitor.models import Filters, Listing
from swappa_monitor.notifier import filter_lines, format_listing, human_ago, human_interval
from swappa_monitor.scraper import AUTO_MAX_PAGES, fetch_plan

URL = "https://swappa.com/listings/apple-iphone-15"


# ------------------------------------------------------------------ Telegram simulado
class FakeMessage:
    def __init__(self, text=""):
        self.text, self.sent = text, []

    async def reply_html(self, text, **kw):
        self.sent.append((text, kw.get("reply_markup")))


class FakeQuery:
    def __init__(self, data):
        self.data, self.answers, self.edits = data, [], []

    async def answer(self, text=None, show_alert=False):
        self.answers.append(text)

    async def edit_message_text(self, text, **kw):
        self.edits.append((text, kw.get("reply_markup")))


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw.get("reply_markup")))


def update(chat=1, text="", data=None):
    msg = FakeMessage(text)
    q = FakeQuery(data) if data is not None else None
    return SimpleNamespace(effective_chat=SimpleNamespace(id=chat), effective_message=msg, callback_query=q), msg, q


def ctx(*args):
    return SimpleNamespace(args=list(args), bot=FakeBot())


def buttons(markup):
    return [b.text for row in markup.inline_keyboard for b in row] if markup else []


def callbacks(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


@pytest.fixture
def bot(tmp_path):
    b = MonitorBot(Settings(data_dir=tmp_path, database_url="", allowed_chat_ids={"1"}))
    yield b
    b.store.close()


def run(c):
    return asyncio.run(c)


# ------------------------------------------------------------------ formatos
def test_intervals_and_ago():
    assert human_interval(900) == "15 min"
    assert human_interval(5400) == "1 h 30 min"
    assert human_interval(86400) == "1 día" and human_interval(3 * 86400) == "3 días"
    assert human_ago(None) == "Aún no" and human_ago(30) == "Hace un momento" and human_ago(7200) == "Hace 2 h"


def test_filter_lines_start_with_capital():
    f = Filters(max_price=550, min_price=300, conditions=["mint", "good"], min_battery=90, storage=["256"],
                carriers=["att"], colors=["black"], exclude=["cracked", "for parts"], price_drops=False)
    lines = filter_lines(f)
    assert "💰 Precio: entre $300 y $550" in lines
    assert "✨ Condición: Mint o Good" in lines
    assert "💾 Almacenamiento: 256 GB" in lines and "📶 Operador: AT&amp;T" in lines
    assert "🎨 Color: Black" in lines and "➖ Excluye: «cracked» o «for parts»" in lines
    for line in lines:  # después del emoji, la primera letra va en mayúscula
        first = re.search(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]", line).group(0)
        assert first.isupper(), line


def test_listing_card():
    l = Listing(code="LAAA00001", url="https://swappa.com/listing/view/LAAA00001", price=455.0, condition="good",
                battery=97, storage="128GB", carrier="verizon", color="blue", model="A2848", seller="Sellworld",
                location="Englishtown, NJ")
    card = format_listing(l, old_price=485.0)
    assert card.splitlines()[0] == "📉 <b>$455</b> <s>$485</s> (−$30) · Good · 🔋 97%"
    assert card.splitlines()[1] == "128 GB · Verizon · Blue · A2848"
    assert "👤 Sellworld · 📍 Englishtown, NJ" in card and "🔗 <a href=" in card


# ------------------------------------------------------------------ páginas
def test_fetch_plan_auto_and_fixed():
    url, pages, stop = fetch_plan(URL, 0, 500)            # automático con precio: ordena y pagina hasta el máximo
    assert url.endswith("sort=price_low") and pages == AUTO_MAX_PAGES and stop == 500
    assert fetch_plan(URL + "?sort=price_low", 0, 500) == (URL + "?sort=price_low", AUTO_MAX_PAGES, 500)
    assert fetch_plan(URL, 0, None) == (URL, 3, None)      # sin precio máximo: 3 páginas
    assert fetch_plan(URL + "?sort=newest", 0, 500) == (URL + "?sort=newest", 3, None)  # respeta otro orden
    assert fetch_plan(URL, 5, 500)[1:] == (5, 500)         # pages= fijo


def test_old_max_pages_becomes_auto():
    f = Filters.from_dict({"max_price": 400, "max_pages": 3})
    assert f.pages == 0 and f.max_price == 400


# ------------------------------------------------------------------ comandos y botones
def test_help_navigation(bot):
    u, msg, _ = update()
    run(bot.cmd_start(u, ctx()))
    text, kb = msg.sent[0]
    assert "Swappa Monitor" in text and "🆕 Crear alerta" in buttons(kb) and "🏠 Inicio" not in buttons(kb)
    for key in ("create", "filters", "manage", "how"):
        u, _, q = update(data=f"help:{key}")
        run(bot.on_button(u, ctx()))
        text, kb = q.edits[0]
        assert "🏠 Inicio" in buttons(kb) and any(b.startswith("· ") for b in buttons(kb))  # sección actual marcada
    assert help_keyboard("home", bot.help).inline_keyboard


def test_list_buttons_pause_delete(bot):
    a = bot.store.add_watch("1", URL, "iPhone 15", Filters(max_price=420, conditions=["mint", "good"]), 900)
    b = bot.store.add_watch("1", URL + "-pro", "iPhone 15 Pro", Filters(), 3600)
    bot.store.add_watch("2", URL, "Ajena", Filters(), 900)        # de otro chat: no debe aparecer

    u, _, _ = update()
    c = ctx()
    run(bot.cmd_list(u, c))
    _, text, kb = c.bot.sent[0]
    assert "📋 <b>Tus alertas</b> · 2 alertas" in text and "Ajena" not in text
    assert "▶️ Activa · ⏰ Cada 15 min" in text and "💰 Hasta $420 · ✨ Mint o Good" in text
    assert callbacks(kb) == [f"chk:{a.id}", f"pau:{a.id}", f"del:{a.id}", f"chk:{b.id}", f"pau:{b.id}", f"del:{b.id}"]

    u, _, q = update(data=f"pau:{a.id}")
    run(bot.on_button(u, ctx()))
    assert bot.store.get_watch(a.id).paused and "⏸️ Pausada" in q.edits[0][0]
    assert f"res:{a.id}" in callbacks(q.edits[0][1])

    u, _, q = update(data=f"del:{b.id}")                          # pide confirmación
    run(bot.on_button(u, ctx()))
    assert bot.store.get_watch(b.id) is not None and f"delok:{b.id}" in callbacks(q.edits[0][1])
    u, _, q = update(data=f"delok:{b.id}")
    run(bot.on_button(u, ctx()))
    assert bot.store.get_watch(b.id) is None and "iPhone 15 Pro" not in q.edits[0][0]

    u, _, q = update(chat=1, data=f"del:{3}")                     # alerta de otro chat
    run(bot.on_button(u, ctx()))
    assert "ya no existe" in q.answers[0] and bot.store.get_watch(3) is not None


def test_commands_texts(bot):
    w = bot.store.add_watch("1", URL, "iPhone 15", Filters(), 900)
    u, msg, _ = update()
    run(bot.cmd_pause(u, ctx(str(w.id))))
    assert msg.sent[-1][0].startswith("⏸️ Pausé <b>iPhone 15</b> · #")
    run(bot.cmd_resume(u, ctx(f"#{w.id}")))
    assert msg.sent[-1][0].startswith("▶️ Reanudé") and "Cada 15 min" not in msg.sent[-1][0]
    run(bot.cmd_delete(u, ctx("reminder_123_456")))
    assert "Los IDs del bot antiguo" in msg.sent[-1][0]
    run(bot.cmd_check(u, ctx("999")))
    assert msg.sent[-1][0].startswith("❌ No encontré la alerta #999.")
    u2, msg2, _ = update(text="/watch https://example.com/x max=1")
    run(bot.cmd_watch(u2, ctx()))
    assert msg2.sent[0][0].startswith("❌ <b>No pude crear la alerta</b>")
    u3, msg3, _ = update(text="/watch")
    run(bot.cmd_watch(u3, ctx()))
    assert "🎛️ Ver filtros" in buttons(msg3.sent[0][1])


def test_unauthorized_chat(bot):
    u, msg, _ = update(chat=999)
    run(bot.cmd_list(u, ctx()))
    assert msg.sent[0][0].startswith("⛔ <b>Este bot es privado.</b>")
