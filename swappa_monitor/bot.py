"""Bot de Telegram + scheduler interno (sin Heroku Scheduler ni cron externo)."""
from __future__ import annotations

import asyncio
import functools
import logging
import random
import re
import time
from html import escape

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import Application, CommandHandler, ContextTypes

from .commands import CommandError, parse_watch_args
from .config import Settings
from .monitor import run_watch
from .notifier import describe_filters, human_interval
from .scraper import SwappaScraper
from .storage import open_store

log = logging.getLogger(__name__)
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

HELP = """<b>Swappa Monitor</b> 💚

<b>Crear alerta</b>
<code>/watch URL max=550 cond=mint,good bat=90 every=30m</code>

Parámetros (todos opcionales):
• <code>max=</code> / <code>min=</code> precio en USD
• <code>cond=</code> new, mint, good, fair (varios con coma)
• <code>bat=</code> batería mínima %. Sin dato = descartado; <code>bat_unknown=ok</code> para aceptarlos
• <code>storage=</code> 128,256 · <code>carrier=</code> unlocked · <code>color=</code> black
• <code>include=</code> / <code>exclude=</code> palabras (p. ej. <code>exclude=cracked,"for parts"</code>)
• <code>seller_exclude=</code> vendedores a ignorar
• <code>every=</code> 15m, 2h, 1d · <code>pages=</code> 1-10 (50 anuncios c/u)
• <code>drops=off</code> para no avisar bajadas de precio · <code>name="Mi alerta"</code>

Tip: filtra primero en la web de Swappa (operador, almacenamiento, condición) y pega la URL con esos filtros.

También vale el formato antiguo:
<code>/remind URL 700 Good 90 2h</code>

<b>Gestionar</b>
/list — tus alertas
/check N — revisar ahora y mostrar todo lo que cumple
/pause N · /resume N · /delete N
/debug N — diagnóstico si dejan de llegar resultados
/id — tu chat id

Solo te aviso de anuncios <b>nuevos</b> o que <b>bajan de precio</b>."""


def _id_arg(context: ContextTypes.DEFAULT_TYPE) -> int | None:
    if not context.args:
        return None
    # Solo "3" o "#3". Un ID del bot antiguo (reminder_<chat>_<timestamp>) NO es un número de alerta:
    # antes se tomaba el chat id como número y podía apuntar a otra alerta.
    m = re.fullmatch(r"#?(\d+)", context.args[0].strip())
    return int(m.group(1)) if m else None


class MonitorBot:
    def __init__(self, settings: Settings):
        self.s = settings
        self.store = open_store(settings)
        self.scraper = SwappaScraper(settings)
        self._last_prune = 0.0

    # ------------------------------------------------------------------ util
    async def send(self, app_or_bot, chat_id: str | int, text: str) -> None:
        # Application -> .bot. Ojo: telegram.Bot también tiene .bot, pero es el User del propio bot.
        bot = app_or_bot.bot if isinstance(app_or_bot, Application) else app_or_bot
        try:
            await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML,
                                   link_preview_options=NO_PREVIEW)
        except BadRequest as e:  # HTML inválido: se manda como texto plano
            log.warning("Fallo de formato HTML (%s); envío texto plano", e)
            await bot.send_message(chat_id=chat_id, text=re.sub(r"<[^>]+>", "", text),
                                   link_preview_options=NO_PREVIEW)

    def guard(handler):  # noqa: N805 - decorador interno
        @functools.wraps(handler)
        async def wrapper(self: "MonitorBot", update: Update, context: ContextTypes.DEFAULT_TYPE):
            chat = update.effective_chat
            if chat is None or update.effective_message is None:
                return
            if not self.s.is_allowed(chat.id):
                await update.effective_message.reply_text(
                    f"⛔ Este bot es privado. Tu chat id es {chat.id}: agrégalo a ALLOWED_CHAT_IDS si eres el dueño.")
                return
            return await handler(self, update, context)
        return wrapper

    # ------------------------------------------------------------------ comandos
    @guard
    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.effective_message.reply_html(HELP, link_preview_options=NO_PREVIEW)

    async def cmd_id(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.effective_message.reply_html(f"Tu chat id: <code>{update.effective_chat.id}</code>")

    @guard
    async def cmd_watch(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        parts = (msg.text or "").split(maxsplit=1)
        if len(parts) < 2:
            await msg.reply_html("Uso: <code>/watch URL max=550 cond=mint bat=90 every=30m</code>\nMás en /help")
            return
        try:
            spec = parse_watch_args(parts[1], self.s.default_interval_s, self.s.min_interval_s)
        except CommandError as e:
            await msg.reply_html(f"❌ {escape(str(e))}\nRevisa /help")
            return
        w = self.store.add_watch(str(update.effective_chat.id), spec.url, spec.name, spec.filters, spec.interval_s)
        await msg.reply_html(
            f"✅ <b>Alerta #{w.id}: {escape(w.name)}</b>\n{describe_filters(w.filters)}\n"
            f"⏰ cada {human_interval(w.interval_s)}\n\n<i>Buscando ahora…</i> 🔍",
            link_preview_options=NO_PREVIEW,
        )
        outcome = await run_watch(self.scraper, self.store, w, self.s, full=True)
        for text in outcome.messages:
            await self.send(context.bot, w.chat_id, text)

    @guard
    async def cmd_list(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        watches = self.store.list_watches(str(update.effective_chat.id))
        if not watches:
            await update.effective_message.reply_text("No tienes alertas. Crea una con /watch")
            return
        lines = ["<b>📍 Tus alertas</b>"]
        now = int(time.time())
        for w in watches:
            ago = f"hace {max(0, now - w.last_checked) // 60} min" if w.last_checked else "aún no"
            status = "⏸️ pausada" if w.paused else ("⚠️ con errores" if w.fail_count else "▶️ activa")
            lines.append(
                f"\n<b>#{w.id} · {escape(w.name)}</b> — {status}\n{describe_filters(w.filters)}\n"
                f"⏰ cada {human_interval(w.interval_s)} · última revisión: {ago}\n"
                f'<a href="{escape(w.url, quote=True)}">URL</a>'
            )
        lines.append("\n/check N · /pause N · /resume N · /delete N")
        await self.send(context.bot, update.effective_chat.id, "\n".join(lines))

    @guard
    async def cmd_delete(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        wid = _id_arg(context)
        if wid is None:
            await update.effective_message.reply_text(
                "Indica el número de la alerta: /delete 3\n"
                "Los IDs del bot antiguo (reminder_…) ya no sirven: mira los números nuevos con /list")
            return
        ok = self.store.delete_watch(wid, str(update.effective_chat.id))
        await update.effective_message.reply_text(f"🗑️ Alerta #{wid} eliminada." if ok else "❌ No encontré esa alerta.")

    async def _set_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE, paused: bool):
        wid = _id_arg(context)
        if wid is None:
            await update.effective_message.reply_text("Indica el número de la alerta.")
            return
        ok = self.store.set_paused(wid, str(update.effective_chat.id), paused)
        verb = "pausada ⏸️" if paused else "reanudada ▶️"
        await update.effective_message.reply_text(f"Alerta #{wid} {verb}" if ok else "❌ No encontré esa alerta.")

    @guard
    async def cmd_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._set_pause(update, context, True)

    @guard
    async def cmd_resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._set_pause(update, context, False)

    @guard
    async def cmd_check(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        wid = _id_arg(context)
        w = self.store.get_watch(wid, str(update.effective_chat.id)) if wid is not None else None
        if w is None:
            await update.effective_message.reply_text("Indica una alerta válida: /check 3 (ver /list)")
            return
        await update.effective_message.reply_text(f"🔍 Revisando #{w.id}…")
        outcome = await run_watch(self.scraper, self.store, w, self.s, full=True)
        for text in outcome.messages:
            await self.send(context.bot, w.chat_id, text)

    @guard
    async def cmd_debug(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        wid = _id_arg(context)
        w = self.store.get_watch(wid, str(update.effective_chat.id)) if wid is not None else None
        if w is None:
            await update.effective_message.reply_text("Uso: /debug N")
            return
        await update.effective_message.reply_text("🛠️ Generando diagnóstico…")
        try:
            res = await self.scraper.debug_dump(w.url, self.s.debug_dir)
        except Exception as e:
            await update.effective_message.reply_text(f"Falló el diagnóstico: {e}")
            return
        files = res["files"]
        await update.effective_message.reply_html(
            f"Tarjetas detectadas: <b>{len(res['data'].get('cards', []))}</b> · "
            f"anuncios leídos: <b>{len(res['listings'])}</b> · JSON interceptados: "
            f"<b>{len(res['data'].get('json_bodies', []))}</b>\nTítulo: {escape(res['data'].get('title', ''))}")
        with open(files["png"], "rb") as fh:
            await update.effective_message.reply_document(fh, filename=files["png"].name)
        with open(files["extract"], "rb") as fh:
            await update.effective_message.reply_document(fh, filename=files["extract"].name)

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
            ("watch", "Crear alerta"), ("list", "Ver alertas"), ("check", "Revisar ahora"),
            ("pause", "Pausar"), ("resume", "Reanudar"), ("delete", "Eliminar"),
            ("debug", "Diagnóstico"), ("help", "Ayuda"),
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

    def run(self) -> None:
        if not self.s.telegram_token:
            raise SystemExit("Falta TELEGRAM_TOKEN (ver .env.example)")
        if not self.s.allowed_chat_ids:
            log.warning("ALLOWED_CHAT_IDS vacío: cualquiera que encuentre el bot podrá usarlo.")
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
        app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
