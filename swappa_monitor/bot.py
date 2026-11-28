"""Bot de Telegram + scheduler interno (sin Heroku Scheduler ni cron externo)."""
from __future__ import annotations

import asyncio
import functools
import logging
import random
import re
import time
from html import escape

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from .commands import CommandError, parse_watch_args
from .config import Settings
from .models import Watch
from .monitor import run_watch
from .notifier import alert_title, filter_lines, filter_summary, human_ago, human_interval, plural
from .scraper import SwappaScraper
from .storage import open_store

log = logging.getLogger(__name__)
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
EXAMPLE = "https://swappa.com/listings/apple-iphone-15-pro"
PENDING_TTL_S = 300   # tiempo para escribir el número tras tocar un botón de /list


def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


# ====================================================================================== ayuda
def help_pages(min_interval_s: int) -> dict[str, tuple[str, str]]:
    """Secciones de /help: clave -> (texto del botón, contenido HTML)."""
    min_iv = human_interval(min_interval_s)
    return {
        "home": ("🏠 Inicio", """💚 <b>Swappa Monitor</b>

Vigilo Swappa por ti y te aviso cuando aparece un anuncio que cumple tus filtros o cuando uno baja de precio.

<b>Empieza en 3 pasos</b>
1️⃣ Busca el equipo en swappa.com
2️⃣ Copia la URL de la página de resultados
3️⃣ Envíame <code>/watch URL max=550 cond=mint,good</code>

Elige una sección para saber más 👇"""),
        "create": ("🆕 Crear alerta", f"""🆕 <b>Crear una alerta</b>

<b>Formato</b>
<code>/watch URL filtro=valor filtro=valor…</code>

<b>Ejemplos</b>
📱 iPhone 15 Pro hasta $550, Mint o Good, con batería del 90% o más:
<code>/watch {EXAMPLE} max=550 cond=mint,good bat=90</code>

📱 Pixel 8 de 256 GB, Unlocked, sin pantallas rotas, revisado cada hora:
<code>/watch https://swappa.com/listings/google-pixel-8 max=350 storage=256 carrier=unlocked exclude=cracked every=1h</code>

<b>Formato antiguo</b> (sigue funcionando)
<code>/remind URL precio condición batería frecuencia</code>
<code>/remind https://swappa.com/listings/apple-iphone-15 700 Good 90 2h</code>

💡 <b>Consejo:</b> aplica primero en swappa.com los filtros de la web (operador, almacenamiento…) y copia esa URL. Así reviso menos páginas y te aviso antes."""),
        "filters": ("🎛️ Filtros", """🎛️ <b>Filtros</b>
Todos son opcionales y se pueden combinar.

💰 <b>Precio</b> <i>(USD)</i>
<code>max=550</code> · Precio máximo
<code>min=300</code> · Precio mínimo

✨ <b>Estado</b>
<code>cond=mint,good</code> · Condición: new, mint, good o fair
<code>bat=90</code> · Batería mínima (%)
<code>bat_unknown=ok</code> · Acepta anuncios sin dato de batería

📱 <b>Características</b>
<code>storage=128,256</code> · Almacenamiento (GB)
<code>carrier=unlocked</code> · Operador
<code>color=black</code> · Color

🔤 <b>Palabras</b>
<code>include=box</code> · Debe aparecer en el anuncio
<code>exclude=cracked,"for parts"</code> · Descarta si aparece
<code>seller_exclude=nombre</code> · Ignora a un vendedor

⚙️ <b>Ajustes</b>
<code>every=30m</code> · Frecuencia: 15m, 2h, 1d, 1h30m…
<code>pages=5</code> · Páginas fijas (por defecto, automático)
<code>drops=off</code> · Sin avisos de bajadas de precio
<code>name="iPhone barato"</code> · Nombre de la alerta

✏️ Separa varios valores con comas, sin espacios. Si un valor lleva espacios, ponlo entre comillas."""),
        "manage": ("📋 Gestionar", """📋 <b>Gestionar tus alertas</b>

/list · Ver tus alertas, con botones para revisar, pausar, reanudar o eliminar

Si ya sabes el número de la alerta, también puedes escribirlo directamente:
/check 3 · Revisar ahora y mostrar todo lo que cumple
/pause 3 · Pausar
/resume 3 · Reanudar
/delete 3 · Eliminar
/debug 3 · Diagnóstico si dejan de llegar avisos

/id · Ver tu chat ID"""),
        "how": ("⚙️ Cómo funciona", f"""⚙️ <b>Cómo funciona</b>

🔔 <b>Solo lo nuevo</b>
Reviso cada alerta con su frecuencia y te aviso únicamente de anuncios que aún no habías recibido o que bajaron de precio. Nunca te repito los mismos.

⏰ <b>¿Qué frecuencia elegir?</b>
Cuanto más frecuente, antes te enteras. Las gangas se venden rápido: 15 a 30 min es lo ideal para cazar ofertas, y 6 a 12 h basta para seguir un modelo sin prisa. Mínimo: {min_iv}.

📄 <b>Páginas</b>
Si pones precio máximo, ordeno por precio y reviso páginas hasta pasar tu máximo (hasta 10, con 50 anuncios cada una). Sin precio máximo reviso 3. Con <code>pages=</code> eliges un número fijo.

🔍 <b>¿Quieres verlo todo?</b>
/check te muestra ahora mismo todos los anuncios que cumplen, aunque ya te los haya enviado."""),
    }


def help_keyboard(current: str, pages: dict[str, tuple[str, str]]) -> InlineKeyboardMarkup:
    def b(key: str) -> InlineKeyboardButton:
        label = pages[key][0]
        return btn(f"· {label} ·" if key == current else label, f"help:{key}")

    rows = [[b("create"), b("filters")], [b("manage"), b("how")]]
    if current != "home":
        rows.append([b("home")])
    return InlineKeyboardMarkup(rows)


# ====================================================================================== /list
def watch_card(w: Watch, now: int) -> str:
    if w.paused:
        status = "⏸️ Pausada"
    elif w.fail_count >= 3:
        status = "⚠️ Con problemas"
    else:
        status = "▶️ Activa"
    checked = human_ago(now - w.last_checked if w.last_checked else None)
    return (f"<b>#{w.id} · {escape(w.name)}</b>\n"
            f"{status} · ⏰ Cada {human_interval(w.interval_s)} · 🕐 {checked}\n"
            f"{filter_summary(w.filters)}\n"
            f'🔗 <a href="{escape(w.url, quote=True)}">Abrir búsqueda</a>')


def list_text(watches: list[Watch]) -> str:
    now = int(time.time())
    head = f"📋 <b>Tus alertas</b> · {plural(len(watches), 'alerta')}"
    foot = "<i>Elige una acción y luego escribe el número de la alerta.</i>"
    text = f"{head}\n\n" + "\n\n".join(watch_card(w, now) for w in watches) + f"\n\n{foot}"
    if len(text) <= 4000:
        return text
    # Muchas alertas: una línea por alerta para no pasar el límite de Telegram (4096 caracteres).
    lines = [f"{'⏸️' if w.paused else '▶️'} <b>#{w.id} · {escape(w.name)}</b> · Cada {human_interval(w.interval_s)}"
             for w in watches]
    return f"{head}\n\n" + "\n".join(lines) + f"\n\n{foot}"


def list_keyboard() -> InlineKeyboardMarkup:
    # Pausar/Reanudar va a lo ancho: el texto completo cabe y Eliminar no queda en el centro.
    return InlineKeyboardMarkup([
        [btn("🔍 Revisar", "act:chk"), btn("🗑️ Eliminar", "act:del")],
        [btn("⏯️ Pausar o Reanudar", "act:tog")],
    ])


ACTION_PROMPTS = {
    "chk": "🔍 <b>Revisar una alerta</b>\n✏️ Escribe el número de la alerta que quieres revisar ahora.",
    "tog": "⏯️ <b>Pausar o Reanudar</b>\n✏️ Escribe el número de la alerta que quieres pausar o reanudar.",
    "del": "🗑️ <b>Eliminar una alerta</b>\n✏️ Escribe el número de la alerta que quieres eliminar.",
}
CANCEL_KB = InlineKeyboardMarkup([[btn("↩️ Cancelar", "cancel")]])


def _id_arg(context: ContextTypes.DEFAULT_TYPE) -> int | None:
    if not context.args:
        return None
    # Solo "3" o "#3". Un ID del bot antiguo (reminder_<chat>_<timestamp>) NO es un número de alerta:
    # antes se tomaba el chat id como número y podía apuntar a otra alerta.
    m = re.fullmatch(r"#?(\d+)", context.args[0].strip())
    return int(m.group(1)) if m else None


def _not_found(wid: int) -> str:
    return f"❌ No tienes ninguna alerta con el número #{wid}.\nRevisa tus alertas con /list."


# ====================================================================================== bot
class MonitorBot:
    def __init__(self, settings: Settings):
        self.s = settings
        self.store = open_store(settings)
        self.scraper = SwappaScraper(settings)
        self._last_prune = 0.0
        self.help = help_pages(settings.min_interval_s)

    # ------------------------------------------------------------------ util
    async def send(self, app_or_bot, chat_id: str | int, text: str, reply_markup=None):
        # Application -> .bot. Ojo: telegram.Bot también tiene .bot, pero es el User del propio bot.
        bot = app_or_bot.bot if isinstance(app_or_bot, Application) else app_or_bot
        try:
            return await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML,
                                          link_preview_options=NO_PREVIEW, reply_markup=reply_markup)
        except BadRequest as e:  # HTML inválido: se manda como texto plano
            log.warning("Fallo de formato HTML (%s); envío texto plano", e)
            return await bot.send_message(chat_id=chat_id, text=re.sub(r"<[^>]+>", "", text),
                                          link_preview_options=NO_PREVIEW, reply_markup=reply_markup)

    async def reply(self, update: Update, text: str, reply_markup=None):
        return await update.effective_message.reply_html(text, link_preview_options=NO_PREVIEW,
                                                         reply_markup=reply_markup)

    def guard(handler):  # noqa: N805 - decorador interno
        @functools.wraps(handler)
        async def wrapper(self: "MonitorBot", update: Update, context: ContextTypes.DEFAULT_TYPE):
            chat = update.effective_chat
            if chat is None or update.effective_message is None:
                return
            if not self.s.is_allowed(chat.id):
                if update.callback_query:
                    await update.callback_query.answer("⛔ Este bot es privado.", show_alert=True)
                    return
                await update.effective_message.reply_html(
                    f"⛔ <b>Este bot es privado.</b>\nTu chat ID es <code>{chat.id}</code>. "
                    f"Si eres el dueño, añádelo a <code>ALLOWED_CHAT_IDS</code>.")
                return
            return await handler(self, update, context)
        return wrapper

    async def _run_and_send(self, bot, w: Watch) -> None:
        outcome = await run_watch(self.scraper, self.store, w, self.s, full=True)
        for text in outcome.messages:
            await self.send(bot, w.chat_id, text)

    @staticmethod
    async def _edit(q, text: str, markup) -> None:
        try:
            await q.edit_message_text(text, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW,
                                      reply_markup=markup)
        except BadRequest as e:
            if "not modified" not in str(e).lower():  # tocar la sección que ya está abierta
                raise

    async def _refresh_list(self, context, chat_id: str) -> None:
        """Actualiza el último /list del chat tras pausar, reanudar o eliminar (si sigue existiendo)."""
        mid = context.chat_data.get("list_msg")
        if not mid:
            return
        watches = self.store.list_watches(chat_id)
        text = list_text(watches) if watches else "📭 <b>Ya no tienes alertas.</b>\nCrea una nueva con /watch."
        try:
            await context.bot.edit_message_text(text, chat_id=chat_id, message_id=mid, parse_mode=ParseMode.HTML,
                                                link_preview_options=NO_PREVIEW,
                                                reply_markup=list_keyboard() if watches else None)
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                log.info("No pude actualizar /list (%s)", e)
                context.chat_data.pop("list_msg", None)

    # ------------------------------------------------------------------ ayuda
    @guard
    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self.reply(update, self.help["home"][1], help_keyboard("home", self.help))

    async def cmd_id(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self.reply(update, f"🆔 Tu chat ID es <code>{update.effective_chat.id}</code>")

    # ------------------------------------------------------------------ crear
    @guard
    async def cmd_watch(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        parts = (msg.text or "").split(maxsplit=1)
        if len(parts) < 2:
            await self.reply(
                update,
                "✍️ <b>Crea una alerta</b> enviándome la URL de Swappa y tus filtros:\n"
                f"<code>/watch {EXAMPLE} max=550 cond=mint,good</code>",
                InlineKeyboardMarkup([[btn("🆕 Ver ejemplos", "help:create"), btn("🎛️ Ver filtros", "help:filters")]]))
            return
        try:
            spec = parse_watch_args(parts[1], self.s.default_interval_s, self.s.min_interval_s)
        except CommandError as e:
            await self.reply(update, f"❌ <b>No pude crear la alerta</b>\n{escape(str(e))}",
                             InlineKeyboardMarkup([[btn("🎛️ Ver filtros", "help:filters")]]))
            return
        w = self.store.add_watch(str(update.effective_chat.id), spec.url, spec.name, spec.filters, spec.interval_s)
        lines = [f"✅ <b>Alerta creada</b> · #{w.id}", f"📱 <b>{escape(w.name)}</b>", *filter_lines(w.filters),
                 f"⏰ Frecuencia: cada {human_interval(w.interval_s)}", "", "🔍 <i>Buscando anuncios…</i>"]
        await self.reply(update, "\n".join(lines))
        await self._run_and_send(context.bot, w)

    # ------------------------------------------------------------------ listar
    @guard
    async def cmd_list(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        watches = self.store.list_watches(str(update.effective_chat.id))
        if not watches:
            await self.reply(update, "📭 <b>Aún no tienes alertas.</b>\nCrea la primera con /watch.",
                             InlineKeyboardMarkup([[btn("🆕 ¿Cómo crear una?", "help:create")]]))
            return
        sent = await self.send(context.bot, update.effective_chat.id, list_text(watches), list_keyboard())
        if sent is not None:
            context.chat_data["list_msg"] = sent.message_id

    # ------------------------------------------------------------------ acciones: pedir número
    async def _ask_number(self, update: Update, context, action: str, note: str = "") -> None:
        msg = await self.reply(update, ACTION_PROMPTS[action] + (f"\n\n{note}" if note else ""), CANCEL_KB)
        context.chat_data["pending"] = {"action": action, "until": time.time() + PENDING_TTL_S,
                                        "prompt": getattr(msg, "message_id", None)}

    async def _do_action(self, update: Update, context, action: str, w: Watch) -> None:
        """Ejecuta la acción elegida sobre la alerta `w` (ya validada para este chat)."""
        chat_id = str(update.effective_chat.id)
        if action == "chk":
            await self.reply(update, f"🔍 Revisando {alert_title(w)}…")
            await self._run_and_send(context.bot, w)
        elif action == "pause" and w.paused:
            await self.reply(update, f"⏸️ {alert_title(w)} ya estaba pausada.\nReanúdala con /resume {w.id}.")
        elif action == "resume" and not w.paused:
            await self.reply(update, f"▶️ {alert_title(w)} ya está activa.\n"
                                     f"La reviso cada {human_interval(w.interval_s)}.")
        elif action in ("tog", "pause"):
            if w.paused and action == "tog":
                await self.reply(update, f"⏸️ {alert_title(w)} está pausada.\n¿Quieres reanudarla?",
                                 InlineKeyboardMarkup([[btn("✅ Sí, reanudar", f"res:yes:{w.id}"),
                                                        btn("❌ No", "no")]]))
                return
            self.store.set_paused(w.id, chat_id, True)
            await self.reply(update, f"⏸️ Pausé {alert_title(w)}.\nNo la revisaré hasta que la reanudes.")
            await self._refresh_list(context, chat_id)
        elif action == "resume":
            self.store.set_paused(w.id, chat_id, False)
            await self.reply(update, f"▶️ Reanudé {alert_title(w)}.\nLa revisaré cada {human_interval(w.interval_s)}.")
            await self._refresh_list(context, chat_id)
        elif action == "del":
            await self.reply(update, f"🗑️ ¿Eliminar {alert_title(w)}?\n<i>Esta acción no se puede deshacer.</i>",
                             InlineKeyboardMarkup([[btn("🗑️ Sí, eliminar", f"rm:yes:{w.id}"), btn("❌ No", "no")]]))

    @guard
    async def on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Respuesta a «Escribe el número de la alerta…»."""
        pending = context.chat_data.get("pending")
        text = (update.effective_message.text or "").strip()
        if not pending or pending["until"] < time.time():
            context.chat_data.pop("pending", None)
            url = re.search(r"https?://(?:www\.)?swappa\.com/\S+", text)
            if url:  # pegó una URL de Swappa sin /watch
                await self.reply(update, "💡 Para vigilar esa búsqueda, envíame:\n"
                                         f"<code>/watch {escape(url.group(0))} max=500</code>\n"
                                         "Cambia el precio y añade los filtros que quieras.",
                                 InlineKeyboardMarkup([[btn("🎛️ Ver filtros", "help:filters")]]))
                return
            await self.reply(update, "🤔 No entendí ese mensaje.\nUsa /list para ver tus alertas o /help para "
                                     "ver todo lo que puedo hacer.")
            return
        m = re.fullmatch(r"#?\s*(\d+)", text)
        if not m:
            await self.reply(update, "🔢 Escribe solo el número de la alerta, por ejemplo: <b>15</b>", CANCEL_KB)
            return
        wid = int(m.group(1))
        w = self.store.get_watch(wid, str(update.effective_chat.id))
        if w is None:
            await self.reply(update, f"❌ No tienes ninguna alerta con el número #{wid}.\n"
                                     f"Escribe otro número o toca Cancelar.", CANCEL_KB)
            return
        context.chat_data.pop("pending", None)
        if pending.get("prompt"):  # la pregunta ya está respondida: quita su botón Cancelar
            try:
                await context.bot.edit_message_reply_markup(chat_id=update.effective_chat.id,
                                                            message_id=pending["prompt"], reply_markup=None)
            except BadRequest:
                pass
        await self._do_action(update, context, pending["action"], w)

    # ------------------------------------------------------------------ comandos con número
    async def _command(self, update: Update, context, action: str, prompt_action: str) -> None:
        wid = _id_arg(context)
        if wid is None:
            note = ("<i>Los IDs del bot antiguo (reminder_…) ya no sirven: usa los números de /list.</i>"
                    if context.args else "")
            await self._ask_number(update, context, prompt_action, note)
            return
        w = self.store.get_watch(wid, str(update.effective_chat.id))
        if w is None:
            await self.reply(update, _not_found(wid))
            return
        await self._do_action(update, context, action, w)

    @guard
    async def cmd_check(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._command(update, context, "chk", "chk")

    @guard
    async def cmd_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._command(update, context, "pause", "tog")

    @guard
    async def cmd_resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._command(update, context, "resume", "tog")

    @guard
    async def cmd_delete(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._command(update, context, "del", "del")

    @guard
    async def cmd_debug(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        wid = _id_arg(context)
        if wid is None:
            await self.reply(update, "🛠️ Indica el número de la alerta, por ejemplo: <code>/debug 3</code>\n"
                                     "Los números aparecen en /list.")
            return
        w = self.store.get_watch(wid, str(update.effective_chat.id))
        if w is None:
            await self.reply(update, _not_found(wid))
            return
        await self.reply(update, f"🛠️ Generando diagnóstico de {alert_title(w)}…")
        try:
            res = await self.scraper.debug_dump(w.url, self.s.debug_dir)
        except Exception as e:
            log.exception("Fallo en /debug")
            await self.reply(update, f"❌ <b>No pude generar el diagnóstico</b>\n<code>{escape(str(e)[:300])}</code>")
            return
        d = res["data"]
        await self.reply(
            update,
            f"🛠️ <b>Diagnóstico</b> · #{w.id}\n"
            f"📄 Página: {escape(d.get('title', '') or 'sin título')}\n"
            f"🧩 Tarjetas detectadas: <b>{len(d.get('cards', []))}</b>\n"
            f"📱 Anuncios leídos: <b>{len(res['listings'])}</b>\n"
            f"📦 Datos internos (JSON): <b>{len(d.get('json_bodies', []))}</b>\n\n"
            f"<i>Te envío la captura y los datos extraídos.</i>")
        files = res["files"]
        with open(files["png"], "rb") as fh:
            await update.effective_message.reply_document(fh, filename=files["png"].name)
        with open(files["extract"], "rb") as fh:
            await update.effective_message.reply_document(fh, filename=files["extract"].name)

    # ------------------------------------------------------------------ botones
    @guard
    async def on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        q = update.callback_query
        data = q.data or ""
        chat_id = str(update.effective_chat.id)

        if data.startswith("help:"):
            key = data.split(":", 1)[1]
            await q.answer()
            if key in self.help:
                await self._edit(q, self.help[key][1], help_keyboard(key, self.help))
            return

        if data.startswith("act:") and data[4:] in ACTION_PROMPTS:   # botones de /list
            await q.answer()
            if q.message is not None:
                context.chat_data["list_msg"] = q.message.message_id
            await self._ask_number(update, context, data[4:])
            return

        if data == "cancel":
            context.chat_data.pop("pending", None)
            await q.answer("Cancelado")
            await self._edit(q, "↩️ <i>Acción cancelada.</i>", None)
            return

        if data == "no":
            await q.answer()
            await self._edit(q, "👌 <i>Entendido, no cambié nada.</i>", None)
            return

        m = re.fullmatch(r"(res|rm):yes:(\d+)", data)
        if m:
            wid = int(m.group(2))
            w = self.store.get_watch(wid, chat_id)
            if w is None:
                await q.answer()
                await self._edit(q, f"❌ La alerta #{wid} ya no existe.", None)
                return
            if m.group(1) == "res":
                self.store.set_paused(wid, chat_id, False)
                await q.answer("▶️ Reanudada")
                await self._edit(q, f"▶️ Reanudé {alert_title(w)}.\nLa revisaré cada {human_interval(w.interval_s)}.",
                                 None)
            else:
                self.store.delete_watch(wid, chat_id)
                await q.answer("🗑️ Eliminada")
                await self._edit(q, f"🗑️ Eliminé {alert_title(w)}.", None)
            await self._refresh_list(context, chat_id)
            return

        # Botones de mensajes /list anteriores (una fila por alerta): siguen funcionando.
        m = re.fullmatch(r"(chk|pau|res|del|delok):(\d+)", data)
        if m:
            await q.answer()
            if q.message is not None:
                context.chat_data["list_msg"] = q.message.message_id
            w = self.store.get_watch(int(m.group(2)), chat_id)
            if w is None:
                await self.reply(update, _not_found(int(m.group(2))))
            else:
                action = {"chk": "chk", "pau": "pause", "res": "resume", "del": "del", "delok": "del"}[m.group(1)]
                await self._do_action(update, context, action, w)
            await self._refresh_list(context, chat_id)
            return
        await q.answer()

    # ------------------------------------------------------------------ errores
    async def on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        from telegram.error import NetworkError, TimedOut
        err = context.error
        if isinstance(err, (NetworkError, TimedOut)):  # cortes con los servidores de Telegram: PTB reintenta
            log.warning("Telegram: error de red transitorio (%s)", err)
            return
        log.error("Error no controlado", exc_info=err)

    # ------------------------------------------------------------------ scheduler
    async def scheduler_loop(self, app: Application) -> None:
        log.info("Scheduler iniciado (tick %ss)", self.s.tick_s)
        while True:
            try:
                for w in self.store.due_watches():
                    outcome = await run_watch(self.scraper, self.store, w, self.s)
                    for text in outcome.messages:
                        try:
                            await self.send(app, w.chat_id, text)
                        except Exception:
                            log.exception("No pude enviar el mensaje a %s", w.chat_id)
                    await asyncio.sleep(random.uniform(2, 6))
                if time.time() - self._last_prune > 86400:
                    self._last_prune = time.time()
                    self.store.prune_seen(60)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Error en el scheduler")
            await asyncio.sleep(self.s.tick_s)

    async def _post_init(self, app: Application) -> None:
        if self.s.import_legacy:
            from .legacy import import_from_same_db
            try:
                import_from_same_db(self.store, self.s.min_interval_s)
            except Exception:
                log.exception("No pude importar las alertas del bot anterior (sigo sin ellas)")
        await self.scraper.start()
        # post_init corre antes de que la app esté "running": la tarea se guarda y se cancela al apagar.
        self._scheduler_task = asyncio.get_running_loop().create_task(self.scheduler_loop(app))
        await app.bot.set_my_commands([
            ("watch", "Crear una alerta"), ("list", "Ver y gestionar tus alertas"),
            ("check", "Revisar una alerta ahora"), ("pause", "Pausar una alerta"),
            ("resume", "Reanudar una alerta"), ("delete", "Eliminar una alerta"),
            ("debug", "Diagnóstico de una alerta"), ("help", "Ayuda y ejemplos"),
        ])

    async def _post_shutdown(self, app: Application) -> None:
        task = getattr(self, "_scheduler_task", None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self.scraper.close()
        self.store.close()

    def build_app(self) -> Application:
        app = (Application.builder().token(self.s.telegram_token).concurrent_updates(True)
               .post_init(self._post_init).post_shutdown(self._post_shutdown).build())
        handlers = [
            (("start", "help"), self.cmd_start), (("id",), self.cmd_id),
            (("watch", "remind", "add"), self.cmd_watch),
            (("list", "myreminders", "alerts"), self.cmd_list),
            (("delete", "stopreminder", "del"), self.cmd_delete),
            (("pause",), self.cmd_pause), (("resume",), self.cmd_resume),
            (("check",), self.cmd_check), (("debug",), self.cmd_debug),
        ]
        for names, fn in handlers:
            app.add_handler(CommandHandler(list(names), fn))
        app.add_handler(CallbackQueryHandler(self.on_button))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, self.on_text))
        app.add_error_handler(self.on_error)
        return app

    def run(self) -> None:
        if not self.s.telegram_token:
            raise SystemExit("Falta TELEGRAM_TOKEN (ver .env.example)")
        if not self.s.allowed_chat_ids:
            log.warning("ALLOWED_CHAT_IDS vacío: cualquiera que encuentre el bot podrá usarlo.")
        self.build_app().run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
