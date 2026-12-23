"""Lista de compra (cart)."""
from __future__ import annotations

import pytest

from grocerclaw.services import cart as svc


def test_add_item_and_accumulate(conn):
    a = svc.add_item(conn, "tomate", quantity=2, unit="kg", price=1.6, store="Mercadona")
    assert a["quantity"] == 2.0 and a["price"] == 1.6 and a["store"] == "Mercadona"
    assert a["line_total"] == 3.2
    b = svc.add_item(conn, "Tomate", quantity=1)
    assert b["id"] == a["id"]
    assert b["quantity"] == 3.0
    assert b["price"] == 1.6
    assert b["unit"] == "kg"


def test_add_item_updates_optional_fields(conn):
    svc.add_item(conn, "arroz", quantity=1, price=1.0)
    b = svc.add_item(conn, "arroz", quantity=1, price=1.3, purpose="cena", store="Lidl")
    assert b["quantity"] == 2.0
    assert b["price"] == 1.3
    assert b["purpose"] == "cena"
    assert b["store"] == "Lidl"


def test_add_item_validation(conn):
    with pytest.raises(ValueError):
        svc.add_item(conn, "  ", 1)
    with pytest.raises(ValueError):
        svc.add_item(conn, "pan", quantity=0)
    with pytest.raises(ValueError):
        svc.add_item(conn, "pan", quantity=1, price=-2)


def test_list_total_and_clear(conn):
    svc.add_item(conn, "tomate", quantity=2, unit="kg", price=1.6)
    svc.add_item(conn, "arroz", quantity=1, price=1.15)
    items = svc.list_items(conn)
    assert [i["product"] for i in items] == ["tomate", "arroz"]
    assert svc.cart_total(items) == 4.35
    assert svc.clear(conn) == 2
    assert svc.list_items(conn) == []
    assert svc.cart_total(svc.list_items(conn)) == 0.0


def test_item_without_price_totals_zero(conn):
    it = svc.add_item(conn, "leche")
    assert it["price"] is None
    assert it["line_total"] == 0.0
    assert it["unit"] == "ud"
