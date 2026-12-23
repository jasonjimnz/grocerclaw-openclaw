"""F4: historial de precios (price_history), Δ % y alerta price_change."""
from __future__ import annotations

import pytest

from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import stores as svc
from grocerclaw.services import settings as settings_svc


# --- historial -------------------------------------------------------------

def test_set_price_inserts_history_and_keeps_current(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.60)
    svc.set_price(conn, "Mercadona", "tomate", 1.90)
    hist = svc.price_history(conn, "tomate")
    assert hist["count"] == 2 and hist["product"] == "tomate"
    latest, first = hist["history"]
    assert latest["price"] == 1.90 and latest["previous_price"] == 1.60
    assert latest["delta"] == 0.30 and latest["delta_pct"] == 18.75
    assert first["price"] == 1.60 and first["previous_price"] is None
    assert first["delta"] is None and first["delta_pct"] is None
    assert latest["store"] == "Mercadona" and latest["at"]
    # el precio actual sigue en prices
    assert svc.get_price(conn, "Mercadona", "tomate")["price"] == 1.90
    assert svc.list_prices(conn, "tomate")[0]["price"] == 1.90


def test_history_delta_is_per_store(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.60)
    svc.set_price(conn, "Lidl", "tomate", 1.50)
    svc.set_price(conn, "Mercadona", "tomate", 1.76)  # +10 % vs 1,60 (no vs Lidl)
    hist = svc.price_history(conn, "tomate")
    assert hist["count"] == 3
    latest = hist["history"][0]
    assert latest["store"] == "Mercadona" and latest["previous_price"] == 1.60
    assert latest["delta_pct"] == 10.0
    lidl = next(h for h in hist["history"] if h["store"] == "Lidl")
    assert lidl["previous_price"] is None and lidl["delta_pct"] is None


def test_history_limit_and_store_filter(conn):
    for p in (1.00, 1.10, 1.21, 1.331):
        svc.set_price(conn, "Mercadona", "arroz", p)
    svc.set_price(conn, "Lidl", "arroz", 1.05)
    all_h = svc.price_history(conn, "arroz", limit=3)
    assert all_h["count"] == 3
    assert [h["price"] for h in all_h["history"]] == [1.05, 1.33, 1.21]
    only_lidl = svc.price_history(conn, "arroz", store="lidl")
    assert only_lidl["count"] == 1 and only_lidl["history"][0]["price"] == 1.05
    assert only_lidl["store"] == "lidl"
    assert svc.price_history(conn, "arroz", store="NoExiste")["count"] == 0


def test_history_case_insensitive_and_validation(conn):
    svc.set_price(conn, "Mercadona", "Tomate", 1.60)
    assert svc.price_history(conn, "TOMATE")["count"] == 1
    with pytest.raises(ValueError):
        svc.price_history(conn, "  ")


def test_remove_store_cascades_history(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.60)
    svc.set_price(conn, "Mercadona", "tomate", 1.90)
    assert svc.remove_store(conn, "Mercadona") is True
    assert svc.price_history(conn, "tomate")["count"] == 0
    assert svc.price_changes(conn, 0) == []


def test_price_changes_and_direction(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.60)
    svc.set_price(conn, "Mercadona", "tomate", 1.90)   # +18.75 %
    svc.set_price(conn, "Lidl", "leche", 1.00)
    svc.set_price(conn, "Lidl", "leche", 0.85)         # -15 %
    svc.set_price(conn, "Lidl", "pan", 0.90)
    svc.set_price(conn, "Lidl", "pan", 0.91)           # +1.11 % (bajo umbral)
    changes = svc.price_changes(conn, min_pct=10)
    assert [(c["product"], c["store"], c["change_pct"], c["direction"]) for c in changes] == [
        ("tomate", "Mercadona", 18.75, "up"),
        ("leche", "Lidl", -15.0, "down"),
    ]
    assert svc.price_changes(conn, min_pct=5)[0]["product"] == "tomate"


# --- alerta price_change ---------------------------------------------------

def test_alert_price_change_only_frequent_products(conn):
    from grocerclaw.services import inventory as inv_svc
    inv_svc.set_quantity(conn, "tomate", 2, unit="kg")
    # tomate es frecuente (inventario): sube 18,75 % → alerta
    svc.set_price(conn, "Mercadona", "tomate", 1.60)
    svc.set_price(conn, "Mercadona", "tomate", 1.90)
    # producto NO frecuente (ni inventario ni carrito) → sin alerta
    svc.set_price(conn, "Mercadona", "caviar", 100.0)
    svc.set_price(conn, "Mercadona", "caviar", 200.0)
    rec = alerts_svc.price_change(conn)
    assert len(rec) == 1
    a = rec[0]
    assert a["type"] == "price_change" and a["severity"] == "warning"
    assert a["product"] == "tomate" and a["store"] == "Mercadona"
    assert a["previous_price"] == 1.60 and a["price"] == 1.90
    assert a["change_pct"] == 18.75 and a["direction"] == "up"
    assert "tomate" in a["message"] and "subió" in a["message"] and "18.75%" in a["message"]


def test_alert_price_change_cart_products_and_drop(conn):
    from grocerclaw.services import cart as cart_svc
    cart_svc.add_item(conn, "leche", quantity=1)
    svc.set_price(conn, "Lidl", "leche", 1.00)
    svc.set_price(conn, "Lidl", "leche", 0.85)  # -15 %
    rec = alerts_svc.price_change(conn)
    assert len(rec) == 1
    assert rec[0]["severity"] == "info" and rec[0]["direction"] == "down"
    assert "bajó" in rec[0]["message"] and "15.0%" in rec[0]["message"]


def test_alert_price_change_threshold_default_and_setting(conn):
    from grocerclaw.services import inventory as inv_svc
    inv_svc.set_quantity(conn, "arroz", 1)
    svc.set_price(conn, "Mercadona", "arroz", 1.00)
    svc.set_price(conn, "Mercadona", "arroz", 1.05)  # +5 % < 10 %
    assert alerts_svc.price_change(conn) == []
    svc.set_price(conn, "Mercadona", "arroz", 1.10)  # +4,76 % < 10 %
    assert alerts_svc.price_change(conn) == []
    svc.set_price(conn, "Mercadona", "arroz", 2.00)  # +81,8 % → dispara
    assert alerts_svc.price_change(conn)[0]["direction"] == "up"
    svc.set_price(conn, "Mercadona", "arroz", 2.20)  # umbral exacto 10 % → dispara
    rec = alerts_svc.price_change(conn)
    assert len(rec) == 1 and rec[0]["change_pct"] == 10.0
    # configurable por setting
    settings_svc.set_setting(conn, "price_alert_pct", "3")
    rec = alerts_svc.price_change(conn)
    assert len(rec) == 1 and abs(rec[0]["change_pct"]) >= 3
    settings_svc.set_setting(conn, "price_alert_pct", "20")
    assert alerts_svc.price_change(conn) == []


def test_alerts_aggregate_includes_price_change(conn):
    from grocerclaw.services import inventory as inv_svc
    inv_svc.set_quantity(conn, "tomate", 2, unit="kg")
    svc.set_price(conn, "Mercadona", "tomate", 1.60)
    svc.set_price(conn, "Mercadona", "tomate", 1.90)
    res = alerts_svc.alerts(conn, on="2026-12-17")
    assert res["counts"]["price_change"] == 1
    types = [a["type"] for a in res["alerts"]]
    assert "price_change" in types
    pc = next(a for a in res["alerts"] if a["type"] == "price_change")
    assert pc["product"] == "tomate"


def test_alert_price_change_uses_latest_change_only(conn):
    from grocerclaw.services import inventory as inv_svc
    inv_svc.set_quantity(conn, "tomate", 2, unit="kg")
    svc.set_price(conn, "Mercadona", "tomate", 1.00)
    svc.set_price(conn, "Mercadona", "tomate", 1.20)  # +20 %
    svc.set_price(conn, "Mercadona", "tomate", 1.21)  # +0.83 % (último cambio pequeño)
    assert alerts_svc.price_change(conn) == []
