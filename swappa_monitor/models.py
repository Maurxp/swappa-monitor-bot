from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Listing:
    """Un anuncio de Swappa normalizado."""

    code: str                       # p. ej. "LABJ77478" (identificador estable)
    url: str
    price: float | None = None
    title: str = ""
    condition: str | None = None    # New / Mint / Good / Fair
    battery: int | None = None      # % de salud de batería, None si no se reporta
    storage: str | None = None      # "256GB"
    carrier: str | None = None      # "Unlocked", "Verizon", ...
    color: str | None = None
    model: str | None = None        # "A2848"
    seller: str | None = None
    location: str | None = None
    attrs: list[str] = field(default_factory=list)  # atributos crudos (útil para laptops, consolas, etc.)
    raw_text: str = ""              # texto completo de la tarjeta (para filtros por palabra clave)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Filters:
    """Criterios de una alerta. Todos son opcionales."""

    max_price: float | None = None
    min_price: float | None = None
    conditions: list[str] = field(default_factory=list)   # ["mint", "good"]; vacío = cualquiera
    min_battery: int = 0
    battery_unknown_ok: bool = False   # heredado: si pides batería y el anuncio no la reporta, se descarta
    storage: list[str] = field(default_factory=list)      # ["256gb", "512gb"]
    carriers: list[str] = field(default_factory=list)     # ["unlocked"]
    colors: list[str] = field(default_factory=list)
    include: list[str] = field(default_factory=list)      # todas estas palabras deben aparecer
    exclude: list[str] = field(default_factory=list)      # ninguna de estas puede aparecer
    exclude_sellers: list[str] = field(default_factory=list)
    pages: int = 0                    # 0 = automático (ver scraper.fetch_plan); 1-10 = fijo
    price_drops: bool = True          # avisar también si un anuncio ya visto baja de precio

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Filters":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class Watch:
    id: int
    chat_id: str
    url: str
    name: str
    filters: Filters
    interval_s: int
    paused: bool = False
    last_checked: int = 0
    fail_count: int = 0
    empty_count: int = 0
    health_alerted: bool = False


@dataclass
class ScrapeResult:
    listings: list[Listing]
    pages_loaded: int
    total_reported: int | None = None   # "Showing 1-50 of 441" -> 441
    page_title: str = ""
    blocked: bool = False
