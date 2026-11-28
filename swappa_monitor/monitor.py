"""Ejecuta una alerta: scraping -> filtros -> comparación con lo ya visto -> mensajes."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from html import escape

from .config import Settings
from .filters import matches
from .models import Listing, Watch
from .notifier import format_alert
from .scraper import BlockedError, SwappaScraper
from .storage import Store

log = logging.getLogger(__name__)


@dataclass
class RunOutcome:
    messages: list[str] = field(default_factory=list)
    scraped: int = 0
    matched: int = 0
    new: int = 0
    drops: int = 0
    error: str | None = None


async def run_watch(scraper: SwappaScraper, store: Store, watch: Watch, settings: Settings,
                    full: bool = False) -> RunOutcome:
    """full=True: muestra todo lo que cumple ahora (al crear la alerta o con /check)."""
    out = RunOutcome()
    now = int(time.time())
    try:
        result = await scraper.fetch(watch.url, watch.filters.max_pages, stop_above=watch.filters.max_price)
    except Exception as e:  # red, bloqueo, timeout...
        fails = watch.fail_count + 1
        store.update_status(watch.id, last_checked=now, fail_count=fails)
        out.error = f"{type(e).__name__}: {e}"
        log.warning("Alerta #%s falló (%d seguidas): %s", watch.id, fails, out.error)
        # Aviso al 3.er fallo seguido (los cortes sueltos no molestan) y luego cada 48.
        if full or fails == 3 or fails % 48 == 0:
            hint = ("Swappa pidió verificación anti-bot. Prueba BROWSER_CHANNEL=chrome, HEADLESS=false o un proxy."
                    if isinstance(e, BlockedError) else "Reintentaré en la próxima revisión.")
            out.messages.append(
                f"⚠️ <b>{escape(watch.name)}</b> (#{watch.id}): no pude revisar Swappa "
                f"({fails} fallo(s) seguidos).\n<code>{escape(out.error[:300])}</code>\n{hint}"
            )
        return out

    listings = result.listings
    out.scraped = len(listings)
    matched = [l for l in listings if matches(l, watch.filters)]
    out.matched = len(matched)

    seen = store.seen_prices(watch.id)
    if full:
        new = matched
        drops: list[tuple[Listing, float]] = []
    else:
        new = [l for l in matched if l.code not in seen]
        drops = [(l, seen[l.code]) for l in matched
                 if watch.filters.price_drops and l.code in seen and seen[l.code] and l.price
                 and l.price < seen[l.code] - 0.5]
    out.new, out.drops = len(new), len(drops)
    store.mark_seen(watch.id, matched)
    out.messages.extend(format_alert(watch, new, drops, settings.max_results_per_message, full=full))
    if full and not matched:
        out.messages.append(f"😥 <b>{escape(watch.name)}</b> (#{watch.id}): ahora mismo nada cumple tus filtros "
                            f"({len(listings)} anuncios revisados). Te aviso cuando aparezca algo.")

    if watch.fail_count:
        out.messages.append(f"✅ <b>{escape(watch.name)}</b> (#{watch.id}): vuelvo a poder revisar Swappa.")

    # Salud del parser: si no leemos ningún anuncio, puede que Swappa haya cambiado la página.
    empty = watch.empty_count + 1 if not listings else 0
    alerted = watch.health_alerted
    surely_broken = not listings and (result.total_reported or 0) > 0
    if not listings and not alerted and (surely_broken or empty >= settings.empty_alert_after):
        alerted = True
        reason = (f"la página dice que hay {result.total_reported} anuncios pero no pude leer ninguno"
                  if surely_broken else f"llevo {empty} revisiones seguidas sin leer ningún anuncio")
        out.messages.append(
            f"🛠️ <b>{escape(watch.name)}</b> (#{watch.id}): {reason}. Es posible que Swappa haya cambiado "
            f"su página. Ejecuta <code>python -m swappa_monitor debug \"{escape(watch.url)}\"</code> "
            f"o usa /debug {watch.id} y comparte los archivos generados."
        )
    if listings:
        alerted = False
    store.update_status(watch.id, last_checked=now, fail_count=0, empty_count=empty, health_alerted=alerted)
    log.info("Alerta #%s: %d leídos, %d cumplen, %d nuevos, %d bajadas", watch.id, out.scraped, out.matched,
             out.new, out.drops)
    return out
