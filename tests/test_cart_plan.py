"""T33: cart plan multi-tienda, comparación con deltas y trip create --plan."""
from __future__ import annotations

import pytest

from grocerclaw.services import cart as cart_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import stores as store_svc
from grocerclaw.services import trips as trip_svc


def _prices(conn):
    # Orden de creación = orden de guardado (id ascendente) para desempates
    store_svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    store_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    store_svc.set_price(conn, "Ahorramas", "tomate", 1.50, unit="kg")
    store_svc.set_price(conn, "Alcampo", "leche", 0.95, unit="ud")
    store_svc.set_price(conn, "Ahorramas", "leche", 0.95, unit="ud")
    store_svc.set_price(conn, "Lidl", "pan", 0.90, unit="ud")


# --- cart plan -------------------------------------------------------------

def test_plan_empty_cart(conn):
    out = cart_svc.plan(conn)
    assert out["count"] == 0 and out["items"] == [] and out["by_store"] == []
    assert out["total"] == 0.0 and out["forced_store"] is None
    assert out["unpriced_count"] == 0 and out["unassigned_count"] == 0


def test_plan_best_store_price_and_tie_saved_first(conn):
    _prices(conn)
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")
    out = cart_svc.plan(conn)
    assert out["count"] == 1 and out["forced_store"] is None
    it = out["items"][0]
    # empate 1,50 Alcampo (guardada antes) vs Ahorramas → gana Alcampo
    assert it["best_store"] == "Alcampo"
    assert it["best"]["store"] == "Alcampo"
    assert it["best"]["unit_price"] == 1.5
    assert it["planned_unit_price"] == 1.5
    assert it["line_total"] == 3.0
    assert it["reason"] is None and it["unit_mismatch"] is False
    others = {p["store"]: p for p in it["other_prices"]}
    assert set(others) == {"Mercadona", "Ahorramas"}
    assert others["Mercadona"]["unit_price"] == 1.9
    assert others["Mercadona"]["delta_vs_best"] == 0.4
    assert others["Mercadona"]["delta_pct_vs_best"] == 26.67
    assert others["Ahorramas"]["unit_price"] == 1.5
    assert others["Ahorramas"]["delta_vs_best"] == 0.0
    assert out["by_store"] == [{
        "store": "Alcampo", "store_id": it["best"]["store_id"],
        "items_count": 1, "subtotal": 3.0, "items": ["tomate"]}]
    assert out["total"] == 3.0
    assert out["unpriced_count"] == 0 and out["unassigned_count"] == 0


def test_plan_item_without_price_is_null_with_reason(conn):
    _prices(conn)
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")
    cart_svc.add_item(conn, "misterio", quantity=1, unit="ud")
    out = cart_svc.plan(conn)
    by_name = {i["product"]: i for i in out["items"]}
    un = by_name["misterio"]
    assert un["best_store"] is None and un["best"] is None
    assert un["other_prices"] == []
    assert un["reason"] == "sin precio"
    assert un["planned_unit_price"] is None and un["line_total"] is None
    assert out["unpriced_count"] == 1 and out["unassigned_count"] == 1
    assert out["total"] == 3.0  # solo lo que tiene precio conocido
    assert [g["store"] for g in out["by_store"]] == ["Alcampo"]


def test_plan_unit_conversion_and_mismatch(conn):
    store_svc.set_price(conn, "Carrefour", "aceite", 3.20, unit="l")
    store_svc.set_price(conn, "Mercadona", "aceite", 1.90, unit="ml", size=500)  # 3,80 €/l
    cart_svc.add_item(conn, "aceite", quantity=500, unit="ml")
    out = cart_svc.plan(conn)
    it = out["items"][0]
    assert it["canonical_unit"] == "l"
    assert it["best_store"] == "Carrefour"
    assert it["planned_unit_price"] == 3.2
    assert it["line_total"] == 1.6  # 0,5 l × 3,20 €/l
    others = {p["store"]: p for p in it["other_prices"]}
    assert others["Mercadona"]["unit_price"] == 3.8
    assert others["Mercadona"]["delta_vs_best"] == 0.6
    assert others["Mercadona"]["delta_pct_vs_best"] == 18.75
    # item en ud sin precio en ud (solo hay kg) → no compara, unidad incompatible
    store_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    cart_svc.add_item(conn, "tomate", quantity=2, unit="ud")
    out2 = cart_svc.plan(conn)
    tom = next(i for i in out2["items"] if i["product"] == "tomate")
    assert tom["best_store"] is None and tom["best"] is None
    assert tom["unit_mismatch"] is True
    assert "sin precio en unidad ud" in tom["reason"]
    assert "kg" in tom["reason"]
    # gramos → kg: 500 g a 1,50 €/kg = 0,75 €
    cart_svc.clear(conn)
    cart_svc.add_item(conn, "tomate", quantity=500, unit="g")
    out3 = cart_svc.plan(conn)
    t3 = out3["items"][0]
    assert t3["best_store"] == "Alcampo" and t3["canonical_unit"] == "kg"
    assert t3["line_total"] == 0.75


def test_plan_by_store_subtotals_and_total(conn):
    _prices(conn)
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")   # Alcampo 3,00
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")    # empate → Alcampo 1,90
    cart_svc.add_item(conn, "pan", quantity=1, unit="ud")      # Lidl 0,90
    out = cart_svc.plan(conn)
    by = {g["store"]: g for g in out["by_store"]}
    assert by["Alcampo"]["items_count"] == 2
    assert by["Alcampo"]["subtotal"] == 4.9
    assert by["Lidl"]["items_count"] == 1
    assert by["Lidl"]["subtotal"] == 0.9
    assert out["total"] == 5.8
    assert round(sum(g["subtotal"] for g in out["by_store"]), 2) == out["total"]
    # determinista
    assert cart_svc.plan(conn) == out


def test_plan_forced_store(conn):
    _prices(conn)
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")
    # fuerzo Ahorramas: tomate 1,50 (aunque Alcampo sea la primera guardada)
    out = cart_svc.plan(conn, store="Ahorramas")
    assert out["forced_store"] == "Ahorramas"
    for it in out["items"]:
        assert it["best_store"] == "Ahorramas"
    tom = next(i for i in out["items"] if i["product"] == "tomate")
    assert tom["line_total"] == 3.0
    other_tom = {p["store"]: p for p in tom["other_prices"]}
    assert "Alcampo" in other_tom and "Mercadona" in other_tom
    assert out["by_store"][0]["store"] == "Ahorramas"
    assert out["by_store"][0]["items_count"] == 2
    assert out["by_store"][0]["subtotal"] == 4.9
    # fuerzo Lidl (sin precios): todas a Lidl con reason, subtotal 0
    out2 = cart_svc.plan(conn, store="Lidl")
    assert out2["forced_store"] == "Lidl"
    assert all(i["best_store"] == "Lidl" and i["best"] is None for i in out2["items"])
    assert all(i["reason"] == "sin precio en Lidl" for i in out2["items"])
    assert out2["by_store"] == [{
        "store": "Lidl", "store_id": next(i["best_store_id"] for i in out2["items"]),
        "items_count": 2, "subtotal": 0.0, "items": ["tomate", "leche"]}]
    assert out2["total"] == 0.0 and out2["unassigned_count"] == 0
    assert out2["unpriced_count"] == 2
    with pytest.raises(ValueError):
        cart_svc.plan(conn, store="NoExiste")


# --- price compare: deltas vs mejor y vs anterior F4 ----------------------

def test_price_compare_deltas_and_previous_history(conn):
    _prices(conn)
    # historial Mercadona 1,60 → 1,90 (el actual queda en 1,90)
    store_svc.set_price(conn, "Mercadona", "tomate", 1.60, unit="kg")
    store_svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    out = store_svc.compare_prices(conn, "tomate")
    assert out["unit"] == "kg" and out["unit_mismatch"] is False
    g = out["groups"][0]
    assert g["best"]["store"] == "Alcampo"  # empate resuelto por tienda guardada antes
    prices = {p["store"]: p for p in g["prices"]}
    assert prices["Alcampo"]["best"] is True
    assert prices["Alcampo"]["delta_vs_best"] == 0.0
    assert prices["Alcampo"]["delta_pct_vs_best"] == 0.0
    assert prices["Ahorramas"]["best"] is False
    assert prices["Ahorramas"]["delta_vs_best"] == 0.0
    assert prices["Ahorramas"]["delta_pct_vs_best"] == 0.0
    m = prices["Mercadona"]
    assert m["unit_price"] == 1.90
    assert m["delta_vs_best"] == 0.4
    assert m["delta_pct_vs_best"] == 26.67
    # historial Mercadona: 1,60 → 1,90
    assert m["previous_price"] == 1.6
    assert m["previous_unit_price"] == 1.6
    assert m["delta_vs_previous"] == 0.3
    assert m["delta_pct_vs_previous"] == 18.75
    # sin historial → null
    assert prices["Ahorramas"]["previous_price"] is None
    assert prices["Ahorramas"]["delta_pct_vs_previous"] is None


# --- trip create --from cart [--plan] -------------------------------------

def test_trip_create_from_cart_plan_one_trip_per_store(conn):
    store_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    store_svc.set_price(conn, "Ahorramas", "leche", 0.95, unit="ud")
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")
    cart_svc.add_item(conn, "misterio", quantity=1, unit="ud")
    out = trip_svc.create_trips(conn, plan=True)
    assert out["status"] == "ok" and out["plan"] is True
    assert out["trips_count"] == 3 and out["items_count"] == 3
    by_store = {t["store"]: t for t in out["trips"]}
    assert set(by_store) == {"Alcampo", "Ahorramas", None}
    alc = by_store["Alcampo"]
    assert alc["total"] == 3.0 and alc["items_count"] == 1
    assert alc["items"][0]["product"] == "tomate"
    assert alc["items"][0]["price"] == 1.5 and alc["items"][0]["quantity"] == 2.0
    assert alc["expense"]["amount"] == 3.0 and alc["expense"]["store"] == "Alcampo"
    aho = by_store["Ahorramas"]
    assert aho["total"] == 1.9 and aho["items"][0]["product"] == "leche"
    assert aho["expense"]["amount"] == 1.9 and aho["expense"]["store"] == "Ahorramas"
    assert by_store[None]["total"] == 0.0
    assert by_store[None]["expense"] is None
    assert by_store[None]["items"][0]["product"] == "misterio"
    # inventario actualizado y carrito vacío
    inv = {i["product"]: i for i in inv_svc.list_inventory(conn)}
    assert inv["tomate"]["quantity"] == 2.0
    assert inv["leche"]["quantity"] == 2.0
    assert inv["misterio"]["quantity"] == 1.0
    assert cart_svc.list_items(conn) == []
    # gastos: solo viajes con total > 0
    exp = exp_svc.list_expenses(conn)
    assert len(exp) == len(out["expenses"]) == 2
    assert sum(e["amount"] for e in exp) == out["total"]
    assert all(e["source"] == "cart" for e in exp)
    assert len(trip_svc.list_trips(conn)) == out["trips_count"]


def test_trip_create_plan_separates_stores_and_items_prices(conn):
    # Precios disjuntos: tomate solo Alcampo; leche solo Ahorramas
    store_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    store_svc.set_price(conn, "Ahorramas", "leche", 0.95, unit="ud")
    store_svc.set_price(conn, "Lidl", "pan", 0.90, unit="ud")
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")
    cart_svc.add_item(conn, "pan", quantity=1, unit="ud")
    out = trip_svc.create_trips(conn, plan=True)
    assert out["status"] == "ok" and out["trips_count"] == 3
    by_store = {t["store"]: t for t in out["trips"]}
    assert set(by_store) == {"Alcampo", "Ahorramas", "Lidl"}
    assert by_store["Alcampo"]["total"] == 3.0
    assert by_store["Ahorramas"]["total"] == 1.9
    assert by_store["Lidl"]["total"] == 0.9
    assert out["total"] == 5.8
    for store, trip in by_store.items():
        assert trip["items_count"] == 1
        assert trip["expense"]["store"] == store
        assert trip["expense"]["amount"] == trip["total"]
        assert trip["items"][0]["product"] in {"tomate", "leche", "pan"}
    detail = trip_svc.get_trip(conn, by_store["Ahorramas"]["id"])
    assert detail["store"] == "Ahorramas"
    assert detail["items"][0]["product"] == "leche"
    assert detail["items"][0]["price"] == 0.95
    assert cart_svc.list_items(conn) == []


def test_trip_create_plan_forced_store(conn):
    store_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    store_svc.set_price(conn, "Lidl", "leche", 0.95, unit="ud")
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")
    out = trip_svc.create_trips(conn, plan=True, store="Lidl")
    assert out["forced_store"] == "Lidl"
    assert out["trips_count"] == 1
    trip = out["trips"][0]
    assert trip["store"] == "Lidl"
    # leche 1,90 en Lidl; tomate sin precio en Lidl (0 €)
    assert trip["items_count"] == 2
    assert trip["total"] == 1.9
    assert trip["expense"]["amount"] == 1.9
    assert cart_svc.list_items(conn) == []


def test_trip_create_without_plan_matches_finish(conn):
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg", price=1.6, store="Mercadona")
    out = trip_svc.create_trips(conn, plan=False)
    assert out["status"] == "ok" and out["plan"] is False
    assert out["trips_count"] == 1
    assert out["trips"][0]["store"] == "Mercadona"
    assert out["trips"][0]["total"] == 3.2
    assert out["expense"]["amount"] == 3.2
    assert cart_svc.list_items(conn) == []
    empty = trip_svc.create_trips(conn, plan=True)
    assert empty["status"] == "empty" and empty["trips"] == []


# --- CLI -------------------------------------------------------------------

def test_cli_cart_plan_and_trip_create(cli, conn):
    _prices(conn)
    cli("cart", "add", "tomate", "--qty", "2", "--unit", "kg")
    cli("cart", "add", "misterio", "--qty", "1")
    code, out = cli("cart", "plan")
    assert code == 0 and out["count"] == 2
    by_name = {i["product"]: i for i in out["items"]}
    assert by_name["tomate"]["best_store"] == "Alcampo"
    assert by_name["misterio"]["best_store"] is None
    assert by_name["misterio"]["reason"] == "sin precio"
    assert out["by_store"][0]["store"] == "Alcampo"
    assert out["total"] == 3.0
    code, out = cli("cart", "plan", "--store", "Lidl")
    assert code == 0 and out["forced_store"] == "Lidl"
    assert all(i["best_store"] == "Lidl" for i in out["items"])
    # trip create --from cart --plan
    code, out = cli("trip", "create", "--from", "cart", "--plan")
    assert code == 0 and out["plan"] is True
    assert {t["store"] for t in out["trips"]} == {"Alcampo", None}
    assert out["items_count"] == 2
    code, lst = cli("cart", "list")
    assert code == 0 and lst["count"] == 0
