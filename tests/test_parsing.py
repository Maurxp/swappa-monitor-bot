from swappa_monitor.parsing import (battery_from_text, listing_from_card, listings_from_json, merge_listings,
                                    parse_price, parse_showing, parse_title, price_from_text)


def test_parse_title_swappa_format():
    t = parse_title("Good Apple iPhone 15 Pro - Boost, Blue, 256 GB, A2848")
    assert t["condition"] == "good"
    assert t["carrier"] == "Boost"
    assert t["color"] == "Blue"
    assert t["storage"] == "256GB"
    assert t["model"] == "A2848"


def test_parse_title_other_order_and_samsung_model():
    t = parse_title("Mint Samsung Galaxy S22 Ultra - Unlocked, 128 GB, Phantom Black, SM-S908U")
    assert (t["carrier"], t["storage"], t["color"], t["model"]) == ("Unlocked", "128GB", "Phantom Black", "SM-S908U")


def test_prices():
    assert parse_price("$1,049.99") == 1049.99
    assert parse_price("512.00") == 512.0
    assert parse_price(0) is None
    # Ignora precio de envío / ahorro y toma el menor (precio actual frente al tachado)
    assert price_from_text(["$520", "$455", "Free shipping · Save $65", "Shipping $12"]) == 455


def test_battery_ignores_feedback_percent():
    assert battery_from_text(["99% positive feedback", "86%"]) == 86
    assert battery_from_text(["97% battery health"]) == 97
    assert battery_from_text(["Battery: 88%"]) == 88
    assert battery_from_text(["--%"]) is None


def test_listing_from_card_with_parts_only():
    card = {"code": "LAAA11111", "href": "/listing/view/LAAA11111", "text": "$310\nGoodUnlocked128 GB91%",
            "parts": ["$310", "Good", "Unlocked", "128 GB", "Midnight", "91%", "phonedeals"],
            "itemprops": {"price": "$310", "itemCondition": "https://schema.org/UsedCondition"}}
    l = listing_from_card(card)
    assert l and l.price == 310 and l.condition == "good" and l.battery == 91
    assert l.storage == "128GB" and l.carrier == "Unlocked"
    assert l.url == "https://swappa.com/listing/view/LAAA11111"


def test_listing_from_card_current_swappa_layout():
    # Texto real de una tarjeta de swappa.com (noviembre 2026): "Fair condition" y campos etiquetados.
    text = ("1 LAMK73391\n$402\n 3\nFair condition\n \nBattery Health:\n89%\n \nStorage:\n128GB\n \n"
            "Color:\nBlue\n T-Mobile\nA2848\nInvincible Inc\n 28\nRatings\nBeatty, NV\n Verified")
    l = listing_from_card({"code": "LAMK73391", "text": text, "parts": text.splitlines()})
    assert l and l.price == 402 and l.condition == "fair" and l.battery == 89
    assert (l.storage, l.carrier, l.color) == ("128GB", "T-Mobile", "Blue")
    assert l.seller == "Invincible Inc" and l.location == "Beatty, NV"
    # Batería sin dato ("--%") se queda en None
    l2 = listing_from_card({"code": "LYLR68139", "text": text.replace("89%", "--%").replace("Fair", "Good")})
    assert l2.condition == "good" and l2.battery is None


def test_json_walker_and_merge():
    data = {"props": {"listings": [
        {"code": "LABC12345", "price": 499, "title": "Mint Google Pixel 8 - Unlocked, 128 GB, Obsidian",
         "battery_health": 95, "seller": {"username": "pixelguy"}},
        {"code": "LABC12346", "price": {"amount": "450.00"}, "condition": "Good"},
    ]}}
    found = listings_from_json(data)
    assert {l.code for l in found} == {"LABC12345", "LABC12346"}
    a = next(l for l in found if l.code == "LABC12345")
    assert a.battery == 95 and a.seller == "pixelguy" and a.condition == "mint"
    dom = [listing_from_card({"code": "LABC12345", "text": "Mint Google Pixel 8 - Unlocked, 128 GB, Obsidian"})]
    merged = merge_listings(dom, found)
    assert merged[0].price == 499 and len(merged) == 2


def test_showing():
    assert parse_showing("Showing 1-50 of 441") == (50, 441)
    assert parse_showing("Showing 401 – 441 of 441") == (441, 441)
