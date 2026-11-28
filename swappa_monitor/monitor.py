"""Ejecuta una alerta: scraping -> filtros -> comparación con lo ya visto -> mensajes."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from .config import Settings
from .filters import matches
from .models import Listing, Watch
from .notifier import check_failed, check_recovered, format_alert, no_results, parser_broken
from .scraper import BlockedError, SwappaScraper, fetch_plan
from .storage import Store

log = logging.getLogger(__name__)

# Los fallos sueltos (un corte de red) no se notifican: solo a partir de este número seguido.
NOTIFY_AFTER_FAILS = 3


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
        url, pages, stop = fetch_plan(watch.url, watch.filters.pages, watch.filters.max_price)
        result = await scraper.fetch(url, pages, stop_above=stop)
    except Exception as e:  # red, bloqueo, timeout...
        fails = watch.fail_count + 1
        store.update_status(watch.id, last_checked=now, fail_count=fails)
        out.error = f"{type(e).__name__}: {e}"
        log.warning("Alerta #%s falló (%d seguidas): %s", watch.id, fails, out.error)
        # Al usuario, un texto claro (el detalle técnico queda en los logs). Luego se recuerda cada 48 fallos.
        if full or fails == NOTIFY_AFTER_FAILS or fails % 48 == 0:
            out.messages.append(check_failed(watch, fails, isinstance(e, BlockedError)))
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
        out.messages.append(no_results(watch, len(listings)))

    # "Ya puedo revisar" solo si antes se le avisó del problema.
    if watch.fail_count >= NOTIFY_AFTER_FAILS:
        out.messages.append(check_recovered(watch))

    # Salud del parser: si no leemos ningún anuncio, puede que Swappa haya cambiado la página.
    empty = watch.empty_count + 1 if not listings else 0
    alerted = watch.health_alerted
    surely_broken = not listings and (result.total_reported or 0) > 0
    if not listings and not alerted and (surely_broken or empty >= settings.empty_alert_after):
        alerted = True
        log.warning("Alerta #%s: posible cambio en la página de Swappa (%s)", watch.id, watch.url)
        out.messages.append(parser_broken(watch, result.total_reported if surely_broken else None, empty))
    if listings:
        alerted = False
    store.update_status(watch.id, last_checked=now, fail_count=0, empty_count=empty, health_alerted=alerted)
    log.info("Alerta #%s: %d leídos, %d cumplen, %d nuevos, %d bajadas", watch.id, out.scraped, out.matched,
             out.new, out.drops)
    return out
