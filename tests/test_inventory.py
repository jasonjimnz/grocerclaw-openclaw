"""Inventario de casa."""
from __future__ import annotations

import pytest

from grocerclaw.services import inventory as svc


def test_adjust_creates_and_accumulates(conn):
    r = svc.adjust(conn, "arroz", 2.0, unit="kg")
    assert r["quantity"] == 2.0 and r["unit"] == "kg"
    r = svc.adjust(conn, "ARROZ", -0.5)
    assert r["quantity"] == 1.5 and r["unit"] == "kg"


def test_adjust_clamps_at_zero(conn):
    svc.adjust(conn, "leche", 1.0)
    r = svc.adjust(conn, "leche", -5.0)
    assert r["quantity"] == 0.0


def test_expires_on_set_and_preserved(conn):
    svc.adjust(conn, "yogur", 4, expires_on="2026-12-20")
    r = svc.adjust(conn, "yogur", -1)
    assert r["expires_on"] == "2026-12-20"
    assert r["quantity"] == 3.0


def test_list_inventory_sorted(conn):
    svc.adjust(conn, "tomate", 2)
    svc.adjust(conn, "arroz", 1)
    names = [i["product"] for i in svc.list_inventory(conn)]
    assert names == ["arroz", "tomate"]
    assert [i["product"] for i in svc.list_inventory(conn)][0] == "arroz"


def test_set_and_remove(conn):
    r = svc.set_quantity(conn, "pan", 3, unit="ud")
    assert r["quantity"] == 3.0
    assert svc.remove_product(conn, "pan") is True
    assert svc.remove_product(conn, "pan") is False
    with pytest.raises(ValueError):
        svc.adjust(conn, "  ", 1)
