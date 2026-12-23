"""T41/G5: lista de compra SMART (`suggest plan`) — caducidad, frecuencia, precio."""
from __future__ import annotations

import json

from grocerclaw.services import cart as cart_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import settings as settings_svc
from grocerclaw.services import stores as store_svc
from grocerclaw.services import suggest as svc
from grocerclaw.services import trips as trip_svc


def _receipt(conn, date, items):
    """Recibo aplicado con parsed_json (items: [(product, qty, unit, price)])."""
    parsed = [{"product": p, "qty": q, "unit": u, "price": pr,
               "size": 1.0, "category": "alimentacion"}
              for p, q, u, pr in items]
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, applied, date, parsed_json) "
            "VALUES (?, ?, 1, ?, ?)",
            ("/tmp/x.png", "TOTAL", date, json.dumps(parsed, ensure_ascii=False)))
    return int(cur.lastrowid)


def _set_price_date(conn, store, product, when):
    with conn:
        conn.execute(
            "UPDATE prices SET updated_at = ? WHERE store_id = ("
            "SELECT id FROM stores WHERE name = ? COLLATE NOCASE) "
            "AND product = ? COLLATE NOCASE", (when, store, product))


# --- caducidad -------------------------------------------------------------

def test_expiry_items_window_expired_and_quantities(conn):
    inv_svc.set_quantity(conn, "leche", 4, unit="ud", expires_on="2026-12-19")
    inv_svc.set_quantity(conn, "yogur", 0, unit="ud", expires_on="2026-12-17")
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2026-12-16")
    inv_svc.set_quantity(conn, "arroz", 1, unit="kg", expires_on="2026-12-26")
    inv_svc.set_quantity(conn, "sin_cad", 2, unit="ud")
    plan = svc.smart_plan(conn, on="2026-12-17")
    assert plan["date"] == "2026-12-17" and plan["expiry_window_days"] == 3
    assert plan["window_days"] == 3 and plan["plan_only"] is True
    items = {i["product"]: i for i in plan["items"]}
    # leche days_left 2 (<=3), yogurt 0, pan caducado (-1); arroz (9) y sin_cad fuera
    assert set(items) == {"pan", "yogur", "leche"}
    assert plan["count"] == 3
    leche, yogur, pan = items["leche"], items["yogur"], items["pan"]
    assert leche["reason"] == "expiry" and leche["days_left"] == 2
    assert leche["expired"] is False and leche["qty"] == 4.0 and leche["unit"] == "ud"
    assert leche["suggestion"] == "reponer si se acaba"
    assert yogur["days_left"] == 0 and yogur["expired"] is False
    assert yogur["qty"] == 1.0  # stock 0 → se sugiere 1
    assert pan["days_left"] == -1 and pan["expired"] is True
    assert pan["expires_on"] == "2026-12-16"
    # orden por days_left ascendente
    assert [i["product"] for i in plan["items"]] == ["pan", "yogur", "leche"]
    # ventana override --days 10 incluye arroz
    plan10 = svc.smart_plan(conn, on="2026-12-17", days=10)
    assert "arroz" in [i["product"] for i in plan10["items"]]
    # setting smart_expiry_days editable
    settings_svc.set_setting(conn, "smart_expiry_days", "0")
    plan0 = svc.smart_plan(conn, on="2026-12-17")
    assert [i["product"] for i in plan0["items"]] == ["pan", "yogur"]


# --- frecuencia de compra --------------------------------------------------

def test_routine_requires_two_purchases_and_interval_math(conn):
    _receipt(conn, "2026-12-01", [("Tomate", 2, "kg", 1.6)])
    _receipt(conn, "2026-12-11", [("tomate", 2, "kg", 1.7)])
    # 17/12: days_since 6 < 0.9*10=9 → no routine
    p17 = svc.smart_plan(conn, on="2026-12-17")
    assert p17["count"] == 0 and p17["items"] == []
    # 20/12: days_since 9 >= 9.0 y due_in 1 <= 14 → routine
    p20 = svc.smart_plan(conn, on="2026-12-20")
    assert p20["count"] == 1
    it = p20["items"][0]
    assert it["product"] == "tomate" and it["reason"] == "routine"
    assert it["suggestion"] == "reponer (compra habitual)"
    assert it["avg_interval"] == 10.0 and it["days_since_last"] == 9
    assert it["purchases"] == 2 and it["last_purchase"] == "2026-12-11"
    assert it["next_expected_in_days"] == 1.0
    assert it["qty"] == 2.0 and it["unit"] == "kg"
    # una sola compra no genera rutina
    _receipt(conn, "2026-12-01", [("huevos", 1, "ud", 1.9)])
    names = [i["product"] for i in svc.smart_plan(conn, on="2026-12-20")["items"]]
    assert "huevos" not in names


def test_routine_from_trips_and_expenses_and_dedupe(conn):
    # trip (17/12): arroz 2 ud, tomate 2 kg
    cart_svc.add_item(conn, "arroz", quantity=2, unit="ud", price=1.1)
    cart_svc.add_item(conn, "tomate", quantity=2, unit="kg", price=1.5)
    trip_svc.finish_trip(conn, store="Mercadona", date="2026-12-17")
    # receipts: tomate 2 kg el 15/12 (mismo producto normalizado)
    _receipt(conn, "2026-12-15", [("Tomate", 2, "kg", 1.6)])
    # gasto manual con producto (alimentación, para aislar routine de T57 restock):
    # lentejas el 01/12 y 11/12
    exp_svc.add_expense(conn, 4.2, category="alimentacion", description="Lentejas",
                        created_at="2026-12-01 10:00:00")
    exp_svc.add_expense(conn, 4.2, category="alimentacion", description="lentejas",
                        created_at="2026-12-11 10:00:00")
    plan = svc.smart_plan(conn, on="2026-12-19")
    by = {svc._nkey(i["product"]): i for i in plan["items"]}
    # tomate: fechas 15/12 y 17/12 (dedupe por día: trip + posible recibo) → avg 2
    tom = by["tomate"]
    assert tom["reason"] == "routine" and tom["purchases"] == 2
    assert tom["avg_interval"] == 2.0 and tom["days_since_last"] == 2
    # arroz: 17/12 (trip) + ? solo 1 fecha → no routine
    assert "arroz" not in by
    # lentejas desde expenses (2 fechas) avg 10, days_since 8 (19-11) < 9 → no
    assert "lentejas" not in by
    plan20 = svc.smart_plan(conn, on="2026-12-20")
    lent = {svc._nkey(i["product"]): i for i in plan20["items"]}["lentejas"]
    assert lent["reason"] == "routine" and lent["avg_interval"] == 10.0
    assert lent["days_since_last"] == 9 and lent["qty"] == 1.0


def test_horizon_filter_and_week_flag(conn):
    # avg 30 días, última 20/11 → on 17/12: days_since 27 >= 27, due_in 3
    _receipt(conn, "2026-10-21", [("legumbres", 1, "kg", 2.0)])
    _receipt(conn, "2026-11-20", [("legumbres", 1, "kg", 2.0)])
    assert svc.smart_plan(conn, on="2026-12-17", horizon_days=14)["count"] == 1
    # con horizonte 2 (due_in 3 > 2) se excluye
    assert svc.smart_plan(conn, on="2026-12-17", horizon_days=2)["count"] == 0


def test_expiry_wins_over_routine_and_normalized_dedupe(conn):
    inv_svc.set_quantity(conn, "Tomate", 2, unit="kg", expires_on="2026-12-18")
    _receipt(conn, "2026-12-15", [("tomate", 2, "kg", 1.6)])
    _receipt(conn, "2026-12-17", [("TOMATE", 2, "kg", 1.7)])
    plan = svc.smart_plan(conn, on="2026-12-18")
    assert plan["count"] == 1
    it = plan["items"][0]
    assert it["product"] == "Tomate" and it["reason"] == "expiry"
    assert it["days_left"] == 0
    # tildes: plátano / platano se deduplican en el historial
    _receipt(conn, "2026-12-01", [("plátano", 1, "kg", 1.2)])
    _receipt(conn, "2026-12-11", [("platano", 1, "kg", 1.2)])
    plan2 = svc.smart_plan(conn, on="2026-12-20")
    plats = [i for i in plan2["items"] if svc._nkey(i["product"]) == "platano"]
    assert len(plats) == 1 and plats[0]["reason"] == "routine"


def test_receipt_itemized_expense_not_double_counted(conn):
    # recibo con parsed_json + gastos itemizados con description del mismo recibo
    rid = _receipt(conn, "2026-12-10", [("pan", 1, "ud", 0.8)])
    exp_svc.add_expense(conn, 0.8, category="alimentacion", source="receipt",
                        receipt_id=rid, description="pan",
                        created_at="2026-12-10 12:00:00")
    _receipt(conn, "2026-12-15", [("pan", 1, "ud", 0.9)])
    plan = svc.smart_plan(conn, on="2026-12-20")
    it = plan["items"][0]
    # fechas 10 y 15 (no duplica el 10 por el gasto) → avg 5, days_since 5
    assert it["purchases"] == 2 and it["avg_interval"] == 5.0
    assert it["days_since_last"] == 5 and it["qty"] == 1.0


# --- mejor precio / tienda -------------------------------------------------

def test_best_price_fresh_vs_old_and_tie(conn):
    store_svc.set_price(conn, "Mercadona", "tomate", 1.9, unit="kg")
    store_svc.set_price(conn, "Alcampo", "tomate", 1.5, unit="kg")
    store_svc.set_price(conn, "Ahorramas", "tomate", 1.5, unit="kg")
    inv_svc.set_quantity(conn, "tomate", 2, unit="kg", expires_on="2026-12-18")
    it = svc.smart_plan(conn, on="2026-12-17")["items"][0]
    # empate Alcampo (id antes) vs Ahorramas → Alcampo; fresco
    assert it["est_store"] == "Alcampo" and it["est_price"] == 1.5
    assert it["price_fresh"] is True
    assert it["total_est"] == 3.0 and it["why"] is None
    # precio antiguo (>30 días) más barato NO gana a uno fresco
    _set_price_date(conn, "Alcampo", "tomate", "2026-10-01 10:00:00")
    _set_price_date(conn, "Ahorramas", "tomate", "2026-12-15 10:00:00")
    _set_price_date(conn, "Mercadona", "tomate", "2026-12-16 10:00:00")
    it2 = svc.smart_plan(conn, on="2026-12-17")["items"][0]
    assert it2["est_store"] == "Ahorramas" and it2["est_price"] == 1.5
    # sin frescos → la más reciente (aunque no sea la más barata)
    _set_price_date(conn, "Alcampo", "tomate", "2026-10-01 10:00:00")
    _set_price_date(conn, "Ahorramas", "tomate", "2026-10-02 10:00:00")
    _set_price_date(conn, "Mercadona", "tomate", "2026-09-01 10:00:00")
    it3 = svc.smart_plan(conn, on="2026-12-17")["items"][0]
    assert it3["est_store"] == "Ahorramas" and it3["est_price"] == 1.5
    assert it3["price_fresh"] is False


def test_no_reference_or_unit_mismatch_gives_null_and_why(conn):
    inv_svc.set_quantity(conn, "arroz", 1, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "aceite", 1, unit="l", expires_on="2026-12-18")
    # precio de aceite en ud (unidad incompatible con l) → sin referencia
    store_svc.set_price(conn, "Mercadona", "aceite", 5.2, unit="ud")
    plan = svc.smart_plan(conn, on="2026-12-17")
    by = {i["product"]: i for i in plan["items"]}
    for name in ("arroz", "aceite"):
        it = by[name]
        assert it["est_store"] is None and it["est_price"] is None
        assert it["total_est"] is None
        assert it["why"] == "sin precio de referencia"
    assert plan["unpriced_count"] == 2 and plan["total_est"] == 0.0
    assert plan["by_store"] == []


def test_unit_conversion_ml_to_l_in_total_est(conn):
    inv_svc.set_quantity(conn, "aceite", 500, unit="ml", expires_on="2026-12-18")
    store_svc.set_price(conn, "Carrefour", "aceite", 3.20, unit="l")
    it = svc.smart_plan(conn, on="2026-12-17")["items"][0]
    assert it["unit"] == "ml" and it["qty"] == 500.0
    assert it["est_store"] == "Carrefour" and it["est_price"] == 3.2
    assert it["est_unit"] == "l"
    assert it["total_est"] == 1.6  # 0,5 l × 3,20 €/l


def test_by_store_subtotals_and_top(conn):
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "arroz", 1, unit="ud", expires_on="2026-12-19")
    store_svc.set_price(conn, "Alcampo", "leche", 0.95, unit="ud")
    store_svc.set_price(conn, "Alcampo", "pan", 0.9, unit="ud")
    store_svc.set_price(conn, "Mercadona", "arroz", 1.25, unit="ud")
    plan = svc.smart_plan(conn, on="2026-12-17")
    assert plan["total_est"] == 4.05  # 1.9 + 0.9 + 1.25
    by = {g["store"]: g for g in plan["by_store"]}
    assert by["Alcampo"]["count"] == 2 and by["Alcampo"]["total_est"] == 2.8
    assert by["Alcampo"]["items"] == ["leche", "pan"]
    assert by["Mercadona"]["total_est"] == 1.25
    top1 = svc.smart_plan(conn, on="2026-12-17", top=1)
    assert top1["count"] == 1 and top1["items"][0]["product"] == "leche"
    assert top1["total_est"] == 1.9


# --- añadir al carrito -----------------------------------------------------

def test_smart_plan_add_reuses_cart_and_accumulates(conn):
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "arroz", 1, unit="ud", expires_on="2026-12-17")
    store_svc.set_price(conn, "Alcampo", "leche", 0.95, unit="ud")
    # carrito existente con leche 1 ud
    cart_svc.add_item(conn, "leche", quantity=1, unit="ud", price=0.95)
    res = svc.smart_plan_add(conn, None, on="2026-12-17")
    assert res["added_count"] == 3 and res["cart_count"] == 3
    cart = {i["product"]: i for i in res["cart"]}
    # dedupe: leche acumula 1+2=3 ud, precio/tienda estimados del plan
    assert cart["leche"]["quantity"] == 3.0 and cart["leche"]["price"] == 0.95
    assert cart["leche"]["store"] == "Alcampo"
    assert cart["leche"]["purpose"] == "caducidad"
    assert cart["arroz"]["purpose"] == "caducidad"
    assert res["cart_total"] == 2.85  # solo leche con precio: 3 × 0,95
    # max_items: añade solo los 2 primeros (orden caducidad)
    cart_svc.clear(conn)
    res2 = svc.smart_plan_add(conn, None, max_items=2, on="2026-12-17")
    assert res2["added_count"] == 2 and res2["cart_count"] == 2
    names = [i["product"] for i in res2["cart"]]
    assert names == ["arroz", "leche"]
    # idempotencia: volver a añadir el mismo plan acumula cantidades (no duplica filas)
    res3 = svc.smart_plan_add(conn, None, on="2026-12-17")
    assert res3["cart_count"] == 3
    by = {i["product"]: i for i in res3["cart"]}
    assert by["leche"]["quantity"] == 4.0 and by["arroz"]["quantity"] == 2.0


# --- digest ----------------------------------------------------------------

def test_digest_smart_plan_line_only_with_three_or_more(conn):
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2026-12-18")
    store_svc.set_price(conn, "Alcampo", "leche", 0.95, unit="ud")
    store_svc.set_price(conn, "Alcampo", "pan", 0.90, unit="ud")
    dg2 = digest_svc.morning(conn, on="2026-12-17")
    assert "smart_plan" not in dg2["sections"]
    assert "Semana de compra" not in dg2["text"]
    inv_svc.set_quantity(conn, "arroz", 1, unit="ud", expires_on="2026-12-17")
    store_svc.set_price(conn, "Alcampo", "arroz", 1.20, unit="ud")
    dg3 = digest_svc.morning(conn, on="2026-12-17")
    assert "smart_plan" in dg3["sections"]
    sp = dg3["smart_plan"]
    assert sp["count"] == 3 and sp["total_est"] == 4.0  # 1,9 + 0,9 + 1,2
    assert sp["items"] == ["arroz", "leche", "pan"]
    lines = dg3["text"].splitlines()
    line = lines[-1]
    assert line == "🛒 Semana de compra: 3 items, ~4,00 € estimados"
    assert len(line) < 300 and all(0 < len(l) < 300 for l in lines)


# --- CLI -------------------------------------------------------------------

def test_cli_suggest_plan_and_add(cli, conn):
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "arroz", 1, unit="ud", expires_on="2026-12-17")
    store_svc.set_price(conn, "Alcampo", "leche", 0.95, unit="ud")
    code, out = cli("suggest", "plan", "--on", "2026-12-17")
    assert code == 0 and out["count"] == 3
    assert out["total_est"] == 1.9  # 2*0.95; pan/arroz sin precio
    assert out["unpriced_count"] == 2
    assert [i["product"] for i in out["items"]] == ["arroz", "leche", "pan"]
    # determinista
    code2, out2 = cli("suggest", "plan", "--on", "2026-12-17")
    assert out == out2
    # --days y --week
    code, out3 = cli("suggest", "plan", "--on", "2026-12-17", "--days", "0")
    assert code == 0 and out3["expiry_window_days"] == 0
    code, out4 = cli("suggest", "plan", "--on", "2026-12-17", "--week")
    assert code == 0 and out4["horizon_days"] == 7
    # --add con --max
    code, added = cli("suggest", "plan", "--on", "2026-12-17", "--add", "--max", "2")
    assert code == 0 and added["added_count"] == 2 and added["cart_count"] == 2
    code, cart = cli("cart", "list")
    assert code == 0 and cart["count"] == 2
    assert {i["product"] for i in cart["items"]} == {"arroz", "leche"}
    # --add sin max añade el resto (dedupe con el existente)
    code, added2 = cli("suggest", "plan", "--on", "2026-12-17", "--add")
    assert code == 0 and added2["cart_count"] == 3
    code, digest = cli("digest", "morning", "--on", "2026-12-17")
    assert code == 0 and "Semana de compra: 3 items" in digest["text"]
