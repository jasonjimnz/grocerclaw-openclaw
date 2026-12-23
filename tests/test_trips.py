"""Viajes de compra: finish_trip = cart → gasto + inventario."""
from __future__ import annotations

from grocerclaw.services import cart as cart_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import stores as store_svc
from grocerclaw.services import trips as svc


def test_finish_trip_empty_cart(conn):
    res = svc.finish_trip(conn)
    assert res["status"] == "empty"
    assert res["trip"] is None
    assert svc.list_trips(conn) == []


def test_finish_trip_updates_inventory_expense_and_clears_cart(conn):
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg", price=1.6, store="Mercadona")
    cart_svc.add_item(conn, "arroz", quantity=1, unit="kg", price=1.15, store="Mercadona")
    res = svc.finish_trip(conn, store="Mercadona")
    assert res["status"] == "ok"
    assert res["trip"]["store"] == "Mercadona"
    assert res["trip"]["total"] == 4.35
    assert res["items_count"] == 2
    # cart vacío
    assert cart_svc.list_items(conn) == []
    # inventario actualizado
    inv = {i["product"]: i for i in inv_svc.list_inventory(conn)}
    assert inv["tomate"]["quantity"] == 2.0 and inv["tomate"]["unit"] == "kg"
    assert inv["arroz"]["quantity"] == 1.0
    # gasto registrado
    assert res["expense"]["amount"] == 4.35
    assert res["expense"]["source"] == "cart"
    assert res["expense"]["store"] == "Mercadona"
    assert res["expense"]["category"] == "alimentacion"
    assert exp_svc.list_expenses(conn)[0]["id"] == res["expense"]["id"]


def test_finish_trip_infers_most_frequent_store(conn):
    cart_svc.add_item(conn, "leche", quantity=2, price=0.95, store="Lidl")
    cart_svc.add_item(conn, "pan", quantity=1, price=0.80, store="Lidl")
    cart_svc.add_item(conn, "huevos", quantity=1, price=1.90, store="Carrefour")
    res = svc.finish_trip(conn)
    assert res["trip"]["store"] == "Lidl"
    assert res["trip"]["total"] == 4.60


def test_finish_trip_creates_unknown_store_and_items_without_price(conn):
    cart_svc.add_item(conn, "manzanas", quantity=3, unit="kg")
    res = svc.finish_trip(conn, store="Frutería Paco", category="fruta")
    assert store_svc.find_store(conn, "Frutería Paco") is not None
    assert res["trip"]["total"] == 0.0
    assert res["expense"] is None  # sin precio no se registra gasto de 0 €
    assert exp_svc.list_expenses(conn) == []
    detail = svc.get_trip(conn, res["trip"]["id"])
    assert detail["items"][0]["product"] == "manzanas"
    assert detail["items"][0]["quantity"] == 3.0


def test_list_and_get_trip(conn):
    cart_svc.add_item(conn, "arroz", quantity=1, price=1.0)
    res = svc.finish_trip(conn, store="Mercadona")
    trips = svc.list_trips(conn)
    assert trips[0]["items_count"] == 1
    assert trips[0]["total"] == 1.0
    detail = svc.get_trip(conn, res["trip"]["id"])
    assert detail["store"] == "Mercadona"
    assert svc.get_trip(conn, 9999) is None
