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
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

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


# ====================================================================================== ayuda
def help_pages(min_interval_s: int) -> dict[str, tuple[str, str]]:
    """Secciones de /help: clave -> (texto del botón, contenido HTML)."""
    min_iv = human_interval(min_interval_s)
    return {
        "home": ("🏠 Inicio", f"""💚 <b>Swappa Monitor</b>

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

/list · Ver tus alertas, con botones para revisar, pausar o eliminar
/check 3 · Revisar ahora y mostrar todo lo que cumple
/pause 3 · Pausar una alerta
/resume 3 · Reanudarla
/delete 3 · Eliminarla
/debug 3 · Diagnóstico si dejan de llegar avisos
/id · Ver tu chat ID

🔢 El número es el de cada alerta en /list."""),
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


HELP_ORDER = ["create", "filters", "manage", "how"]


def help_keyboard(current: str, pages: dict[str, tuple[str, str]]) -> InlineKeyboardMarkup:
    def btn(key: str) -> InlineKeyboardButton:
        label = pages[key][0]
        return InlineKeyboardButton(f"· {label} ·" if key == current else label, callback_data=f"help:{key}")

    rows = [[btn("create"), btn("filters")], [btn("manage"), btn("how")]]
    if current != "home":
        rows.append([btn("home")])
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
    foot = "<i>Usa los botones para revisar, pausar o eliminar.</i>"
    text = f"{head}\n\n" + "\n\n".join(watch_card(w, now) for w in watches) + f"\n\n{foot}"
    if len(text) <= 4000:
        return text
    # Muchas alertas: una línea por alerta para no pasar el límite de Telegram (4096 caracteres).
    lines = [f"{'⏸️' if w.paused else '▶️'} <b>#{w.id} · {escape(w.name)}</b> · Cada {human_interval(w.interval_s)}"
             for w in watches]
    return f"{head}\n\n" + "\n".join(lines) + f"\n\n{foot}"


def list_keyboard(watches: list[Watch], confirm_delete: int | None = None) -> InlineKeyboardMarkup:
    rows = []
    for w in watches:
        if confirm_delete == w.id:
            rows.append([InlineKeyboardButton(f"✅ Sí, eliminar #{w.id}", callback_data=f"delok:{w.id}"),
                         InlineKeyboardButton("↩️ Cancelar", callback_data="list")])
            continue
        toggle = (InlineKeyboardButton("▶️ Reanudar", callback_data=f"res:{w.id}") if w.paused
                  else InlineKeyboardButton("⏸️ Pausar", callback_data=f"pau:{w.id}"))
        rows.append([InlineKeyboardButton(f"🔍 Revisar #{w.id}", callback_data=f"chk:{w.id}"), toggle,
                     InlineKeyboardButton("🗑️ Eliminar", callback_data=f"del:{w.id}")])
    return InlineKeyboardMarkup(rows)


def _id_arg(context: ContextTypes.DEFAULT_TYPE) -> int | None:
    if not context.args:
        return None
    # Solo "3" o "#3". Un ID del bot antiguo (reminder_<chat>_<timestamp>) NO es un número de alerta:
    # antes se tomaba el chat id como número y podía apuntar a otra alerta.
    m = re.fullmatch(r"#?(\d+)", context.args[0].strip())
    return int(m.group(1)) if m else None


def _need_number(example: str) -> str:
    return (f"🔢 Indica el número de la alerta, por ejemplo: <code>{example}</code>\n"
            f"Los números aparecen en /list.")


def _not_found(wid: int) -> str:
    return f"❌ No encontré la alerta #{wid}.\nRevisa tus alertas con /list."


# ====================================================================================== bot
class MonitorBot:
    def __init__(self, settings: Settings):
        self.s = settings
        self.store = open_store(settings)
        self.scraper = SwappaScraper(settings)
        self._last_prune = 0.0
        self.help = help_pages(settings.min_interval_s)

    # ------------------------------------------------------------------ util
    async def send(self, app_or_bot, chat_id: str | int, text: str, reply_markup=None) -> None:
        # Application -> .bot. Ojo: telegram.Bot también tiene .bot, pero es el User del propio bot.
        bot = app_or_bot.bot if isinstance(app_or_bot, Application) else app_or_bot
        try:
            await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML,
                                   link_preview_options=NO_PREVIEW, reply_markup=reply_markup)
        except BadRequest as e:  # HTML inválido: se manda como texto plano
            log.warning("Fallo de formato HTML (%s); envío texto plano", e)
            await bot.send_message(chat_id=chat_id, text=re.sub(r"<[^>]+>", "", text),
                                   link_preview_options=NO_PREVIEW, reply_markup=reply_markup)

    async def reply(self, update: Update, text: str, reply_markup=None) -> None:
        await update.effective_message.reply_html(text, link_preview_options=NO_PREVIEW, reply_markup=reply_markup)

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
                InlineKeyboardMarkup([[InlineKeyboardButton("🆕 Ver ejemplos", callback_data="help:create"),
                                       InlineKeyboardButton("🎛️ Ver filtros", callback_data="help:filters")]]))
            return
        try:
            spec = parse_watch_args(parts[1], self.s.default_interval_s, self.s.min_interval_s)
        except CommandError as e:
            await self.reply(
                update, f"❌ <b>No pude crear la alerta</b>\n{escape(str(e))}",
                InlineKeyboardMarkup([[InlineKeyboardButton("🎛️ Ver filtros", callback_data="help:filters")]]))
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
            await self.reply(
                update, "📭 <b>Aún no tienes alertas.</b>\nCrea la primera con /watch.",
                InlineKeyboardMarkup([[InlineKeyboardButton("🆕 ¿Cómo crear una?", callback_data="help:create")]]))
            return
        await self.send(context.bot, update.effective_chat.id, list_text(watches), list_keyboard(watches))

    # ------------------------------------------------------------------ gestionar
    @guard
    async def cmd_delete(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        wid = _id_arg(context)
        if wid is None:
            await self.reply(update, _need_number("/delete 3") +
                             "\n\n<i>Los IDs del bot antiguo (reminder_…) ya no sirven.</i>")
            return
        w = self.store.get_watch(wid, str(update.effective_chat.id))
        if w is None or not self.store.delete_watch(wid, str(update.effective_chat.id)):
            await self.reply(update, _not_found(wid))
            return
        await self.reply(update, f"🗑️ Eliminé la alerta {alert_title(w)}.")

    async def _set_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE, paused: bool):
        wid = _id_arg(context)
        if wid is None:
            await self.reply(update, _need_number("/pause 3" if paused else "/resume 3"))
            return
        w = self.store.get_watch(wid, str(update.effective_chat.id))
        if w is None:
            await self.reply(update, _not_found(wid))
            return
        self.store.set_paused(wid, str(update.effective_chat.id), paused)
        if paused:
            await self.reply(update, f"⏸️ Pausé {alert_title(w)}.\nReanúdala con /resume {wid}.")
        else:
            await self.reply(update, f"▶️ Reanudé {alert_title(w)}.\nLa revisaré cada {human_interval(w.interval_s)}.")

    @guard
    async def cmd_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._set_pause(update, context, True)

    @guard
    async def cmd_resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._set_pause(update, context, False)

    @guard
    async def cmd_check(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        wid = _id_arg(context)
        if wid is None:
            await self.reply(update, _need_number("/check 3"))
            return
        w = self.store.get_watch(wid, str(update.effective_chat.id))
        if w is None:
            await self.reply(update, _not_found(wid))
            return
        await self.reply(update, f"🔍 Revisando {alert_title(w)}…")
        await self._run_and_send(context.bot, w)

    @guard
    async def cmd_debug(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        wid = _id_arg(context)
        if wid is None:
            await self.reply(update, _need_number("/debug 3"))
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
            if key not in self.help:
                await q.answer()
                return
            await q.answer()
            await self._edit(q, self.help[key][1], help_keyboard(key, self.help))
            return

        if data == "list":
            await q.answer()
            await self._refresh_list(q, chat_id)
            return

        m = re.fullmatch(r"(chk|pau|res|del|delok):(\d+)", data)
        if not m:
            await q.answer()
            return
        action, wid = m.group(1), int(m.group(2))
        w = self.store.get_watch(wid, chat_id)
        if w is None:
            await q.answer(f"❌ La alerta #{wid} ya no existe.", show_alert=True)
            await self._refresh_list(q, chat_id)
            return

        if action == "chk":
            await q.answer(f"🔍 Revisando #{wid}…")
            await self._run_and_send(context.bot, w)
        elif action in ("pau", "res"):
            self.store.set_paused(wid, chat_id, action == "pau")
            await q.answer(f"⏸️ Alerta #{wid} pausada" if action == "pau" else f"▶️ Alerta #{wid} reanudada")
            await self._refresh_list(q, chat_id)
        elif action == "del":
            await q.answer(f"¿Eliminar la alerta #{wid}? Confírmalo abajo.")
            watches = self.store.list_watches(chat_id)
            await self._edit(q, list_text(watches), list_keyboard(watches, confirm_delete=wid))
        elif action == "delok":
            self.store.delete_watch(wid, chat_id)
            await q.answer(f"🗑️ Alerta #{wid} eliminada")
            await self._refresh_list(q, chat_id)

    async def _refresh_list(self, q, chat_id: str) -> None:
        watches = self.store.list_watches(chat_id)
        if not watches:
            await self._edit(q, "📭 <b>Ya no tienes alertas.</b>\nCrea una nueva con /watch.", None)
            return
        await self._edit(q, list_text(watches), list_keyboard(watches))

    @staticmethod
    async def _edit(q, text: str, markup) -> None:
        try:
            await q.edit_message_text(text, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW,
                                      reply_markup=markup)
        except BadRequest as e:
            if "not modified" not in str(e).lower():  # tocar la sección que ya está abierta
                raise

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
        app.add_error_handler(self.on_error)
        return app

    def run(self) -> None:
        if not self.s.telegram_token:
            raise SystemExit("Falta TELEGRAM_TOKEN (ver .env.example)")
        if not self.s.allowed_chat_ids:
            log.warning("ALLOWED_CHAT_IDS vacío: cualquiera que encuentre el bot podrá usarlo.")
        self.build_app().run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
