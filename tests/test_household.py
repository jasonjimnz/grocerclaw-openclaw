"""T57 (ola 7): casa, no solo comida — no-alimentación + umbrales/restock."""
from __future__ import annotations

import json
from pathlib import Path

from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import cart as cart_svc
from grocerclaw.services import categorize as cat_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import flyers as flyers_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import stores as store_svc
from grocerclaw.services import suggest as suggest_svc

ROOT = Path(__file__).resolve().parents[1]


# --- category set --category / inventario cualquier categoría ------------

def test_category_set_flag_and_positional_and_inventory_any_category(cli, conn):
    # flag --category hogar (T57) y forma posicional (T31) compatibles
    code, out = cli("category", "set", "detergente", "--category", "hogar")
    assert code == 0 and out["category"] == "hogar"
    assert out["explicit_rules"]["detergente"] == "hogar"
    assert cat_svc.categorize(description="detergente", db=conn) == ("hogar", "rules")
    code, out2 = cli("category", "set", "papel de cocina", "hogar")
    assert code == 0 and out2["category"] == "hogar"
    assert cat_svc.categorize(description="papel de cocina", db=conn) == ("hogar", "rules")
    code, err = cli("category", "set", "bombilla")
    assert code == 1 and "categoría" in err["error"]
    # inv adjust / threshold / --clear funcionan igual para hogar/higiene/otros
    for product, unit, qty, thr in (
            ("bombilla", "ud", 0, 1),
            ("detergente", "ud", 0.5, 2),
            ("papel de cocina", "ud", 3, 1)):
        code, a = cli("inv", "adjust", product, str(qty), "--unit", unit)
        assert code == 0 and a["item"]["product"] == product
        assert a["item"]["quantity"] == qty and a["item"]["unit"] == unit
        code, t = cli("inv", "threshold", product, str(thr))
        assert code == 0 and t["item"]["threshold"] == float(thr)
    code, clr = cli("inv", "threshold", "detergente", "--clear")
    assert code == 0 and clr["item"]["threshold"] is None
    items = {i["product"]: i for i in inv_svc.list_inventory(conn)}
    assert items["bombilla"]["quantity"] == 0.0
    assert items["bombilla"]["threshold"] == 1.0
    assert items["detergente"]["threshold"] is None
    assert items["papel de cocina"]["quantity"] == 3.0


# --- digest low_stock incluye no-alimentación ------------------------------

def test_digest_low_stock_includes_non_food_same_priority(conn):
    cat_svc.set_product_rule(conn, "bombilla", "hogar")
    cat_svc.set_product_rule(conn, "detergente", "hogar")
    cat_svc.set_product_rule(conn, "arroz", "alimentacion")
    # hogar: bombilla agotada (crítico), detergente 0.5 <= umbral 1 (warning)
    inv_svc.set_quantity(conn, "bombilla", 0, unit="ud")
    inv_svc.set_threshold(conn, "bombilla", 1)
    inv_svc.set_quantity(conn, "detergente", 0.5, unit="ud")
    inv_svc.set_threshold(conn, "detergente", 1)
    # comida: arroz 0.2 <= umbral 1 (warning), misma prioridad
    inv_svc.set_quantity(conn, "arroz", 0.2, unit="kg")
    # stock suficiente: no aparece
    inv_svc.set_quantity(conn, "papel de cocina", 5, unit="ud")
    inv_svc.set_threshold(conn, "papel de cocina", 1)
    low = alerts_svc.low_stock(conn)
    by = {a["product"]: a for a in low}
    assert set(by) == {"bombilla", "detergente", "arroz"}
    assert by["bombilla"]["severity"] == "critical"
    assert by["detergente"]["severity"] == "warning"
    assert by["arroz"]["severity"] == "warning"
    assert by["detergente"]["threshold"] == 1.0
    assert by["detergente"]["threshold_source"] == "product"
    dg = digest_svc.morning(conn, on="2026-12-17")
    assert "low_stock" in dg["sections"]
    ls = dg["low_stock"]
    assert ls["total_count"] == 3
    assert [i["product"] for i in ls["items"]] == ["bombilla", "arroz", "detergente"]
    assert ls["by_severity"] == {"critical": 1, "warning": 2, "info": 0}
    assert "bombilla" in dg["text"] and "detergente" in dg["text"]
    # umbral 0 = nunca avisa también para hogar
    inv_svc.set_threshold(conn, "bombilla", 0)
    low2 = {a["product"]: a for a in alerts_svc.low_stock(conn)}
    assert "bombilla" not in low2


# --- suggest plan: low_stock no-alimentación sin caducidad ------------------

def test_plan_low_stock_non_food_without_expiry(conn):
    cat_svc.set_product_rule(conn, "detergente", "hogar")
    cat_svc.set_product_rule(conn, "bombilla", "hogar")
    cat_svc.set_product_rule(conn, "arroz", "alimentacion")
    store_svc.set_price(conn, "Mercadona", "detergente", 4.20, unit="ud")
    inv_svc.set_quantity(conn, "detergente", 0.5, unit="ud")
    inv_svc.set_threshold(conn, "detergente", 1)
    inv_svc.set_quantity(conn, "bombilla", 0, unit="ud")
    inv_svc.set_threshold(conn, "bombilla", 2)
    # comida sin caducidad y con stock bajo NO entra por low_stock (T41 intacto)
    inv_svc.set_quantity(conn, "arroz", 0.2, unit="kg")
    inv_svc.set_threshold(conn, "arroz", 1)
    # hogar con stock suficiente no entra
    inv_svc.set_quantity(conn, "papel de cocina", 5, unit="ud")
    inv_svc.set_threshold(conn, "papel de cocina", 1)
    plan = suggest_svc.smart_plan(conn, on="2026-12-17")
    by = {i["product"]: i for i in plan["items"]}
    assert set(by) == {"bombilla", "detergente"}
    det = by["detergente"]
    assert det["reason"] == "low_stock" and det["suggestion"] == "reponer (stock bajo)"
    assert det["expires_on"] is None and det["days_left"] is None
    assert det["category"] == "hogar" and det["stock_qty"] == 0.5
    assert det["threshold"] == 1.0 and det["threshold_source"] == "product"
    assert det["severity"] == "warning"
    assert det["qty"] == 1.0  # max(1, 1 - 0.5)
    assert det["est_store"] == "Mercadona" and det["est_price"] == 4.2
    assert det["total_est"] == 4.2 and det["why"] is None
    bomb = by["bombilla"]
    assert bomb["reason"] == "low_stock" and bomb["severity"] == "critical"
    assert bomb["stock_qty"] == 0.0 and bomb["threshold"] == 2.0
    assert bomb["qty"] == 2.0  # max(1, 2 - 0)
    assert bomb["est_store"] is None and bomb["est_price"] is None
    assert bomb["why"] == "sin precio de referencia"
    assert plan["count"] == 2 and plan["total_est"] == 4.2
    assert "arroz" not in by  # sin caducidad no entra por low_stock
    # umbral 0 (nunca avisa) no sugiere low_stock
    inv_svc.set_threshold(conn, "bombilla", 0)
    plan2 = suggest_svc.smart_plan(conn, on="2026-12-17")
    assert "bombilla" not in {i["product"] for i in plan2["items"]}


def test_plan_low_stock_global_threshold(conn):
    cat_svc.set_product_rule(conn, "papel de cocina", "hogar")
    inv_svc.set_quantity(conn, "papel de cocina", 0.8, unit="ud")
    # sin umbral por producto → global low_stock_threshold=1.0
    item = next(i for i in suggest_svc.smart_plan(conn, on="2026-12-17")["items"]
                if i["product"] == "papel de cocina")
    assert item["reason"] == "low_stock"
    assert item["threshold"] == 1.0 and item["threshold_source"] == "global"
    assert item["qty"] == 1.0  # max(1, 1-0.8)


# --- suggest plan: restock no-alimentación sin stock con historial ---------

def test_plan_restock_non_food_without_inventory_and_avg_last3(conn):
    cat_svc.set_product_rule(conn, "bolsas de basura", "hogar")
    # 4 compras en recibos con cantidades 1, 2, 4, 6 → media últimas 3 = 4
    parsed = [
        {"product": "bolsas de basura", "qty": 1, "unit": "ud", "price": 0.1,
         "size": 1.0, "category": "hogar"},
    ]
    for day, q in (("2026-11-20", 1), ("2026-12-01", 2),
                   ("2026-12-05", 4), ("2026-12-10", 6)):
        items = [dict(parsed[0], qty=q)]
        with conn:
            cur = conn.execute(
                "INSERT INTO receipts(image_path, ocr_text, applied, date, parsed_json) "
                "VALUES (?, ?, 1, ?, ?)",
                ("/tmp/x.png", "TOTAL", day, json.dumps(items)))
            # el recibo alimenta _purchase_events aunque no haya expense desc
    plan = suggest_svc.smart_plan(conn, on="2026-12-17")
    it = next(i for i in plan["items"] if i["product"] == "bolsas de basura")
    assert it["reason"] == "restock" and it["suggestion"] == "reponer (sin stock)"
    assert it["qty"] == 4.0 and it["unit"] == "ud"
    assert it["restock_qty_source"] == "avg_last_3"
    assert it["expires_on"] is None and it["stock_qty"] == 0.0
    assert it["category"] == "hogar" and it["purchases"] == 4
    assert it["last_purchase"] == "2026-12-10"
    assert it["est_price"] is None and it["why"] == "sin precio de referencia"
    # con stock en inventario > 0 ya no es restock
    inv_svc.set_quantity(conn, "bolsas de basura", 2, unit="ud")
    inv_svc.set_threshold(conn, "bolsas de basura", 1)
    plan2 = suggest_svc.smart_plan(conn, on="2026-12-17")
    assert all(i["reason"] != "restock" for i in plan2["items"]
               if i["product"] == "bolsas de basura")


def test_plan_restock_default_1_if_no_qty_and_ignores_food(conn):
    # gasto manual (qty implícita 1) non-food sin inventario → restock qty1
    cat_svc.set_product_rule(conn, "limpiacristales", "hogar")
    exp_svc.add_expense(conn, 2.5, category="hogar",
                        description="limpiacristales",
                        created_at="2026-12-10 10:00:00")
    # comida con historial sin stock NO entra por restock (solo no-alimentación)
    exp_svc.add_expense(conn, 2.0, category="alimentacion",
                        description="pan", created_at="2026-12-10 10:00:00")
    plan = suggest_svc.smart_plan(conn, on="2026-12-17")
    by = {i["product"]: i for i in plan["items"]}
    assert "limpiacristales" in by
    it = by["limpiacristales"]
    assert it["reason"] == "restock" and it["qty"] == 1.0
    assert it["restock_qty_source"] == "avg_last_3"
    assert "pan" not in by


def test_plan_excludes_restock_if_inventory_zero_and_low_stock_wins(conn):
    cat_svc.set_product_rule(conn, "detergente", "hogar")
    inv_svc.set_quantity(conn, "detergente", 0, unit="ud")
    inv_svc.set_threshold(conn, "detergente", 2)
    for day in ("2026-12-01", "2026-12-05", "2026-12-10"):
        exp_svc.add_expense(conn, 4.2, category="hogar",
                            description="detergente",
                            created_at=f"{day} 10:00:00")
    item = next(i for i in suggest_svc.smart_plan(conn, on="2026-12-17")["items"]
                if i["product"] == "detergente")
    assert item["reason"] == "low_stock"  # low_stock gana a restock (mismo producto)


def test_plan_flyer_deal_still_works_with_household(conn):
    cat_svc.set_product_rule(conn, "detergente", "hogar")
    inv_svc.set_quantity(conn, "detergente", 0.5, unit="ud")
    inv_svc.set_threshold(conn, "detergente", 1)
    store_svc.set_price(conn, "Mercadona", "detergente", 4.20, unit="ud")
    f = flyers_svc.add_flyer(conn, manual=True, manual_products=["detergente:3.20"],
                             store="Mercadona", valid_until="2026-12-24",
                             on="2026-12-17")
    plan = suggest_svc.smart_plan(conn, on="2026-12-17")
    it = next(i for i in plan["items"] if i["product"] == "detergente")
    assert it["reason"] == "low_stock"
    assert it["flyer_deal"]["promo_price"] == 3.2
    assert it["price_source"] == "flyer" and it["est_price"] == 3.2
    assert it["total_est"] == 3.2
    assert it["flyer_deal"]["note"] == flyers_svc.FLYER_NOTE


def test_smart_plan_add_household_items(conn):
    cat_svc.set_product_rule(conn, "bombilla", "hogar")
    inv_svc.set_quantity(conn, "bombilla", 0, unit="ud")
    inv_svc.set_threshold(conn, "bombilla", 2)
    res = suggest_svc.smart_plan_add(conn, None, on="2026-12-17")
    assert res["added_count"] == 1
    cart = cart_svc.list_items(conn)
    assert len(cart) == 1 and cart[0]["product"] == "bombilla"
    assert cart[0]["quantity"] == 2.0 and cart[0]["unit"] == "ud"


# --- suggest insights: threshold_suggest no-alimentación -------------------

def test_insights_threshold_suggest_non_food(conn):
    cat_svc.set_product_rule(conn, "suavizante", "hogar")
    inv_svc.set_quantity(conn, "suavizante", 5, unit="ud")
    inv_svc.set_threshold(conn, "suavizante", 1)
    for day in ("2026-12-01", "2026-12-05", "2026-12-10"):
        exp_svc.add_expense(conn, 3.0, category="hogar",
                            description="suavizante",
                            created_at=f"{day} 10:00:00")
    ins = suggest_svc.insights(conn, on="2026-12-17")
    th = [i for i in ins["insights"] if i["kind"] == "threshold_suggest"]
    assert len(th) == 1
    it = th[0]
    assert it["product"] == "suavizante"
    assert it["evidence"]["current_threshold"] == 1.0
    assert it["evidence"]["proposed_threshold"] == 2
    assert it["evidence"]["inventory_qty"] == 5.0
    assert "umbral de suavizante debería ser 2" in it["action"]


# --- README quickstart casa ------------------------------------------------

def test_readme_quickstart_household_example():
    txt = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Casa, no solo comida" in txt
    for needle in ("papel de cocina", "detergente", "bombilla"):
        assert needle in txt
    assert "--category hogar" in txt
    assert "inv threshold" in txt and "suggest plan" in txt
    assert "low_stock/restock hogar" in txt
