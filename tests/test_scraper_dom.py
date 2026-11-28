"""Prueba la extracción real en un navegador sobre HTML de ejemplo (no toca swappa.com)."""
import asyncio
import os
import shutil
from pathlib import Path

import pytest

from swappa_monitor.config import Settings
from swappa_monitor.scraper import SwappaScraper

FIX = Path(__file__).parent / "fixtures"
CHROME = os.environ.get("CHROME_PATH") or shutil.which("google-chrome") or shutil.which("chromium")

pytestmark = pytest.mark.skipif(not CHROME, reason="no hay Chrome/Chromium disponible")


def scrape(tmp_path, name):
    s = Settings(data_dir=tmp_path, chrome_path=CHROME, headless=True)

    async def go():
        async with SwappaScraper(s) as sc:
            return await sc.fetch((FIX / name).as_uri(), max_pages=1)

    return asyncio.run(go())


def test_cards_layout(tmp_path):
    res = scrape(tmp_path, "cards_layout.html")
    by = {l.code: l for l in res.listings}
    # nav/footer ignorados; grupo expandido (2 sub-anuncios)
    assert set(by) == {"LAAY80202", "LABG11053", "LABJ77478", "LABJ34625", "LABJ34626", "LYAW86263"}
    assert res.total_reported == 6

    a = by["LAAY80202"]          # sin precio en el DOM -> viene del JSON-LD
    assert a.price == 512 and a.condition == "good" and a.battery is None
    assert (a.storage, a.carrier, a.color) == ("256GB", "Boost", "Blue")
    assert a.seller == "SmartphonesPLUS" and a.location == "Cedar Rapids, IA"

    b = by["LABG11053"]
    assert b.price == 389 and b.battery == 86 and b.condition == "fair" and b.seller == "Stephen P."

    g = by["LABJ77478"]          # tarjeta grupo: precio actual (no el tachado), batería etiquetada
    assert g.price == 455 and g.battery == 97 and g.seller == "Sellworld"

    assert by["LABJ34626"].condition == "mint" and by["LABJ34626"].price == 499 and by["LABJ34626"].battery == 100
    assert by["LYAW86263"].price == 1049.99 and by["LYAW86263"].carrier == "Unlocked"


def test_legacy_layout(tmp_path):
    res = scrape(tmp_path, "legacy_layout.html")
    by = {l.code: l for l in res.listings}
    assert set(by) == {"LAAA11111", "LAAA22222"}
    a = by["LAAA11111"]
    assert (a.price, a.condition, a.battery, a.storage, a.carrier) == (310, "good", 91, "128GB", "Unlocked")
    assert a.seller == "phonedeals"
    b = by["LAAA22222"]
    assert (b.price, b.condition, b.battery, b.storage, b.carrier) == (355, "mint", None, "256GB", "T-Mobile")
