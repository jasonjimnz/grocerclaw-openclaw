"""Tiendas y precios de referencia."""
from __future__ import annotations

import pytest

from grocerclaw.services import stores as svc


def test_create_store_idempotent_case_insensitive(conn):
    a = svc.create_store(conn, "Mercadona", notes="super")
    b = svc.create_store(conn, "  mercadona ")
    assert a["id"] == b["id"]
    assert a["name"] == "Mercadona"
    assert a["notes"] == "super"
    assert len(svc.list_stores(conn)) == 1


def test_create_store_empty_raises(conn):
    with pytest.raises(ValueError):
        svc.create_store(conn, "   ")


def test_update_store_and_conflict(conn):
    svc.create_store(conn, "Mercadona")
    svc.create_store(conn, "Carrefour")
    updated = svc.update_store(conn, "mercadona", notes="frutería")
    assert updated["notes"] == "frutería"
    renamed = svc.update_store(conn, "mercadona", new_name="Mercadona Centro")
    assert renamed["name"] == "Mercadona Centro"
    with pytest.raises(ValueError):
        svc.update_store(conn, "Mercadona Centro", new_name="Carrefour")
    assert svc.update_store(conn, "noexiste", notes="x") is None


def test_remove_store_cascades_prices(conn):
    svc.set_price(conn, "Mercadona", "arroz", 1.25)
    assert svc.remove_store(conn, "mercadona") is True
    assert svc.list_prices(conn) == []
    assert svc.remove_store(conn, "mercadona") is False


def test_set_price_upsert_and_best(conn):
    svc.set_price(conn, "Mercadona", "Arroz", 1.25)
    svc.set_price(conn, "Carrefour", "arroz", 1.10)
    svc.set_price(conn, "Mercadona", "arroz", 1.15)
    best = svc.best_prices(conn, "arroz")
    assert [b["store"] for b in best] == ["Carrefour", "Mercadona"]
    assert best[0]["price"] == 1.10
    assert svc.get_price(conn, "mercadona", "ARROZ")["price"] == 1.15
    assert svc.get_price(conn, "Carrefour", "tomate") is None
    with pytest.raises(ValueError):
        svc.set_price(conn, "Mercadona", "tomate", -1)


def test_find_store_by_id_and_list_counts(conn):
    s = svc.create_store(conn, "Lidl")
    svc.set_price(conn, "Lidl", "leche", 0.95)
    svc.set_price(conn, "Lidl", "pan", 0.80)
    found = svc.find_store(conn, str(s["id"]))
    assert found["name"] == "Lidl"
    assert found["priced_products"] == 2
    listed = svc.list_stores(conn)
    assert listed[0]["priced_products"] == 2
