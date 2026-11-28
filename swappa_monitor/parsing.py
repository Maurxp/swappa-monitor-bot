"""Convierte lo extraído de la página (texto de tarjetas, microdatos, JSON) en objetos Listing.

La idea clave frente a la versión anterior: NO depender de nombres de clases CSS.
Swappa cambia su maquetación (tabla -> tarjetas), pero el texto que ve el comprador
("Good Apple iPhone 15 Pro - Boost, Blue, 256 GB, A2848", "$549", "97%") y el código
del anuncio (LABJ77478 en /listing/view/LABJ77478) cambian mucho menos.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from .models import Listing

BASE_URL = "https://swappa.com"

# Códigos observados: LAAY80202, LABG11053, LYAW86263
CODE_RE = re.compile(r"\bL[A-Z]{3}\d{5}\b")
LISTING_HREF_RE = re.compile(r"/listing/(?:view/)?(L[A-Z]{3}\d{5})\b")

CONDITIONS = ["new", "mint", "good", "fair"]
CONDITION_ALIASES = {
    "open box": "new",
    "sealed": "new",
    "like new": "mint",
    "excellent": "mint",
    "newcondition": "new",
    "usedcondition": None,   # schema.org genérico: no dice nada útil
    "refurbishedcondition": None,
}
# Línea suelta de condición: "Good" o, en el rediseño actual, "Fair condition".
CONDITION_LINE_RE = re.compile(r"^\s*(new|mint|good|fair|like new|open box)(?:\s+condition)?\s*$", re.IGNORECASE)
TITLE_RE = re.compile(r"^\s*(New|Mint|Good|Fair)\s+(.+?)\s+[-–—]\s+(.+?)\s*$", re.IGNORECASE)

PRICE_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?")
PRICE_NOISE_RE = re.compile(r"ship|save|off\b|fee|/mo|month|trade|credit|was\b|msrp|retail", re.IGNORECASE)

BATTERY_LABELED_RE = re.compile(r"(\d{1,3})\s?%\s*(?:battery|batt|health|bh)|(?:battery|batt|health)[^\d%]{0,20}(\d{1,3})\s?%", re.IGNORECASE)
BARE_PERCENT_LINE_RE = re.compile(r"^\s*(\d{1,3})\s?%\s*$")
PERCENT_NOISE_RE = re.compile(r"positive|feedback|rating|off\b|save|discount", re.IGNORECASE)

STORAGE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s?(GB|TB)\s*$", re.IGNORECASE)
MODEL_RE = re.compile(r"^(?:[A-Z]{1,3}-?[A-Z]?\d{3,5}[A-Z0-9]{0,3}|[A-Z0-9]{4,6}\d)$")
LOCATION_RE = re.compile(r"\b((?:[A-Z][a-z.'-]+\s){0,3}[A-Z][a-z.'-]+),\s?([A-Z]{2})\b")

CARRIERS = [
    "unlocked", "verizon", "at&t", "att", "t-mobile", "tmobile", "sprint", "boost", "boost mobile",
    "visible", "cricket", "metro", "metropcs", "metro by t-mobile", "us cellular", "u.s. cellular",
    "xfinity", "xfinity mobile", "spectrum", "spectrum mobile", "mint mobile", "google fi",
    "tracfone", "straight talk", "total wireless", "total by verizon", "consumer cellular",
    "ting", "us mobile", "wifi only", "wi-fi only", "wifi", "cellular",
]


def norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def compact(s: str | None) -> str:
    """'256 GB' -> '256gb', 'T-Mobile' -> 'tmobile'."""
    return re.sub(r"[^a-z0-9]", "", norm(s))


def absolute_url(href: str) -> str:
    if href.startswith("http"):
        return href
    return BASE_URL + (href if href.startswith("/") else "/" + href)


def listing_url(code: str) -> str:
    return f"{BASE_URL}/listing/view/{code}"


def parse_price(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    s = str(value).strip()
    m = PRICE_RE.search(s) or re.search(r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?", s)
    if not m:
        return None
    whole = m.group(1).replace(",", "")
    cents = m.group(2) or "0"
    try:
        price = float(f"{whole}.{cents}")
    except ValueError:
        return None
    return price if price > 0 else None


def price_from_text(lines: Iterable[str]) -> float | None:
    """El precio del anuncio en el texto de la tarjeta.

    Si hay varios importes (precio tachado, envío, 'Save $40'...), descartamos los que vienen
    con palabras de ruido y nos quedamos con el menor importe razonable.
    """
    candidates: list[float] = []
    for line in lines:
        if PRICE_NOISE_RE.search(line):
            continue
        for m in PRICE_RE.finditer(line):
            p = parse_price(m.group(0))
            if p and p >= 5:
                candidates.append(p)
    return min(candidates) if candidates else None


def battery_from_text(lines: list[str]) -> int | None:
    text = "\n".join(lines)
    m = BATTERY_LABELED_RE.search(text)
    if m:
        val = int(m.group(1) or m.group(2))
        return val if 1 <= val <= 100 else None
    for line in lines:
        if PERCENT_NOISE_RE.search(line):
            continue
        m = BARE_PERCENT_LINE_RE.match(line)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 100:
                return val
    return None


def normalize_condition(value: str | None) -> str | None:
    if not value:
        return None
    v = norm(value)
    v = v.rsplit("/", 1)[-1]  # https://schema.org/NewCondition -> newcondition
    if v in CONDITION_ALIASES:
        return CONDITION_ALIASES[v]
    for c in CONDITIONS:
        if v == c or v.startswith(c + " ") or v.startswith(c + ","):
            return c
    return None


def labeled_value(lines: list[str], labels: Iterable[str]) -> str | None:
    """Valor de un campo etiquetado: "Color: Blue" o "Color:" seguido de "Blue" en la línea siguiente."""
    labels = tuple(l.lower() for l in labels)
    for i, line in enumerate(lines):
        head, sep, rest = line.partition(":")
        if not sep or head.strip().lower() not in labels:
            continue
        value = rest.strip() or (lines[i + 1].strip() if i + 1 < len(lines) else "")
        if value and not re.fullmatch(r"[-–—?%\s]*", value) and len(value) <= 40:
            return value
    return None


def classify_attrs(parts: list[str]) -> dict[str, str | None]:
    out: dict[str, str | None] = {"storage": None, "carrier": None, "color": None, "model": None}
    leftovers: list[str] = []
    for raw in parts:
        p = raw.strip()
        if not p or CODE_RE.fullmatch(p):
            continue
        m = STORAGE_RE.match(p)
        if m and out["storage"] is None:
            num = m.group(1).rstrip("0").rstrip(".") if "." in m.group(1) else m.group(1)
            out["storage"] = f"{num}{m.group(2).upper()}"
            continue
        if norm(p) in CARRIERS and out["carrier"] is None:
            out["carrier"] = p
            continue
        if MODEL_RE.match(p) and any(ch.isdigit() for ch in p) and out["model"] is None:
            out["model"] = p
            continue
        leftovers.append(p)
    if leftovers:
        out["color"] = leftovers[0]
    return out


def parse_title(title: str) -> dict[str, Any]:
    """'Good Apple iPhone 15 Pro - Boost, Blue, 256 GB, A2848' -> campos."""
    m = TITLE_RE.match(title or "")
    if not m:
        return {}
    cond, _product, attr_str = m.groups()
    parts = [p.strip() for p in attr_str.split(",") if p.strip()]
    data: dict[str, Any] = {"condition": cond.lower(), "attrs": parts}
    data.update(classify_attrs(parts))
    return data


def find_title(lines: list[str]) -> str:
    for line in lines:
        if TITLE_RE.match(line):
            return line.strip()
    dashed = [l for l in lines if " - " in l and len(l) < 200]
    return max(dashed, key=len).strip() if dashed else (lines[0].strip() if lines else "")


def listing_from_card(card: dict[str, Any]) -> Listing | None:
    """Construye un Listing desde lo que devuelve el JS de extracción del DOM.

    card = {code, href, text, title?, itemprops: {price, itemCondition, ...}, seller?}
    """
    text: str = card.get("text") or ""
    href: str = card.get("href") or ""
    code = card.get("code")
    if not code:
        m = LISTING_HREF_RE.search(href) or CODE_RE.search(text)
        code = m.group(1) if m and m.groups() else (m.group(0) if m else None)
    if not code:
        return None

    parts = [p.strip() for p in (card.get("parts") or []) if p and p.strip()]
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    # Las "parts" (nodos de texto sueltos) separan atributos que innerText junta en una línea.
    for p in parts:
        if p not in lines:
            lines.append(p)
    props: dict[str, Any] = card.get("itemprops") or {}
    title = (card.get("title") or "").strip()
    if not TITLE_RE.match(title):
        title = find_title(lines) or title

    t = parse_title(title)
    if not t:  # sin título "Condición Producto - attrs": clasificamos los textos sueltos
        spec = classify_attrs([p for p in parts if len(p) <= 30])
        t = {k: v for k, v in spec.items() if k in ("storage", "carrier", "model") and v}
        t["attrs"] = [v for v in (t.get("carrier"), t.get("storage"), t.get("model")) if v]
    price = parse_price(props.get("price")) or price_from_text(lines)
    condition = t.get("condition") or normalize_condition(props.get("itemCondition"))
    if not condition:
        for line in lines:
            m = CONDITION_LINE_RE.match(line)
            c = normalize_condition(m.group(1)) if m else None
            if c:
                condition = c
                break
    if not t.get("color"):
        t["color"] = labeled_value(lines, ("color", "colour"))
    if not t.get("storage"):
        st = labeled_value(lines, ("storage", "capacity"))
        sm = STORAGE_RE.match(st or "")
        if sm:
            t["storage"] = f"{sm.group(1)}{sm.group(2).upper()}"

    seller = (card.get("seller") or "").strip() or None
    if not seller:
        # Rediseño actual: "...\nInvincible Inc\n28\nRatings\nBeatty, NV" -> el vendedor va antes del nº de valoraciones.
        for i, line in enumerate(lines):
            if line.lower() in ("ratings", "rating") and i >= 2 and lines[i - 1].replace(",", "").isdigit():
                seller = lines[i - 2]
                break
    if seller:
        seller = LOCATION_RE.sub("", seller).strip(" ,·-") or None
    if seller and len(seller) > 60:
        seller = None

    location = None
    for line in lines:
        if seller:
            line = line.replace(seller, " ")
        m = LOCATION_RE.search(line)
        if m and "$" not in line:
            location = f"{m.group(1).strip()}, {m.group(2)}"
            break

    return Listing(
        code=code,
        url=listing_url(code),
        price=price,
        title=title,
        condition=condition,
        battery=battery_from_text(lines),
        storage=t.get("storage"),
        carrier=t.get("carrier"),
        color=t.get("color"),
        model=t.get("model"),
        seller=seller,
        location=location,
        attrs=t.get("attrs", []),
        raw_text=text[:2000],
    )


# --------------------------------------------------------------------------------------
# JSON (respuestas XHR interceptadas, JSON-LD, __NEXT_DATA__ ...)
# --------------------------------------------------------------------------------------
PRICE_KEYS = ("price", "listing_price", "ask_price", "asking_price", "price_display", "amount", "sale_price")
CODE_KEYS = ("code", "listing_code", "listing_id", "id", "sku", "slug", "url", "@id")


def _first(d: dict[str, Any], keys: Iterable[str]) -> Any:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def _code_of(d: dict[str, Any]) -> str | None:
    for k in CODE_KEYS:
        v = d.get(k)
        if isinstance(v, str):
            m = CODE_RE.search(v)
            if m:
                return m.group(0)
    return None


def _str_of(v: Any) -> str | None:
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return _first(v, ("name", "label", "value", "title", "username", "display_name"))
    return None


def listings_from_json(obj: Any, _depth: int = 0) -> list[Listing]:
    """Recorre cualquier JSON buscando objetos que parezcan anuncios (tienen código + precio)."""
    found: list[Listing] = []
    if _depth > 12:
        return found
    if isinstance(obj, list):
        for item in obj:
            found.extend(listings_from_json(item, _depth + 1))
        return found
    if not isinstance(obj, dict):
        return found

    code = _code_of(obj)
    offers = obj.get("offers") if isinstance(obj.get("offers"), dict) else {}
    raw_price = _first(obj, PRICE_KEYS) or _first(offers, PRICE_KEYS)
    if isinstance(raw_price, dict):
        raw_price = _first(raw_price, ("amount", "value", "display"))
    price = parse_price(raw_price)

    if code and price:
        title = _str_of(obj.get("title")) or _str_of(obj.get("name")) or _str_of(obj.get("headline")) or ""
        t = parse_title(title)
        battery = None
        for k, v in obj.items():
            if "battery" in k.lower():
                b = parse_price(v) if not isinstance(v, bool) else None
                if b and 1 <= b <= 100:
                    battery = int(b)
                    break
        seller = _str_of(obj.get("seller")) or _str_of(obj.get("user"))
        found.append(Listing(
            code=code,
            url=listing_url(code),
            price=price,
            title=title,
            condition=normalize_condition(_str_of(obj.get("condition")) or _str_of(offers.get("itemCondition")))
            or t.get("condition"),
            battery=battery,
            storage=_str_of(obj.get("storage")) or t.get("storage"),
            carrier=_str_of(obj.get("carrier")) or t.get("carrier"),
            color=_str_of(obj.get("color")) or t.get("color"),
            model=_str_of(obj.get("model")) or t.get("model"),
            seller=seller,
            attrs=t.get("attrs", []),
            raw_text=title,
        ))
        # Puede haber sub-anuncios agrupados dentro de este objeto: seguimos bajando.
    for v in obj.values():
        if isinstance(v, (dict, list)):
            found.extend(listings_from_json(v, _depth + 1))
    return found


def merge_listings(primary: list[Listing], secondary: list[Listing]) -> list[Listing]:
    """Une por código. Los campos vacíos de `primary` se completan con `secondary`."""
    by_code: dict[str, Listing] = {}
    order: list[str] = []
    for src in (primary, secondary):
        for l in src:
            cur = by_code.get(l.code)
            if cur is None:
                by_code[l.code] = l
                order.append(l.code)
                continue
            for name in ("price", "title", "condition", "battery", "storage", "carrier",
                         "color", "model", "seller", "location"):
                if getattr(cur, name) in (None, "") and getattr(l, name) not in (None, ""):
                    setattr(cur, name, getattr(l, name))
            if not cur.attrs and l.attrs:
                cur.attrs = l.attrs
            if len(l.raw_text) > len(cur.raw_text) and not cur.raw_text:
                cur.raw_text = l.raw_text
    return [by_code[c] for c in order]


TOTAL_RE = re.compile(r"Showing\s+[\d,]+\s*[-–]\s*([\d,]+)\s+of\s+([\d,]+)", re.IGNORECASE)


def parse_showing(text: str) -> tuple[int, int] | None:
    """'Showing 1-50 of 441' -> (50, 441)."""
    m = TOTAL_RE.search(text or "")
    if not m:
        return None
    return int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
