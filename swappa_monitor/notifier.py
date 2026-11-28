"""Textos que ve el usuario en Telegram: avisos, resúmenes de filtros, tiempos.

Reglas de estilo (para que todo el bot se vea igual):
- Cada línea o elemento empieza con mayúscula y, si ayuda, con un emoji.
- Negrita solo para lo importante (nombre de la alerta, precio). Cursiva para notas secundarias.
- HTML siempre escapado (nombres de vendedor, títulos, URLs) y mensajes troceados bajo el límite de Telegram.
"""
from __future__ import annotations

import re
from html import escape

from .models import Filters, Listing, Watch

TELEGRAM_LIMIT = 4000

CARRIER_NAMES = {
    "unlocked": "Unlocked", "verizon": "Verizon", "att": "AT&T", "at&t": "AT&T", "tmobile": "T-Mobile",
    "t-mobile": "T-Mobile", "sprint": "Sprint", "boost": "Boost", "cricket": "Cricket", "visible": "Visible",
    "metro": "Metro", "uscellular": "US Cellular", "xfinity": "Xfinity", "spectrum": "Spectrum",
    "mint": "Mint Mobile", "googlefi": "Google Fi", "wifi": "Wi-Fi",
}


# ---------------------------------------------------------------------------------- formatos básicos
def money(p: float | None) -> str:
    if p is None:
        return "?"
    return f"${p:,.0f}" if float(p).is_integer() else f"${p:,.2f}"


def plural(n: int, singular: str, plural_: str | None = None) -> str:
    return f"{n} {singular if n == 1 else (plural_ or singular + 's')}"


def cap(text: str) -> str:
    """Primera letra en mayúscula sin tocar el resto. Respeta nombres como 'iPhone' o 'iPad'."""
    if not text or (len(text) > 1 and text[0].islower() and text[1].isupper()):
        return text
    return text[0].upper() + text[1:]


def join_es(items: list[str], conj: str = "o") -> str:
    """['Mint', 'Good', 'Fair'] -> 'Mint, Good o Fair'."""
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {conj} " + items[-1]


def storage_label(s: str) -> str:
    """'128GB' / '128' -> '128 GB'."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(gb|tb)?\s*", s or "", re.IGNORECASE)
    if not m:
        return s
    return f"{m.group(1)} {(m.group(2) or 'GB').upper()}"


def carrier_label(c: str) -> str:
    key = re.sub(r"[^a-z&-]", "", (c or "").lower())
    return CARRIER_NAMES.get(key, CARRIER_NAMES.get(key.replace("-", ""), cap(c)))


def human_interval(seconds: int) -> str:
    """900 -> '15 min', 5400 -> '1 h 30 min', 86400 -> '1 día'."""
    m = max(1, int(seconds) // 60)
    d, rest = divmod(m, 1440)
    h, mi = divmod(rest, 60)
    parts = []
    if d:
        parts.append(plural(d, "día"))
    if h:
        parts.append(f"{h} h")
    if mi:
        parts.append(f"{mi} min")
    return " ".join(parts)


def human_ago(seconds: int | None) -> str:
    if seconds is None:
        return "Aún no"
    if seconds < 60:
        return "Hace un momento"
    return f"Hace {human_interval(seconds)}"


def alert_title(watch: Watch) -> str:
    return f"<b>{escape(watch.name)}</b> · #{watch.id}"


# ---------------------------------------------------------------------------------- filtros
def filter_lines(f: Filters) -> list[str]:
    """Detalle de los filtros, una línea por concepto (al crear la alerta)."""
    out: list[str] = []
    if f.max_price is not None and f.min_price is not None:
        out.append(f"💰 Precio: entre {money(f.min_price)} y {money(f.max_price)}")
    elif f.max_price is not None:
        out.append(f"💰 Precio: hasta {money(f.max_price)}")
    elif f.min_price is not None:
        out.append(f"💰 Precio: desde {money(f.min_price)}")
    if f.conditions:
        out.append(f"✨ Condición: {join_es([c.capitalize() for c in f.conditions])}")
    if f.min_battery:
        extra = " (también sin dato)" if f.battery_unknown_ok else ""
        out.append(f"🔋 Batería: {f.min_battery}% o más{extra}")
    if f.storage:
        out.append(f"💾 Almacenamiento: {join_es([storage_label(s) for s in f.storage])}")
    if f.carriers:
        out.append(f"📶 Operador: {join_es([carrier_label(c) for c in f.carriers])}")
    if f.colors:
        out.append(f"🎨 Color: {join_es([cap(c) for c in f.colors])}")
    if f.include:
        out.append(f"➕ Debe incluir: {join_es([f'«{w}»' for w in f.include], 'y')}")
    if f.exclude:
        out.append(f"➖ Excluye: {join_es([f'«{w}»' for w in f.exclude])}")
    if f.exclude_sellers:
        out.append(f"🚫 Vendedores ignorados: {join_es(f.exclude_sellers, 'y')}")
    if f.pages:
        out.append(f"📄 Páginas: {f.pages}")
    if not f.price_drops:
        out.append("📉 Bajadas de precio: sin avisos")
    if not out:
        out.append("🔎 Sin filtros: te aviso de cualquier anuncio nuevo")
    return [escape(line) for line in out]


def filter_summary(f: Filters) -> str:
    """Resumen corto en una línea (para /list)."""
    out: list[str] = []
    if f.max_price is not None and f.min_price is not None:
        out.append(f"💰 {money(f.min_price)} a {money(f.max_price)}")
    elif f.max_price is not None:
        out.append(f"💰 Hasta {money(f.max_price)}")
    elif f.min_price is not None:
        out.append(f"💰 Desde {money(f.min_price)}")
    if f.conditions:
        out.append("✨ " + join_es([c.capitalize() for c in f.conditions]))
    if f.min_battery:
        out.append(f"🔋 {f.min_battery}% o más")
    if f.storage:
        out.append("💾 " + join_es([storage_label(s) for s in f.storage]))
    if f.carriers:
        out.append("📶 " + join_es([carrier_label(c) for c in f.carriers]))
    if f.colors:
        out.append("🎨 " + join_es([cap(c) for c in f.colors]))
    if f.include:
        out.append("➕ Incluye " + join_es([f"«{w}»" for w in f.include], "y"))
    if f.exclude:
        out.append("➖ Excluye " + join_es([f"«{w}»" for w in f.exclude]))
    if f.exclude_sellers:
        out.append("🚫 " + plural(len(f.exclude_sellers), "vendedor ignorado", "vendedores ignorados"))
    return escape(" · ".join(out) or "🔎 Sin filtros")


# Compatibilidad: antes se llamaba así
describe_filters = filter_summary


# ---------------------------------------------------------------------------------- anuncios
def format_listing(l: Listing, old_price: float | None = None) -> str:
    if old_price is not None:
        head = f"📉 <b>{money(l.price)}</b> <s>{money(old_price)}</s>"
        if l.price is not None and old_price > l.price:
            head += f" (−{money(old_price - l.price)})"
    else:
        head = f"📱 <b>{money(l.price)}</b>"
    bits = [l.condition.capitalize() if l.condition else None, f"🔋 {l.battery}%" if l.battery else None]
    if any(bits):
        head += " · " + " · ".join(b for b in bits if b)
    specs = [storage_label(l.storage) if l.storage else None, carrier_label(l.carrier) if l.carrier else None,
             cap(l.color) if l.color else None, l.model]
    spec_line = " · ".join(escape(s) for s in specs if s)
    if not spec_line and l.attrs:
        spec_line = " · ".join(escape(a) for a in l.attrs[:5])
    lines = [head]
    if spec_line:
        lines.append(spec_line)
    who = [f"👤 {escape(l.seller)}" if l.seller else "", f"📍 {escape(l.location)}" if l.location else ""]
    if any(who):
        lines.append(" · ".join(w for w in who if w))
    lines.append(f'🔗 <a href="{escape(l.url, quote=True)}">Ver anuncio</a>')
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
    if full:
        verb = "cumple" if len(new) == 1 else "cumplen"
        header = f"🔎 {alert_title(watch)}\n<i>{plural(len(new), 'anuncio')} {verb} tus filtros ahora mismo</i>"
    else:
        parts = []
        if new:
            parts.append(plural(len(new), "anuncio nuevo", "anuncios nuevos"))
        if drops:
            parts.append(plural(len(drops), "bajada de precio", "bajadas de precio"))
        header = f"🔔 {alert_title(watch)}\n<i>{cap(' y '.join(parts))}</i>"
    blocks = [format_listing(l, old) for l, old in drops[:max_items]]
    blocks += [format_listing(l) for l in new[: max(0, max_items - len(blocks))]]
    hidden = len(new) + len(drops) - len(blocks)
    footer = (f'<i>…y {hidden} más.</i> <a href="{escape(watch.url, quote=True)}">Ver todos en Swappa</a>'
              if hidden > 0 else "")
    return chunk(blocks, header, footer)


# ---------------------------------------------------------------------------------- estado de la alerta
def no_results(watch: Watch, scanned: int) -> str:
    return (f"😶 {alert_title(watch)}\nAhora mismo ningún anuncio cumple tus filtros "
            f"<i>({plural(scanned, 'anuncio revisado', 'anuncios revisados')})</i>.\n"
            f"Te aviso en cuanto aparezca uno.")


def check_failed(watch: Watch, fails: int, blocked: bool) -> str:
    reason = ("Swappa me pidió una verificación anti-bot." if blocked
              else "No pude conectar con Swappa.")
    return (f"⚠️ {alert_title(watch)}\n{reason}\n"
            f"<i>{cap(plural(fails, 'intento fallido', 'intentos fallidos'))} seguidos. "
            f"Lo seguiré intentando en cada revisión.</i>")


def check_recovered(watch: Watch) -> str:
    return f"✅ {alert_title(watch)}\nYa puedo revisar Swappa otra vez."


def parser_broken(watch: Watch, total: int | None, empty: int) -> str:
    reason = (f"Swappa dice que hay {total} anuncios, pero no pude leer ninguno." if total
              else f"Llevo {empty} revisiones seguidas sin leer ningún anuncio.")
    return (f"🛠️ {alert_title(watch)}\n{reason}\nPuede que Swappa haya cambiado su página. "
            f"Usa /debug {watch.id} para generar un diagnóstico.")
