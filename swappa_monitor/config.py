from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # opcional: carga .env si python-dotenv está instalado
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "si", "sí", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _default_chrome_path() -> str:
    """CHROME_PATH explícito; si no, el Chrome del buildpack chrome-for-testing de Heroku si existe."""
    for var in ("CHROME_PATH", "GOOGLE_CHROME_BIN", "CHROME_BIN"):
        if os.environ.get(var):
            return os.environ[var]
    for candidate in ("/app/.chrome-for-testing/chrome-linux64/chrome",):
        if Path(candidate).exists():
            return candidate
    return ""


@dataclass
class Settings:
    telegram_token: str = field(default_factory=lambda: os.environ.get("TELEGRAM_TOKEN", ""))
    # IDs de chat autorizados, separados por coma. Vacío = cualquiera (no recomendado).
    allowed_chat_ids: set[str] = field(default_factory=lambda: {
        c.strip() for c in os.environ.get("ALLOWED_CHAT_IDS", "").split(",") if c.strip()
    })
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", "./data")))
    # PostgreSQL (Heroku lo define al añadir heroku-postgresql). Vacío = SQLite en DATA_DIR.
    database_url: str = field(default_factory=lambda: os.environ.get("DATABASE_URL", ""))
    # Importar en el primer arranque las alertas del bot anterior (tabla `reminders` en la misma base).
    import_legacy: bool = field(default_factory=lambda: _bool("IMPORT_LEGACY_REMINDERS", True))
    # En Heroku (variable DYNO) se reducen los procesos de Chrome: el dyno Basic limita hilos y memoria.
    low_resources: bool = field(default_factory=lambda: _bool("LOW_RESOURCES", bool(os.environ.get("DYNO"))))

    headless: bool = field(default_factory=lambda: _bool("HEADLESS", True))
    # Ruta a un Chrome/Chromium concreto; vacío = el Chromium que instala Playwright.
    chrome_path: str = field(default_factory=_default_chrome_path)
    # "chrome" usa el Google Chrome del sistema (más difícil de detectar como bot).
    browser_channel: str = field(default_factory=lambda: os.environ.get("BROWSER_CHANNEL", ""))
    proxy: str = field(default_factory=lambda: os.environ.get("PROXY_URL", ""))

    min_interval_s: int = field(default_factory=lambda: _int("MIN_INTERVAL_MINUTES", 10) * 60)
    default_interval_s: int = field(default_factory=lambda: _int("DEFAULT_INTERVAL_MINUTES", 30) * 60)
    page_delay_s: tuple[float, float] = (3.0, 7.0)   # pausa aleatoria entre páginas
    tick_s: int = field(default_factory=lambda: _int("SCHEDULER_TICK_SECONDS", 60))
    max_results_per_message: int = 10
    # Tras cuántas revisiones seguidas sin anuncios se avisa de un posible cambio en Swappa.
    empty_alert_after: int = field(default_factory=lambda: _int("EMPTY_ALERT_AFTER", 3))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "swappa_monitor.sqlite3"

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "browser-profile"

    @property
    def debug_dir(self) -> Path:
        return self.data_dir / "debug"

    def is_allowed(self, chat_id: int | str) -> bool:
        return not self.allowed_chat_ids or str(chat_id) in self.allowed_chat_ids
