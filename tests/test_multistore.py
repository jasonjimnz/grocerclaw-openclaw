"""T60 (ola 8): multi-tienda SIN geolocalización — plan por tienda y orden manual."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from grocerclaw.services import cart as cart_svc
from grocerclaw.services import flyers as flyers_svc
from grocerclaw.services import stores as store_svc
from grocerclaw.services import trips as trips_svc

NOTE = flyers_svc.FLYER_NOTE
FORBIDDEN_KEYS = {
    "lat", "lng", "lon", "latitud", "longitud", "latitude", "longitude",
    "coord", "coords", "coordinates", "coordenadas", "gps",
    "address", "addresses", "direccion", "direcciones", "ubicacion",
    "ubicaciones", "location", "locations",
    "distance", "distances", "distancia", "distancias",
    "duration", "duracion", "travel_time", "tiempo", "eta",
    "tracking", "visit_time", "route_time", "geolocation",
    "geolocalizacion", "polyline", "map", "maps",
}
FORBIDDEN_SUBSTR = (
    "latitude", "longitude", "coordinate", "coordenada", "address",
    "direccion", "ubicacion", "gps", "geoloc", "tracking", "polyline",
    "distance", "distancia", "duration", "duracion",
)


def _snapshot(conn):
    tabs = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tabs}


def _three_stores(conn):
    store_svc.set_price(conn, "Lidl", "pan", 0.90, unit="ud")
    store_svc.set_price(conn, "Mercadona", "leche", 0.80, unit="l")
    store_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")   # Alcampo 3.00
    cart_svc.add_item(conn, "leche", quantity=2, unit="l")     # Mercadona 1.60
    cart_svc.add_item(conn, "pan", quantity=1, unit="ud")      # Lidl 0.90


def _walk_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _walk_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_keys(v)


def _assert_no_geo(obj):
    keys = list(_walk_keys(obj))
    for k in keys:
        low = k.casefold()
        assert low not in FORBIDDEN_KEYS, f"campo prohibido en salida: {k}"
        for bad in FORBIDDEN_SUBSTR:
            assert bad not in low, f"campo prohibido en salida: {k} (contiene {bad})"
    text = json.dumps(obj, ensure_ascii=False).casefold()
    for bad in ("\"lat\"", "\"lng\"", "\"lon\"", "\"gps\"", "\"address\"",
                "\"direccion\"", "\"coordinates\"", "\"tracking\""):
        assert bad not in text, f"salida contiene {bad}"


# --- cart plan: orden manual / subtotal descendente ------------------------

def test_visit_order_manual_respects_exact_order_and_subtotals(conn):
    _three_stores(conn)
    plan = cart_svc.plan(conn, visit_order="Lidl,Mercadona,Alcampo",
                         on="2026-12-17")
    assert plan["order_source"] == "manual"
    assert plan["visit_order"] == ["Lidl", "Mercadona", "Alcampo"]
    assert [g["store"] for g in plan["by_store"]] == [
        "Lidl", "Mercadona", "Alcampo"]
    by = {g["store"]: g for g in plan["by_store"]}
    assert by["Lidl"]["subtotal"] == 0.90 and by["Lidl"]["items_count"] == 1
    assert by["Lidl"]["items"] == ["pan"]
    assert by["Mercadona"]["subtotal"] == 1.60
    assert by["Mercadona"]["items_count"] == 1
    assert by["Mercadona"]["items"] == ["leche"]
    assert by["Alcampo"]["subtotal"] == 3.00
    assert by["Alcampo"]["items_count"] == 1
    assert by["Alcampo"]["items"] == ["tomate"]
    assert plan["total"] == 5.50
    assert round(sum(g["subtotal"] for g in plan["by_store"]), 2) == 5.50
    # case-insensitive y lista de Python
    plan2 = cart_svc.plan(conn, visit_order=["lidl", "MERCADONA", "alcampo"],
                          on="2026-12-17")
    assert [g["store"] for g in plan2["by_store"]] == [
        "Lidl", "Mercadona", "Alcampo"]
    # las tiendas no listadas van después, por subtotal descendente
    plan3 = cart_svc.plan(conn, visit_order="Lidl", on="2026-12-17")
    assert [g["store"] for g in plan3["by_store"]] == [
        "Lidl", "Alcampo", "Mercadona"]
    assert plan3["order_source"] == "manual"


def test_without_visit_order_sorts_by_subtotal_descending(conn):
    _three_stores(conn)
    plan = cart_svc.plan(conn, on="2026-12-17")
    assert plan["order_source"] == "subtotal"
    assert plan["visit_order"] is None
    assert [g["store"] for g in plan["by_store"]] == [
        "Alcampo", "Mercadona", "Lidl"]
    assert [g["subtotal"] for g in plan["by_store"]] == [3.00, 1.60, 0.90]
    assert plan["total"] == 5.50
    # determinista
    assert cart_svc.plan(conn, on="2026-12-17") == plan


def test_visit_order_validation_errors(conn):
    _three_stores(conn)
    with pytest.raises(ValueError, match="vacía"):
        cart_svc.plan(conn, visit_order="Lidl,,Mercadona")
    with pytest.raises(ValueError, match="duplicada"):
        cart_svc.plan(conn, visit_order="Lidl,LIDL")
    with pytest.raises(ValueError, match="vacío"):
        cart_svc.plan(conn, visit_order="")
    with pytest.raises(ValueError, match="visit-order"):
        cart_svc.plan(conn, visit_order=123)


# --- folletos: subtotales con precio de folleto ----------------------------

def test_cart_plan_subtotals_with_flyer_price(conn):
    store_svc.set_price(conn, "Mercadona", "leche", 0.95, unit="ud")
    store_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    store_svc.set_price(conn, "Lidl", "pan", 0.90, unit="ud")
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg")
    cart_svc.add_item(conn, "pan", quantity=1, unit="ud")
    flyers_svc.add_flyer(
        conn, manual=True, manual_products=["leche:0.79"],
        store="Mercadona", title="Folleto test",
        valid_until="2026-12-24", on="2026-12-17")
    plan = cart_svc.plan(conn, visit_order="Lidl,Mercadona,Alcampo",
                         on="2026-12-17")
    by = {g["store"]: g for g in plan["by_store"]}
    assert [g["store"] for g in plan["by_store"]] == [
        "Lidl", "Mercadona", "Alcampo"]
    # leche: promo 0,79 × 2 ud = 1,58 (antes 0,95 × 2 = 1,90)
    assert by["Mercadona"]["subtotal"] == 1.58
    assert by["Mercadona"]["items_count"] == 1
    assert len(by["Mercadona"]["flyer_deals"]) == 1
    deal = by["Mercadona"]["flyer_deals"][0]
    assert deal["store"] == "Mercadona"
    assert deal["product"] == "leche"
    assert deal["promo_price"] == 0.79
    assert deal["note"] == NOTE and deal["availability_note"] == NOTE
    assert "flyer_deals" not in by["Lidl"] and "flyer_deals" not in by["Alcampo"]
    it = next(i for i in plan["items"] if i["product"] == "leche")
    assert it["best_store"] == "Mercadona"
    assert it["price_source"] == "flyer"
    assert it["planned_unit_price"] == 0.79 and it["line_total"] == 1.58
    assert it["flyer_deal"]["promo_price"] == 0.79
    assert plan["total"] == 5.48  # 0,90 + 1,58 + 3,00
    assert plan["flyer_deals_count"] == 1
    assert len(plan["flyer_deals"]) == 1
    assert plan["flyer_note"] == NOTE and plan["availability_note"] == NOTE
    _assert_no_geo(plan)


def test_cart_plan_flyer_can_move_item_to_cheaper_store(conn):
    store_svc.set_price(conn, "Mercadona", "leche", 0.95, unit="ud")
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")
    flyers_svc.add_flyer(
        conn, manual=True, manual_products=["leche:0.70"],
        store="Lidl", title="Lidl week", valid_until="2026-12-24",
        on="2026-12-17")
    plan = cart_svc.plan(conn, visit_order="Lidl,Mercadona", on="2026-12-17")
    # la promo de Lidl (0,70) es más barata que Mercadona (0,95) → item a Lidl
    assert [g["store"] for g in plan["by_store"]] == ["Lidl"]
    grp = plan["by_store"][0]
    assert grp["subtotal"] == 1.40 and grp["items"] == ["leche"]
    assert grp["flyer_deals"][0]["store"] == "Lidl"
    it = plan["items"][0]
    assert it["best_store"] == "Lidl" and it["price_source"] == "flyer"
    assert it["line_total"] == 1.40 and plan["total"] == 1.40


def test_cart_plan_flyer_more_expensive_not_applied(conn):
    store_svc.set_price(conn, "Mercadona", "leche", 0.95, unit="ud")
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")
    flyers_svc.add_flyer(
        conn, manual=True, manual_products=["leche:1.10"],
        store="Mercadona", title="Cara", valid_until="2026-12-24",
        on="2026-12-17")
    plan = cart_svc.plan(conn, on="2026-12-17")
    assert plan["total"] == 1.90
    grp = plan["by_store"][0]
    assert grp["store"] == "Mercadona" and grp["subtotal"] == 1.90
    assert "flyer_deals" not in grp
    assert "flyer_deals" not in plan and "flyer_deals_count" not in plan
    it = plan["items"][0]
    assert "flyer_deal" not in it and "price_source" not in it
    assert it["planned_unit_price"] == 0.95


def test_cart_plan_flyer_expired_not_applied(conn):
    store_svc.set_price(conn, "Mercadona", "leche", 0.95, unit="ud")
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")
    flyers_svc.add_flyer(
        conn, manual=True, manual_products=["leche:0.50"],
        store="Mercadona", title="Vencida", valid_until="2026-12-16",
        on="2026-12-17")
    plan = cart_svc.plan(conn, on="2026-12-17")
    assert plan["total"] == 1.90
    assert "flyer_deals" not in plan


# --- trip plan: plan de visita SOLO lectura --------------------------------

def test_trip_plan_contract_manual_order_and_read_only(conn):
    _three_stores(conn)
    before = _snapshot(conn)
    plan = trips_svc.plan_visit(conn, visit_order="Lidl,Mercadona,Alcampo",
                                on="2026-12-17")
    assert _snapshot(conn) == before, "trip plan no debe escribir nada"
    assert plan["order_source"] == "manual"
    assert plan["total"] == 5.50
    assert plan["plan_only"] is True
    assert plan["stores_count"] == 3
    assert [s["store"] for s in plan["stores"]] == [
        "Lidl", "Mercadona", "Alcampo"]
    assert [s["visit_no"] for s in plan["stores"]] == [1, 2, 3]
    by = {s["store"]: s for s in plan["stores"]}
    assert by["Lidl"]["subtotal"] == 0.90
    assert by["Lidl"]["items"] == ["pan"]
    assert by["Lidl"]["items_count"] == 1
    assert by["Mercadona"]["subtotal"] == 1.60
    assert by["Mercadona"]["items"] == ["leche"]
    assert by["Alcampo"]["subtotal"] == 3.00
    assert by["Alcampo"]["items"] == ["tomate"]
    for s in plan["stores"]:
        assert set(("store", "items", "subtotal", "visit_no")) <= set(s)
        assert s["items_detail"] and s["items_detail"][0]["product"]
        assert s["items_detail"][0]["line_total"] == s["subtotal"]
    # sin escrituras: ni viajes, ni carrito tocado
    assert conn.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == 0
    assert len(cart_svc.list_items(conn)) == 3
    _assert_no_geo(plan)


def test_trip_plan_default_subtotal_order_and_alias(conn):
    _three_stores(conn)
    plan = trips_svc.plan(conn, on="2026-12-17")
    assert plan["order_source"] == "subtotal"
    assert [s["store"] for s in plan["stores"]] == [
        "Alcampo", "Mercadona", "Lidl"]
    assert [s["visit_no"] for s in plan["stores"]] == [1, 2, 3]
    assert [s["subtotal"] for s in plan["stores"]] == [3.00, 1.60, 0.90]
    assert plan["visit_order"] is None
    _assert_no_geo(plan)


def test_trip_plan_includes_flyer_deals_and_unassigned(conn):
    store_svc.set_price(conn, "Mercadona", "leche", 0.95, unit="ud")
    cart_svc.add_item(conn, "leche", quantity=2, unit="ud")
    cart_svc.add_item(conn, "misterio", quantity=1, unit="ud")
    flyers_svc.add_flyer(
        conn, manual=True, manual_products=["leche:0.79"],
        store="Mercadona", title="Folleto", valid_until="2026-12-24",
        on="2026-12-17")
    plan = trips_svc.plan_visit(conn, visit_order="Mercadona,Alcampo",
                                on="2026-12-17")
    assert [s["store"] for s in plan["stores"]] == ["Mercadona"]
    st = plan["stores"][0]
    assert st["subtotal"] == 1.58
    assert st["flyer_deals"][0]["promo_price"] == 0.79
    assert st["items_detail"][0]["price_source"] == "flyer"
    assert st["items_detail"][0]["line_total"] == 1.58
    assert plan["unassigned_count"] == 1
    assert plan["unassigned_items"] == ["misterio"]
    assert plan["total"] == 1.58
    assert plan["flyer_deals_count"] == 1
    assert plan["flyer_note"] == NOTE
    _assert_no_geo(plan)


def test_no_geo_columns_in_db_schema(conn):
    for table in ("trips", "trip_items", "cart", "stores", "prices"):
        cols = [r[1].casefold() for r in conn.execute(f"PRAGMA table_info({table})")]
        for c in cols:
            assert c not in FORBIDDEN_KEYS, f"{table}.{c} es columna prohibida"
            for bad in FORBIDDEN_SUBSTR:
                assert bad not in c, f"{table}.{c} contiene {bad}"


# --- CLI / README / skill --------------------------------------------------

def test_cli_cart_plan_visit_order_and_trip_plan(cli, conn):
    _three_stores(conn)
    code, plan = cli("cart", "plan", "--visit-order",
                     "Lidl,Mercadona,Alcampo", "--on", "2026-12-17")
    assert code == 0 and plan["order_source"] == "manual"
    assert [g["store"] for g in plan["by_store"]] == [
        "Lidl", "Mercadona", "Alcampo"]
    assert plan["total"] == 5.50
    _assert_no_geo(plan)
    code, trip_plan = cli("trip", "plan", "--visit-order",
                          "Lidl,Mercadona,Alcampo", "--on", "2026-12-17")
    assert code == 0 and trip_plan["order_source"] == "manual"
    assert [s["store"] for s in trip_plan["stores"]] == [
        "Lidl", "Mercadona", "Alcampo"]
    assert [s["visit_no"] for s in trip_plan["stores"]] == [1, 2, 3]
    assert trip_plan["total"] == 5.50
    _assert_no_geo(trip_plan)
    code2, err = cli("cart", "plan", "--visit-order", "Lidl,,Mercadona")
    assert code2 == 1 and "error" in err
    # trip plan no crea viajes ni vacía la cesta
    code3, trips = cli("trip", "list")
    assert code3 == 0 and trips["count"] == 0
    code4, cart = cli("cart", "list")
    assert code4 == 0 and cart["count"] == 3


def test_readme_and_skill_document_multistore_without_tracking():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text()
    assert "Multi-tienda sin seguimiento" in readme
    for needle in ("cart plan --visit-order", "trip plan", "subtotal descendente",
                   "sin GPS", "sin geolocalización", "sin tracking"):
        assert needle in readme, f"falta {needle!r} en README"
    skill = (root / "skills" / "shopping" / "SKILL.md").read_text()
    for needle in ("cart plan --visit-order", "trip plan", "GPS",
                   "tracking", "coordinates"):
        assert needle in skill, f"falta {needle!r} en skill shopping"
