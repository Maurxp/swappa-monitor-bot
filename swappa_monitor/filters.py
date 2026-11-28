from __future__ import annotations

from .models import Filters, Listing
from .parsing import compact, norm


def _haystack(l: Listing) -> str:
    return norm(" ".join([l.title, l.raw_text, " ".join(l.attrs), l.color or "", l.carrier or "",
                          l.storage or "", l.model or ""]))


def rejection_reason(l: Listing, f: Filters) -> str | None:
    """None si el anuncio cumple; si no, el motivo (útil para /debug)."""
    if l.price is None:
        return "sin precio"
    if f.max_price is not None and l.price > f.max_price:
        return f"precio {l.price} > {f.max_price}"
    if f.min_price is not None and l.price < f.min_price:
        return f"precio {l.price} < {f.min_price}"

    if f.conditions:
        if not l.condition:
            return "condición desconocida"
        if l.condition.lower() not in [c.lower() for c in f.conditions]:
            return f"condición {l.condition}"

    # Comportamiento heredado ("Filtro Batería ESTRICTO"): si pides batería mínima,
    # los anuncios sin batería reportada se descartan, salvo battery_unknown_ok.
    if f.min_battery > 0:
        if l.battery is None:
            if not f.battery_unknown_ok:
                return "batería no reportada"
        elif l.battery < f.min_battery:
            return f"batería {l.battery}% < {f.min_battery}%"

    hay = _haystack(l)
    hay_compact = compact(hay)

    if f.storage:
        wanted = [compact(s if any(u in s.lower() for u in ("gb", "tb")) else s + "gb") for s in f.storage]
        have = compact(l.storage) if l.storage else None
        if have:
            if have not in wanted:
                return f"almacenamiento {l.storage}"
        elif not any(w in hay_compact for w in wanted):
            return "almacenamiento desconocido"

    if f.carriers:
        have = compact(l.carrier) if l.carrier else ""
        if not any(compact(c) == have or (not have and compact(c) in hay_compact) for c in f.carriers):
            return f"operador {l.carrier or 'desconocido'}"

    if f.colors:
        if not any(norm(c) in hay for c in f.colors):
            return f"color {l.color or 'desconocido'}"

    for word in f.include:
        if norm(word) not in hay:
            return f"no contiene '{word}'"
    for word in f.exclude:
        if norm(word) in hay:
            return f"contiene '{word}'"

    if f.exclude_sellers and l.seller:
        if norm(l.seller) in [norm(s) for s in f.exclude_sellers]:
            return f"vendedor excluido {l.seller}"
    return None


def matches(l: Listing, f: Filters) -> bool:
    return rejection_reason(l, f) is None
