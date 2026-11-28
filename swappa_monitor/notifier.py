"""Formato de los mensajes de Telegram (HTML escapado, troceado bajo el límite de 4096 caracteres)."""
from __future__ import annotations

from html import escape

from .models import Filters, Listing, Watch

TELEGRAM_LIMIT = 4000


def _money(p: float | None) -> str:
    if p is None:
        return "?"
    return f"${p:,.0f}" if float(p).is_integer() else f"${p:,.2f}"


def format_listing(l: Listing, old_price: float | None = None) -> str:
    head = f"📱 <b>{_money(l.price)}</b>"
    if old_price is not None:
        head = f"📉 <b>{_money(l.price)}</b> <s>{_money(old_price)}</s>"
    bits = [b for b in (l.condition.capitalize() if l.condition else None,
                        f"🔋 {l.battery}%" if l.battery else None) if b]
    if bits:
        head += " · " + " · ".join(bits)
    specs = " · ".join(escape(s) for s in (l.storage, l.carrier, l.color, l.model) if s)
    if not specs and l.attrs:
        specs = " · ".join(escape(a) for a in l.attrs[:5])
    lines = [head]
    if specs:
        lines.append(specs)
    who = " ".join(x for x in (escape(l.seller) if l.seller else "", f"({escape(l.location)})" if l.location else "") if x)
    if who:
        lines.append(f"👤 {who}")
    lines.append(f'<a href="{escape(l.url, quote=True)}">Ver anuncio {escape(l.code)}</a>')
    return "\n".join(lines)


def chunk(blocks: list[str], header: str, footer: str = "") -> list[str]:
    msgs: list[str] = []
    cur = header
    for b in blocks:
        piece = "\n\n" + b
        if len(cur) + len(piece) > TELEGRAM_LIMIT:
            msgs.append(cur)
            cur = b
        else:
            cur += piece
    if footer:
        if len(cur) + len(footer) + 2 > TELEGRAM_LIMIT:
            msgs.append(cur)
            cur = footer
        else:
            cur += "\n\n" + footer
    msgs.append(cur)
    return msgs


def format_alert(watch: Watch, new: list[Listing], drops: list[tuple[Listing, float]],
                 max_items: int = 10, full: bool = False) -> list[str]:
    if not new and not drops:
        return []
    new = sorted(new, key=lambda l: l.price or 0)
    drops = sorted(drops, key=lambda d: d[0].price or 0)
    name = escape(watch.name)
    if full:
        header = f"🔎 <b>{name}</b> (#{watch.id}): {len(new)} anuncio(s) cumplen tus filtros ahora mismo"
    else:
        parts = []
        if new:
            parts.append(f"{len(new)} nuevo(s)")
        if drops:
            parts.append(f"{len(drops)} bajada(s) de precio")
        header = f"🔔 <b>{name}</b> (#{watch.id}): " + " y ".join(parts)
    blocks = [format_listing(l, old) for l, old in drops[:max_items]]
    blocks += [format_listing(l) for l in new[: max(0, max_items - len(blocks))]]
    hidden = len(new) + len(drops) - len(blocks)
    footer = f'<i>…y {hidden} más. <a href="{escape(watch.url, quote=True)}">Ver todos en Swappa</a></i>' if hidden > 0 else ""
    return chunk(blocks, header, footer)


def describe_filters(f: Filters) -> str:
    out = []
    if f.max_price is not None:
        out.append(f"💰 máx {_money(f.max_price)}")
    if f.min_price is not None:
        out.append(f"mín {_money(f.min_price)}")
    if f.conditions:
        out.append("✨ " + "/".join(c.capitalize() for c in f.conditions))
    if f.min_battery:
        out.append(f"🔋 ≥{f.min_battery}%" + (" (o sin dato)" if f.battery_unknown_ok else ""))
    if f.storage:
        out.append("💾 " + "/".join(f.storage))
    if f.carriers:
        out.append("📶 " + "/".join(f.carriers))
    if f.colors:
        out.append("🎨 " + "/".join(f.colors))
    if f.include:
        out.append("➕ " + ", ".join(f.include))
    if f.exclude:
        out.append("➖ " + ", ".join(f.exclude))
    if f.exclude_sellers:
        out.append("🚫 " + ", ".join(f.exclude_sellers))
    return escape(" · ".join(out) or "sin filtros")


def human_interval(seconds: int) -> str:
    m = seconds // 60
    if m % 1440 == 0 and m >= 1440:
        return f"{m // 1440} día(s)"
    if m % 60 == 0 and m >= 60:
        return f"{m // 60} h"
    return f"{m} min"
