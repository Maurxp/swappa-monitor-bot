"""Importa las alertas del bot anterior (tabla `reminders`) a la v2.

El bot anterior solo admitía una condición por alerta, así que era habitual tener dos casi iguales
("Good" y "Mint" con la misma URL, precio, batería y frecuencia). Aquí se unen en una sola alerta
con cond=good,mint: la misma página de Swappa se revisa una vez en lugar de dos.

La tabla `reminders` no se modifica (sirve de respaldo y para volver atrás con un rollback).
"""
from __future__ import annotations

import logging
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .commands import name_from_url
from .models import Filters
from .parsing import CONDITIONS, normalize_condition
from .scraper import normalize_swappa_url
from .storage import Store, spread_start

log = logging.getLogger(__name__)
META_KEY = "legacy_reminders_imported"


def _without_condition(url: str) -> str:
    """Quita ?condition=… y los parámetros vacíos (color=&storage=): así Good y Mint comparten búsqueda."""
    parts = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if v and k.lower() != "condition"]
    return urlunparse(parts._replace(query=urlencode(q)))


def reminders_to_watches(rows: Iterable[dict[str, Any]], min_interval_s: int) -> tuple[list[dict[str, Any]], list[str]]:
    """Filas de `reminders` -> alertas v2 (agrupadas). Devuelve (alertas, avisos)."""
    groups: dict[tuple, dict[str, Any]] = {}
    warnings: list[str] = []
    for r in rows:
        try:
            url = normalize_swappa_url(str(r["url"]))
        except ValueError:
            warnings.append(f"URL no válida, omitida: {r.get('url')}")
            continue
        raw_cond = (r.get("condition") or "").strip()
        cond = normalize_condition(raw_cond)
        if raw_cond and not cond and raw_cond.lower() not in ("any", "cualquiera"):
            warnings.append(f"condición «{raw_cond}» no reconocida en {url}: se importa sin filtro de condición")
        interval = max(int(min_interval_s), int(r.get("frequency_seconds") or 1800))
        key = (str(r["chat_id"]), _without_condition(url), float(r["max_price"]), int(r.get("min_battery") or 0),
               interval)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "chat_id": key[0], "url": url, "interval_s": interval, "urls": set(),
                "name": (r.get("device_name") or "").strip() or name_from_url(url),
                "filters": Filters(max_price=key[2], min_battery=key[3]),
                "any_condition": False, "count": 0,
            }
        g["count"] += 1
        g["urls"].add(url)
        if cond is None:
            g["any_condition"] = True  # una de las alertas del grupo aceptaba cualquier condición
        elif cond not in g["filters"].conditions:
            g["filters"].conditions.append(cond)
    out = []
    for g in groups.values():
        f: Filters = g["filters"]
        f.conditions = [] if g["any_condition"] else sorted(f.conditions, key=CONDITIONS.index)
        # Una sola URL original: se conserva (Swappa ya filtra la condición). Varias: búsqueda común sin condición.
        urls = g.pop("urls")
        g["url"] = next(iter(urls)) if len(urls) == 1 else _without_condition(g["url"])
        out.append(g)
    return out, warnings


def add_imported(store: Store, watches: list[dict[str, Any]]) -> int:
    for g in watches:
        store.add_watch(g["chat_id"], g["url"], g["name"], g["filters"], g["interval_s"],
                        last_checked=spread_start(g["interval_s"]))
    return len(watches)


def import_from_same_db(store: Store, min_interval_s: int) -> int:
    """Primer arranque: importa `reminders` si existe en la misma base y no se importó antes."""
    if store.get_meta(META_KEY):
        return 0
    if not store.table_exists("reminders"):
        store.set_meta(META_KEY, "no-table")
        return 0
    rows = store.query("SELECT * FROM reminders ORDER BY id")
    watches, warnings = reminders_to_watches(rows, min_interval_s)
    for w in warnings:
        log.warning("Importación: %s", w)
    n = add_imported(store, watches)
    store.set_meta(META_KEY, f"{len(rows)} reminders -> {n} watches")
    log.info("Importadas %d alertas del bot anterior (%d recordatorios originales)", n, len(rows))
    return n
