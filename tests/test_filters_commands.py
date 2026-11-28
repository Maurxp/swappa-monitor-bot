import pytest

from swappa_monitor.commands import CommandError, name_from_url, parse_interval, parse_watch_args
from swappa_monitor.filters import rejection_reason
from swappa_monitor.models import Filters, Listing

URL = "https://swappa.com/listings/apple-iphone-15-pro"


def L(**kw):
    base = dict(code="LAAA00001", url="u", price=500, title="Good Apple iPhone 15 Pro - Unlocked, 256 GB, Blue, A2848",
                condition="good", battery=92, storage="256GB", carrier="Unlocked", color="Blue")
    base.update(kw)
    return Listing(**base)


def test_filters_basic():
    f = Filters(max_price=550, conditions=["good", "mint"], min_battery=90, storage=["256"], carriers=["unlocked"])
    assert rejection_reason(L(), f) is None
    assert "precio" in rejection_reason(L(price=600), f)
    assert "condición" in rejection_reason(L(condition="fair"), f)
    assert "batería" in rejection_reason(L(battery=85), f)
    assert rejection_reason(L(battery=None), f) == "batería no reportada"       # estricto, como el bot anterior
    assert rejection_reason(L(battery=None), Filters(min_battery=90, battery_unknown_ok=True)) is None
    assert "almacenamiento" in rejection_reason(L(storage="128GB"), f)
    assert "operador" in rejection_reason(L(carrier="Verizon"), f)


def test_keyword_and_seller_filters():
    f = Filters(exclude=["cracked"], include=["unlocked"], exclude_sellers=["BadSeller"])
    assert rejection_reason(L(), f) is None
    assert "cracked" in rejection_reason(L(raw_text="screen cracked"), f)
    assert "vendedor" in rejection_reason(L(seller="badseller"), f)


def test_parse_watch_keyvalue():
    spec = parse_watch_args(f'{URL} max=550 cond=mint,good bat=90 every=45m storage=256,512 carrier=unlocked '
                            f'exclude=cracked,"for parts" name="iPhone barato"', 1800, 600)
    f = spec.filters
    assert f.max_price == 550 and f.conditions == ["mint", "good"] and f.min_battery == 90
    assert f.storage == ["256", "512"] and f.carriers == ["unlocked"] and f.exclude == ["cracked", "for parts"]
    assert spec.interval_s == 45 * 60 and spec.name == "iPhone barato"


def test_parse_watch_legacy_format():
    spec = parse_watch_args(f"{URL} 700 Good 90 2h", 1800, 600)
    assert spec.filters.max_price == 700 and spec.filters.conditions == ["good"]
    assert spec.filters.min_battery == 90 and spec.interval_s == 7200
    assert spec.name == "Apple iPhone 15 Pro"


def test_parse_watch_positional_and_min_interval():
    spec = parse_watch_args(f"{URL} $450 mint 95% 5m", 1800, 600)
    assert spec.filters.max_price == 450 and spec.filters.min_battery == 95
    assert spec.interval_s == 600  # se respeta el mínimo


def test_parse_errors():
    with pytest.raises(CommandError):
        parse_watch_args("https://ebay.com/x max=1", 1800, 600)
    with pytest.raises(CommandError):
        parse_watch_args(f"{URL} cond=broken", 1800, 600)
    with pytest.raises(CommandError):
        parse_watch_args(f"{URL} foo=bar", 1800, 600)


def test_interval_and_name():
    assert parse_interval("1h30m") == 5400 and parse_interval("1d") == 86400 and parse_interval("20") == 1200
    assert name_from_url("https://swappa.com/listings/apple-macbook-air-13-m2") == "Apple MacBook Air 13 M2"


def test_remind_legacy_open_box_and_like_new():
    url = "https://swappa.com/listings/apple-iphone-15"
    # El /help del bot antiguo ofrecía "Open Box"; Swappa hoy solo tiene New/Mint/Good/Fair.
    for text in (f"{url} 700 Open Box 90 2h", f'{url} 700 "Open Box" 90 2h'):
        s = parse_watch_args(text, 1800, 600)
        assert s.filters.conditions == ["new"] and s.filters.min_battery == 90 and s.interval_s == 7200
    assert parse_watch_args(f'{url} "cond=like new,good"', 1800, 600).filters.conditions == ["mint", "good"]


def test_legacy_reminder_id_is_not_a_watch_number():
    from types import SimpleNamespace

    from swappa_monitor.bot import _id_arg
    assert _id_arg(SimpleNamespace(args=["3"])) == 3
    assert _id_arg(SimpleNamespace(args=["#3"])) == 3
    assert _id_arg(SimpleNamespace(args=["reminder_123456789_1700000000"])) is None


def test_send_uses_bot_not_its_user(tmp_path):
    """telegram.Bot.bot es el User del bot: send() debe usar el Bot (o Application.bot)."""
    import asyncio

    from telegram import Bot
    from swappa_monitor.bot import MonitorBot
    from swappa_monitor.config import Settings

    sent = []

    class FakeBot(Bot):
        def __init__(self):
            pass

        @property
        def bot(self):  # como en PTB: el User propio, sin send_message(chat_id=...)
            return object()

        async def send_message(self, **kw):
            sent.append(kw)

    mb = MonitorBot(Settings(data_dir=tmp_path, database_url=""))
    fb = FakeBot()
    asyncio.run(mb.send(fb, 1, "<b>hola</b>"))
    assert [m["chat_id"] for m in sent] == [1]
