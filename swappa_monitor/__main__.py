"""CLI.

  python -m swappa_monitor bot                         # bot de Telegram + scheduler (modo normal)
  python -m swappa_monitor check                       # revisa una vez las alertas pendientes (para cron)
  python -m swappa_monitor scrape URL [--filters ...]  # muestra lo que se lee y qué pasa los filtros
  python -m swappa_monitor debug URL                   # guarda HTML, captura y extracción en data/debug
  python -m swappa_monitor migrate-legacy              # importa recordatorios del bot antiguo (Postgres)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys

from .config import Settings


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        level=logging.DEBUG if verbose else logging.INFO)
    for noisy in ("httpx", "httpcore", "telegram.ext.Updater"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


async def _check_once(settings: Settings) -> int:
    from telegram import Bot

    from .bot import MonitorBot
    from .monitor import run_watch

    mb = MonitorBot(settings)
    sent = 0
    async with Bot(settings.telegram_token) as bot:
        try:
            for w in mb.store.due_watches():
                outcome = await run_watch(mb.scraper, mb.store, w, settings)
                for text in outcome.messages:
                    await mb.send(bot, w.chat_id, text)
                    sent += 1
        finally:
            await mb.scraper.close()
            mb.store.close()
    return sent


async def _scrape(settings: Settings, url: str, filters_text: str | None, as_json: bool) -> None:
    from .commands import parse_watch_args
    from .filters import rejection_reason
    from .scraper import SwappaScraper, fetch_plan, normalize_swappa_url

    url = normalize_swappa_url(url)
    spec = parse_watch_args(f"{url} {filters_text or ''}", settings.default_interval_s, 0)
    async with SwappaScraper(settings) as sc:
        plan_url, pages, stop = fetch_plan(url, spec.filters.pages, spec.filters.max_price)
        res = await sc.fetch(plan_url, pages, stop_above=stop)
    if as_json:
        print(json.dumps([l.to_dict() for l in res.listings], ensure_ascii=False, indent=2))
        return
    print(f"Páginas: {res.pages_loaded} · anuncios leídos: {len(res.listings)} · total según Swappa: {res.total_reported}")
    for l in sorted(res.listings, key=lambda x: x.price or 0):
        why = rejection_reason(l, spec.filters)
        mark = "✅" if why is None else "  "
        print(f"{mark} {l.code}  ${l.price or 0:>8.2f}  {str(l.condition or '?'):5} "
              f"bat={str(l.battery or '-'):>3}  {l.storage or '-':6} {l.carrier or '-':10} {l.color or '-':12}"
              f"  {('← ' + why) if why else ''}")


async def _debug(settings: Settings, url: str) -> None:
    from .scraper import SwappaScraper, normalize_swappa_url

    async with SwappaScraper(settings) as sc:
        res = await sc.debug_dump(normalize_swappa_url(url), settings.debug_dir)
    d = res["data"]
    print(f"Motor: {sc.engine}\nTítulo: {d.get('title')}\n{d.get('showing') or '(sin texto «Showing …»)'}")
    print(f"Tarjetas detectadas: {len(d.get('cards', []))} · anuncios leídos: {len(res['listings'])} · "
          f"JSON interceptados: {len(d.get('json_bodies', []))}")
    for k, p in res["files"].items():
        print(f"  {k:8} {p}")
    print("Comparte el archivo *-extract.json (y el .html si hace falta) para ajustar el parser.")


def _migrate_legacy(settings: Settings) -> None:
    """Copia la tabla `reminders` del bot anterior (Heroku Postgres) a SQLite."""
    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor
    except ImportError:
        sys.exit("Instala psycopg2-binary para migrar: pip install psycopg2-binary")
    from .legacy import META_KEY, add_imported, reminders_to_watches
    from .storage import open_store

    url = os.environ.get("LEGACY_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("Define LEGACY_DATABASE_URL con la URL de Postgres del bot anterior.")
    conn = psycopg2.connect(url, sslmode=os.environ.get("PGSSLMODE", "require"))
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM reminders ORDER BY id")
        rows = cur.fetchall()
    conn.close()
    store = open_store(settings)
    if store.get_meta(META_KEY) and "--force" not in sys.argv:
        sys.exit("Las alertas del bot anterior ya se importaron en esta base (usa --force para repetir).")
    watches, warnings = reminders_to_watches(rows, settings.min_interval_s)
    for w in warnings:
        print(f"  ⚠️ {w}")
    n = add_imported(store, watches)
    store.set_meta(META_KEY, f"{len(rows)} reminders -> {n} watches")
    for g in watches:
        print(f"Importada: {g['name']} · chat {g['chat_id']} · cond={','.join(g['filters'].conditions) or 'cualquiera'}"
              f" · {g['count']} recordatorio(s) original(es)")
    print(f"{len(rows)} recordatorios -> {n} alertas")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="swappa_monitor", description="Alertas de Swappa en Telegram")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("bot", help="Bot de Telegram con scheduler interno (por defecto)")
    sub.add_parser("check", help="Revisa una vez las alertas pendientes y sale (para cron)")
    s = sub.add_parser("scrape", help="Lee una URL y muestra los anuncios y los filtros")
    s.add_argument("url")
    s.add_argument("--filters", "-f", help='p. ej. "max=550 cond=mint,good bat=90"')
    s.add_argument("--json", action="store_true")
    d = sub.add_parser("debug", help="Guarda HTML, captura y extracción para diagnosticar")
    d.add_argument("url")
    m = sub.add_parser("migrate-legacy", help="Importa los recordatorios del bot anterior desde Postgres")
    m.add_argument("--force", action="store_true", help="importar aunque ya se haya hecho antes")
    args = p.parse_args(argv)
    _setup_logging(args.verbose)
    settings = Settings()

    if args.cmd in (None, "bot"):
        from .bot import MonitorBot
        MonitorBot(settings).run()
    elif args.cmd == "check":
        if not settings.telegram_token:
            sys.exit("Falta TELEGRAM_TOKEN")
        n = asyncio.run(_check_once(settings))
        print(f"Mensajes enviados: {n}")
    elif args.cmd == "scrape":
        asyncio.run(_scrape(settings, args.url, args.filters, args.json))
    elif args.cmd == "debug":
        asyncio.run(_debug(settings, args.url))
    elif args.cmd == "migrate-legacy":
        _migrate_legacy(settings)


if __name__ == "__main__":
    main()
