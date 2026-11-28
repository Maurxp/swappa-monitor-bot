"""Interpretación de los argumentos de /watch (y del formato heredado de /remind)."""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from urllib.parse import urlparse

from .models import Filters
from .parsing import CONDITIONS, normalize_condition
from .scraper import normalize_swappa_url

# Condiciones de dos palabras que aceptaba el bot antiguo (/remind URL 700 Open Box 90 2h).
TWO_WORD_CONDITIONS = {("open", "box"), ("like", "new")}


def to_condition(value: str) -> str:
    """'Good' -> 'good', 'Open Box' -> 'new', 'Like New' -> 'mint'. Si no la reconoce, la devuelve tal cual."""
    return normalize_condition(value) or value.strip().lower()

INTERVAL_RE = re.compile(r"^(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?$", re.IGNORECASE)
SPECIAL_WORDS = {
    "iphone": "iPhone", "ipad": "iPad", "macbook": "MacBook", "imac": "iMac", "airpods": "AirPods",
    "ipod": "iPod", "ps5": "PS5", "ps4": "PS4", "xl": "XL", "se": "SE", "5g": "5G", "4g": "4G",
    "oled": "OLED", "gb": "GB", "tb": "TB", "m1": "M1", "m2": "M2", "m3": "M3", "m4": "M4", "m5": "M5",
}
LIST_KEYS = {
    "cond": "conditions", "condition": "conditions", "conditions": "conditions", "condicion": "conditions",
    "storage": "storage", "gb": "storage", "almacenamiento": "storage",
    "carrier": "carriers", "carriers": "carriers", "operador": "carriers",
    "color": "colors", "colors": "colors",
    "include": "include", "incluir": "include", "has": "include",
    "exclude": "exclude", "excluir": "exclude", "not": "exclude",
    "seller_exclude": "exclude_sellers", "exclude_seller": "exclude_sellers", "no_seller": "exclude_sellers",
}


class CommandError(ValueError):
    pass


@dataclass
class WatchSpec:
    url: str
    name: str
    filters: Filters
    interval_s: int


def parse_interval(s: str) -> int:
    s = s.strip().lower()
    if s.isdigit():
        return int(s) * 60
    m = INTERVAL_RE.match(s)
    if not m or not any(m.groups()):
        raise CommandError(f"La frecuencia «{s}» no es válida. Usa, por ejemplo, 15m, 2h, 1d o 1h30m.")
    d, h, mi = (int(g) if g else 0 for g in m.groups())
    return d * 86400 + h * 3600 + mi * 60


def name_from_url(url: str) -> str:
    path = urlparse(url).path.strip("/").split("/")
    slug = path[-1] if path and path[-1] else "Swappa"
    words = [SPECIAL_WORDS.get(w.lower(), w.capitalize()) for w in slug.split("-") if w]
    return " ".join(words) or "Swappa"


def _split(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _number(v: str, what: str) -> float:
    try:
        return float(v.replace("$", "").replace(",", ""))
    except ValueError:
        raise CommandError(f"{what}: «{v}» no es un número válido.") from None


def parse_watch_args(text: str, default_interval_s: int, min_interval_s: int) -> WatchSpec:
    """Acepta:
    /watch <url> max=550 cond=mint,good bat=90 every=30m storage=256 carrier=unlocked
    /watch <url> 550 mint 90% 30m              (posicional flexible)
    /remind <url> 700 Good 90 2h               (formato heredado del bot anterior)
    """
    tokens = _split(text)
    if not tokens:
        raise CommandError("Falta la URL de Swappa.")
    try:
        url = normalize_swappa_url(tokens[0])
    except ValueError as e:
        raise CommandError(str(e)) from None

    f = Filters()
    interval = default_interval_s
    name = ""
    positional: list[str] = []
    for tok in tokens[1:]:
        if positional and (positional[-1].lower(), tok.lower()) in TWO_WORD_CONDITIONS:
            positional[-1] += " " + tok
        else:
            positional.append(tok)
    legacy = len(positional) == 4 and re.fullmatch(r"[\d.,$]+", positional[0]) and positional[2].isdigit()
    if legacy:  # precio condición batería frecuencia
        f.max_price = _number(positional[0], "Precio")
        if positional[1].lower() not in ("any", "cualquiera"):
            f.conditions = [to_condition(positional[1])]
        f.min_battery = int(positional[2])
        interval = parse_interval(positional[3])
        positional = []

    for tok in positional:
        if "=" in tok:
            key, val = tok.split("=", 1)
            key = key.strip().lower()
            val = val.strip()
            if key in ("max", "max_price", "precio", "price"):
                f.max_price = _number(val, "Precio")
            elif key in ("min", "min_price"):
                f.min_price = _number(val, "Precio mínimo")
            elif key in ("bat", "battery", "bateria", "batería"):
                f.min_battery = int(_number(val.rstrip("%"), "Batería"))
            elif key in ("bat_unknown", "battery_unknown", "sin_bateria"):
                f.battery_unknown_ok = val.lower() in ("ok", "yes", "si", "sí", "1", "true")
            elif key in ("every", "cada", "freq", "interval"):
                interval = parse_interval(val)
            elif key in ("pages", "paginas", "páginas"):
                f.pages = 0 if val.lower() in ("auto", "0") else max(1, min(10, int(_number(val, "Páginas"))))
            elif key in ("drops", "bajadas"):
                f.price_drops = val.lower() not in ("off", "no", "0", "false")
            elif key in ("name", "nombre"):
                name = val
            elif key in LIST_KEYS:
                values = [v.strip() for v in val.split(",") if v.strip()]
                setattr(f, LIST_KEYS[key], [to_condition(v) for v in values] if LIST_KEYS[key] == "conditions" else values)
            else:
                raise CommandError(f"No conozco el filtro «{key}». Mira la lista de filtros disponibles.")
            continue
        low = tok.lower()
        if low in CONDITIONS or " " in low and normalize_condition(low):
            f.conditions.append(to_condition(low))
        elif re.fullmatch(r"\d{1,3}%", low):
            f.min_battery = int(low[:-1])
        elif re.fullmatch(r"\$?[\d,]+(\.\d+)?", low):
            f.max_price = _number(low, "Precio")
        elif INTERVAL_RE.match(low) and any(INTERVAL_RE.match(low).groups()):
            interval = parse_interval(low)
        else:
            raise CommandError(f"No entendí «{tok}». Escribe los filtros como filtro=valor, por ejemplo: "
                               "max=550 cond=mint bat=90 every=30m")

    for c in f.conditions:
        if c not in CONDITIONS:
            raise CommandError(f"La condición «{c}» no existe. Usa new, mint, good o fair.")
    if not 0 <= f.min_battery <= 100:
        raise CommandError("La batería debe estar entre 0 y 100.")
    if interval < min_interval_s:
        interval = min_interval_s
    return WatchSpec(url=url, name=name or name_from_url(url), filters=f, interval_s=interval)
