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
LIST_BUTTONS = ["🔍 Revisar", "🗑️ Eliminar", "⏯️ Pausar o Reanudar"]


# ------------------------------------------------------------------ Telegram simulado
_ids = iter(range(1000, 10**6))


class FakeMessage:
    def __init__(self, text=""):
        self.text, self.sent, self.message_id = text, [], next(_ids)

    async def reply_html(self, text, **kw):
        self.sent.append((text, kw.get("reply_markup")))
        return SimpleNamespace(message_id=next(_ids))


class FakeQuery:
    def __init__(self, data, message_id=500):
        self.data, self.answers, self.edits = data, [], []
        self.message = SimpleNamespace(message_id=message_id)

    async def answer(self, text=None, show_alert=False):
        self.answers.append(text)

    async def edit_message_text(self, text, **kw):
        self.edits.append((text, kw.get("reply_markup")))


class FakeBot:
    def __init__(self):
        self.sent, self.edited, self.markup_removed = [], [], []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw.get("reply_markup")))
        return SimpleNamespace(message_id=next(_ids))

    async def edit_message_text(self, text, chat_id, message_id, **kw):
        self.edited.append((message_id, text, kw.get("reply_markup")))

    async def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None):
        self.markup_removed.append(message_id)


def update(chat=1, text="", data=None):
    msg = FakeMessage(text)
    q = FakeQuery(data) if data is not None else None
    return SimpleNamespace(effective_chat=SimpleNamespace(id=chat), effective_message=msg, callback_query=q), msg, q


def ctx(*args, chat_data=None):
    return SimpleNamespace(args=list(args), bot=FakeBot(), chat_data={} if chat_data is None else chat_data)


def buttons(markup):
    return [b.text for row in markup.inline_keyboard for b in row] if markup else []


def callbacks(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def run(c):
    return asyncio.run(c)


@pytest.fixture
def bot(tmp_path):
    b = MonitorBot(Settings(data_dir=tmp_path, database_url="", allowed_chat_ids={"1"}))
    yield b
    b.store.close()


def press(bot, data, chat_data, chat=1):
    u, msg, q = update(chat=chat, data=data)
    c = ctx(chat_data=chat_data)
    run(bot.on_button(u, c))
    return msg, q, c


def type_(bot, text, chat_data, chat=1):
    u, msg, _ = update(chat=chat, text=text)
    c = ctx(chat_data=chat_data)
    run(bot.on_text(u, c))
    return msg, c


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


# ------------------------------------------------------------------ /help
def test_help_navigation(bot):
    u, msg, _ = update()
    run(bot.cmd_start(u, ctx()))
    text, kb = msg.sent[0]
    assert "Swappa Monitor" in text and "🆕 Crear alerta" in buttons(kb) and "🏠 Inicio" not in buttons(kb)
    for key in ("create", "filters", "manage", "how"):
        _, q, _ = press(bot, f"help:{key}", {})
        text, kb = q.edits[0]
        assert "🏠 Inicio" in buttons(kb) and any(b.startswith("· ") for b in buttons(kb))  # sección actual marcada
    assert help_keyboard("home", bot.help).inline_keyboard


# ------------------------------------------------------------------ /list y acciones
def test_list_has_three_actions(bot):
    bot.store.add_watch("1", URL, "iPhone 15", Filters(max_price=420, conditions=["mint", "good"]), 900)
    bot.store.add_watch("1", URL + "-pro", "iPhone 15 Pro", Filters(), 3600)
    bot.store.add_watch("2", URL, "Ajena", Filters(), 900)          # de otro chat: no debe aparecer
    u, _, _ = update()
    c = ctx()
    run(bot.cmd_list(u, c))
    _, text, kb = c.bot.sent[0]
    assert "📋 <b>Tus alertas</b> · 2 alertas" in text and "Ajena" not in text
    assert "▶️ Activa · ⏰ Cada 15 min" in text and "💰 Hasta $420 · ✨ Mint o Good" in text
    assert buttons(kb) == LIST_BUTTONS and c.chat_data["list_msg"]


def test_pause_resume_flow(bot):
    a = bot.store.add_watch("1", URL, "iPhone 15", Filters(), 900)
    cd = {}
    msg, _, _ = press(bot, "act:tog", cd)                          # pregunta el número
    assert msg.sent[0][0].startswith("⏯️ <b>Pausar o Reanudar</b>") and buttons(msg.sent[0][1]) == ["↩️ Cancelar"]
    assert cd["list_msg"] == 500 and cd["pending"]["action"] == "tog"

    msg, _ = type_(bot, "abc", cd)                                 # no es un número: lo vuelve a pedir
    assert msg.sent[0][0].startswith("🔢 Escribe solo el número") and "pending" in cd
    msg, _ = type_(bot, "99", cd)                                  # no existe
    assert "No tienes ninguna alerta con el número #99" in msg.sent[0][0] and "pending" in cd

    msg, c = type_(bot, f"#{a.id}", cd)                            # activa -> la pausa
    assert msg.sent[0][0].startswith("⏸️ Pausé <b>iPhone 15</b>") and bot.store.get_watch(a.id).paused
    assert "pending" not in cd and "⏸️ Pausada" in c.bot.edited[0][1]   # el /list de arriba se actualiza
    assert c.bot.markup_removed                                    # la pregunta pierde su botón Cancelar

    press(bot, "act:tog", cd)
    msg, _ = type_(bot, str(a.id), cd)                             # pausada -> pregunta si reanudar
    assert "está pausada" in msg.sent[0][0] and callbacks(msg.sent[0][1]) == [f"res:yes:{a.id}", "no"]
    _, q, _ = press(bot, f"res:yes:{a.id}", cd)
    assert not bot.store.get_watch(a.id).paused and q.edits[0][0].startswith("▶️ Reanudé")


def test_delete_flow_and_cancel(bot):
    a = bot.store.add_watch("1", URL, "iPhone 15", Filters(), 900)
    other = bot.store.add_watch("2", URL, "Ajena", Filters(), 900)
    cd = {}
    msg, _, _ = press(bot, "act:del", cd)
    assert msg.sent[0][0].startswith("🗑️ <b>Eliminar una alerta</b>")
    msg, _ = type_(bot, str(other.id), cd)                         # alerta de otro chat: como si no existiera
    assert "No tienes ninguna alerta" in msg.sent[0][0]
    msg, _ = type_(bot, str(a.id), cd)                             # pide confirmación
    assert "¿Eliminar <b>iPhone 15</b>" in msg.sent[0][0] and bot.store.get_watch(a.id) is not None
    _, q, _ = press(bot, "no", cd)
    assert "no cambié nada" in q.edits[0][0] and bot.store.get_watch(a.id) is not None
    _, q, _ = press(bot, f"rm:yes:{a.id}", cd)
    assert bot.store.get_watch(a.id) is None and q.edits[0][0].startswith("🗑️ Eliminé")
    assert bot.store.get_watch(other.id) is not None

    cd2 = {}
    press(bot, "act:chk", cd2)
    _, q, _ = press(bot, "cancel", cd2)
    assert "pending" not in cd2 and "cancelada" in q.edits[0][0]
    msg, _ = type_(bot, "5", cd2)                                  # sin acción pendiente: ayuda
    assert msg.sent[0][0].startswith("🤔 No entendí")


def test_commands_texts(bot):
    w = bot.store.add_watch("1", URL, "iPhone 15", Filters(), 900)
    u, msg, _ = update()
    run(bot.cmd_pause(u, ctx(str(w.id))))
    assert msg.sent[-1][0].startswith("⏸️ Pausé <b>iPhone 15</b> · #")
    run(bot.cmd_pause(u, ctx(str(w.id))))
    assert "ya estaba pausada" in msg.sent[-1][0]
    run(bot.cmd_resume(u, ctx(f"#{w.id}")))
    assert msg.sent[-1][0].startswith("▶️ Reanudé")
    run(bot.cmd_resume(u, ctx(f"#{w.id}")))
    assert "ya está activa" in msg.sent[-1][0]
    c = ctx("reminder_123_456")                                    # ID antiguo: pide el número nuevo
    run(bot.cmd_delete(u, c))
    assert "Los IDs del bot antiguo" in msg.sent[-1][0] and c.chat_data["pending"]["action"] == "del"
    run(bot.cmd_check(u, ctx()))                                   # sin número: mismo flujo que el botón
    assert msg.sent[-1][0].startswith("🔍 <b>Revisar una alerta</b>")
    run(bot.cmd_check(u, ctx("999")))
    assert msg.sent[-1][0].startswith("❌ No tienes ninguna alerta con el número #999.")
    u2, msg2, _ = update(text="/watch https://example.com/x max=1")
    run(bot.cmd_watch(u2, ctx()))
    assert msg2.sent[0][0].startswith("❌ <b>No pude crear la alerta</b>")
    u3, msg3, _ = update(text="/watch")
    run(bot.cmd_watch(u3, ctx()))
    assert "🎛️ Ver filtros" in buttons(msg3.sent[0][1])


def test_old_list_buttons_still_work(bot):
    a = bot.store.add_watch("1", URL, "iPhone 15", Filters(), 900)
    _, _, c = press(bot, f"pau:{a.id}", {})                        # botón de un /list anterior
    assert bot.store.get_watch(a.id).paused
    assert buttons(c.bot.edited[-1][2]) == LIST_BUTTONS            # y ese /list pasa al formato nuevo


def test_unauthorized_chat(bot):
    u, msg, _ = update(chat=999)
    run(bot.cmd_list(u, ctx()))
    assert msg.sent[0][0].startswith("⛔ <b>Este bot es privado.</b>")
    _, q, _ = press(bot, "act:del", {}, chat=999)
    assert q.answers == ["⛔ Este bot es privado."]


def test_pasted_swappa_url_gets_a_hint(bot):
    msg, _ = type_(bot, "https://swappa.com/listings/apple-iphone-15?carrier=unlocked", {})
    assert msg.sent[0][0].startswith("💡 Para vigilar esa búsqueda") and "/watch https://swappa.com" in msg.sent[0][0]
