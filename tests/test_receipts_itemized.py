"""F5: itemización de recibos (gasto por item, categorías, auto-precio, >2 %)."""
from __future__ import annotations

import json
import sqlite3

import pytest

from grocerclaw import db as db_mod
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import receipts as svc
from grocerclaw.services import stores as store_svc

ITEMS_5 = [
    {"product": "tomate", "qty": 2, "unit": "kg", "price": 1.50},
    {"product": "pan", "qty": 1, "unit": "ud", "price": 0.90},
    {"product": "leche", "qty": 2, "unit": "ud", "price": 0.95},
    {"product": "gel", "qty": 1, "unit": "ud", "price": 2.50},
    {"product": "detergente", "qty": 1, "unit": "ud", "price": 4.20},
]
CATS_5 = ["alimentacion", "alimentacion", "alimentacion", "higiene", "higiene"]
OCR_ALCAMPO = (
    "ALCAMPO\n17/12/2026\n"
    "TOMATE 2 kg 1.50 3.00\nPAN 1 ud 0.90 0.90\nLECHE 2 ud 0.95 1.90\n"
    "GEL 1 ud 2.50 2.50\nDETERGENTE 1 ud 4.20 4.20\nTOTAL 12.50 EUR\n"
)


def _new_receipt(conn, text=OCR_ALCAMPO, path="/tmp/mock_alcampo.jpg"):
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)", (path, text))
        return int(cur.lastrowid)


# --- migración description -------------------------------------------------

def test_migration_adds_description_to_existing_db(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE expenses (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "amount REAL NOT NULL, store_id INTEGER, category TEXT NOT NULL DEFAULT 'general', "
                "created_at TEXT, source TEXT, receipt_id INTEGER)")
    raw.execute("INSERT INTO expenses(amount, category, created_at, source) "
                "VALUES (5.0, 'general', '2026-12-01 10:00:00', 'manual')")
    raw.commit()
    raw.close()
    db_mod.init_db(db_path=path)
    db_mod.init_db(db_path=path)  # idempotente
    c = db_mod.connect(path)
    try:
        cols = {r[1] for r in c.execute("PRAGMA table_info(expenses)")}
        assert "description" in cols
        assert c.execute("SELECT COUNT(*) FROM expenses").fetchone()[0] == 1
    finally:
        c.close()


# --- helpers ---------------------------------------------------------------

def test_declared_total_from_text():
    assert svc.declared_total_from_text("MERCADONA\nTOTAL 7.05 EUR\n") == 7.05
    # recibo real Lidl: la línea "Total oferta Lidl Plus:" (sin importe en la
    # misma línea) no debe pisar el TOTAL 61,93
    lidl = ("Copia\nLIDL\n13/12/2026\nTOTAL 61,93\n"
            "| Desc. total en compra |\n| Total oferta Lidl Plus: |\n0,01\n")
    assert svc.declared_total_from_text(lidl) == 61.93
    assert svc.declared_total_from_text("TOTAL A PAGAR 12,50 €") == 12.50
    assert svc.declared_total_from_text("SUBTOTAL 5.00\nTOTAL 12.50 EUR") == 12.50
    assert svc.declared_total_from_text("no hay total") is None
    assert svc.declared_total_from_text(None) is None


def test_parse_categories_valid_and_invalid():
    assert svc.parse_categories(None, 2) is None
    assert svc.parse_categories('["alimentacion","higiene"]', 2) == ["alimentacion", "higiene"]
    assert svc.parse_categories({"categories": ["A", "B"]}, 2) == ["A", "B"]
    assert svc.parse_categories([{"category": "hogar"}, {"name": "ocio"}], 2) == ["hogar", "ocio"]
    # T28: entradas vacías/null → None (se autocompletan con categorize al aplicar)
    assert svc.parse_categories('["ok",""]', 2) == ["ok", None]
    assert svc.parse_categories([None, "higiene"], 2) == [None, "higiene"]
    with pytest.raises(ValueError):
        svc.parse_categories("no-json", 2)
    with pytest.raises(ValueError):
        svc.parse_categories('["solo-una"]', 2)
    with pytest.raises(ValueError):
        svc.parse_categories('{"x":1}', 2)
    with pytest.raises(ValueError):
        svc.parse_categories([123, "x"], 2)


def test_allocate_exact_cents():
    assert svc._allocate(10.0, [1, 1, 1]) in ([3.34, 3.33, 3.33], [3.33, 3.34, 3.33])
    amounts = svc._allocate(4.19, [3.20, 1.99])
    assert round(sum(amounts), 2) == 4.19
    assert amounts == [2.58, 1.61]
    assert svc._allocate(12.50, [3.0, 0.9, 1.9, 2.5, 4.2]) == [3.0, 0.9, 1.9, 2.5, 4.2]
    assert svc._allocate(3.0, [0, 0]) == [1.5, 1.5]
    assert svc._allocate(5.0, [10, 0]) == [5.0, 0.0]


# --- itemización -----------------------------------------------------------

def test_itemized_apply_creates_one_expense_per_item(conn):
    rid = _new_receipt(conn)
    res = svc.apply_receipt(conn, rid, ITEMS_5, store="Alcampo", categories=CATS_5)
    assert res["itemized"] is True
    assert res["items_count"] == 5
    assert res["expenses_count"] == 5
    assert res["expense"] is None  # modo itemizado: lista en `expenses`
    assert res["total"] == 12.50 and res["lines_total"] == 12.50
    assert res["expense_total"] == 12.50
    assert len(res["expenses"]) == 5
    assert round(sum(e["amount"] for e in res["expenses"]), 2) == 12.50
    cats = [e["category"] for e in res["expenses"]]
    assert cats == ["alimentacion", "alimentacion", "alimentacion", "higiene", "higiene"]
    descs = [e["description"] for e in res["expenses"]]
    assert descs == ["tomate", "pan", "leche", "gel", "detergente"]
    for e in res["expenses"]:
        assert e["source"] == "receipt" and e["receipt_id"] == rid
        assert e["store"] == "Alcampo"
    # persistido en expenses (list/get)
    stored = exp_svc.list_expenses(conn)
    assert len(stored) == 5
    assert {e["description"] for e in stored} == {"tomate", "pan", "leche", "gel", "detergente"}
    assert all(e["receipt_id"] == rid for e in stored)
    # parsed_json enriquecido
    receipt = svc.get_receipt(conn, rid)
    assert receipt["applied"] is True
    parsed = json.loads(receipt["parsed_json"])
    assert [p["category"] for p in parsed] == CATS_5
    assert round(sum(p["expense_amount"] for p in parsed), 2) == 12.50
    # inventario
    inv = {i["product"]: i["quantity"] for i in inv_svc.list_inventory(conn)}
    assert inv["tomate"] == 2.0 and inv["leche"] == 2.0 and inv["gel"] == 1.0
    # sin descuadre
    assert res["reconciliation"]["warning"] is False
    assert res["warnings"] == []


def test_itemized_apply_updates_store_prices(conn):
    rid = _new_receipt(conn)
    res = svc.apply_receipt(conn, rid, ITEMS_5, store="Alcampo", categories=CATS_5)
    assert res["prices_updated_count"] == 5
    prices = {p["store"]: p["price"] for p in store_svc.list_prices(conn, "tomate")}
    assert prices == {"Alcampo": 1.50}
    for product, expected in [("pan", 0.90), ("leche", 0.95), ("gel", 2.50), ("detergente", 4.20)]:
        assert store_svc.get_price(conn, "Alcampo", product)["price"] == expected
    # sin tienda no se actualizan precios
    rid2 = _new_receipt(conn, path="/tmp/otro.jpg")
    res2 = svc.apply_receipt(conn, rid2, ITEMS_5, categories=CATS_5)
    assert res2["prices_updated_count"] == 0


def test_itemized_with_promotion_total_allocates_proportionally(conn):
    rid = _new_receipt(conn, text="DIA\nTOMATE 2 kg 1.60 3.20\nPRINGLES 1 ud 1.99 1.99\n"
                                   "TOTAL 4.19 EUR\n", path="/tmp/dia.jpg")
    items = [{"product": "tomate", "qty": 2, "unit": "kg", "price": 1.60},
             {"product": "pringles", "qty": 1, "unit": "ud", "price": 1.99}]
    res = svc.apply_receipt(conn, rid, items, store="Dia",
                            categories=["alimentacion", "ocio"], total=4.19)
    assert res["itemized"] is True and res["expenses_count"] == 2
    amounts = [e["amount"] for e in res["expenses"]]
    assert amounts == [2.58, 1.61]
    assert res["expense_total"] == 4.19 == res["total"]
    # reconciliación: líneas 5.19 vs total declarado/pagado 4.19 → >2 %
    rec = res["reconciliation"]
    assert rec["lines_total"] == 5.19 and rec["paid_total"] == 4.19
    assert rec["declared_total"] == 4.19 and rec["warning"] is True
    assert rec["method"] == "proportional"
    assert rec["difference"] == 1.0 and rec["difference_pct"] == 23.87
    assert len(res["warnings"]) == 1 and "difiere" in res["warnings"][0]
    # el pagado queda reflejado y detectable: suma de gastos == total pagado
    assert round(sum(e["amount"] for e in exp_svc.list_expenses(conn)), 2) == 4.19
    parsed = json.loads(svc.get_receipt(conn, rid)["parsed_json"])
    assert round(sum(p["expense_amount"] for p in parsed), 2) == 4.19


def test_warning_threshold_2_percent(conn):
    # 9.81 vs TOTAL 10.00 → 1.9 % → NO warning
    rid = _new_receipt(conn, text="TIENDA\nTOTAL 10.00 EUR\n", path="/tmp/a.jpg")
    res = svc.apply_receipt(conn, rid, [{"product": "x", "qty": 1, "price": 9.81}],
                            store="Tienda", categories=["alimentacion"])
    assert res["reconciliation"]["difference_pct"] == 1.9
    assert res["reconciliation"]["warning"] is False and res["warnings"] == []
    # 9.79 vs 10.00 → 2.1 % → warning
    rid2 = _new_receipt(conn, text="TIENDA\nTOTAL 10.00 EUR\n", path="/tmp/b.jpg")
    res2 = svc.apply_receipt(conn, rid2, [{"product": "y", "qty": 1, "price": 9.79}],
                             store="Tienda", categories=["alimentacion"])
    assert res2["reconciliation"]["difference_pct"] == 2.1
    assert res2["reconciliation"]["warning"] is True
    assert res2["warnings"] and "2.1%" in res2["warnings"][0]
    # el gasto aplicado es el total declarado? No: paid_total = líneas; aviso no bloquea
    assert res2["expenses"][0]["amount"] == 9.79


def test_legacy_mode_without_categories_still_single_expense(conn):
    rid = _new_receipt(conn, path="/tmp/legacy.jpg")
    res = svc.apply_receipt(conn, rid, ITEMS_5, store="Alcampo")
    assert res["itemized"] is False
    assert res["expenses_count"] == 1
    assert res["expense"]["amount"] == 12.50
    assert res["expense"]["description"] is None
    assert res["expense"]["category"] == "alimentacion"
    assert res["expense"]["receipt_id"] == rid
    assert len(res["expenses"]) == 1
    parsed = json.loads(svc.get_receipt(conn, rid)["parsed_json"])
    assert all("category" not in p for p in parsed)  # parsed_json legacy intacto
    # auto-precio sí se aplica también en legacy (aditivo)
    assert res["prices_updated_count"] == 5


def test_legacy_total_override_keeps_working(conn):
    rid = _new_receipt(conn, text="DIA\nTOTAL 40.63 EUR\n", path="/tmp/dia2.jpg")
    items = [{"product": "tomate", "qty": 2, "price": 1.6},
             {"product": "pringles", "qty": 1, "price": 1.99}]
    res = svc.apply_receipt(conn, rid, items, store="Dia", total=4.19)
    assert res["itemized"] is False
    assert res["expense"]["amount"] == 4.19
    assert res["total"] == 4.19
    assert res["reconciliation"]["warning"] is True


def test_itemized_rejects_invalid_categories_and_reapply(conn):
    rid = _new_receipt(conn, path="/tmp/c.jpg")
    with pytest.raises(ValueError):
        svc.apply_receipt(conn, rid, ITEMS_5, categories=["uno"])
    assert svc.get_receipt(conn, rid)["applied"] is False
    svc.apply_receipt(conn, rid, ITEMS_5, categories=CATS_5)
    with pytest.raises(ValueError, match="ya fue aplicado"):
        svc.apply_receipt(conn, rid, ITEMS_5, categories=CATS_5)
    assert len(exp_svc.list_expenses(conn)) == 5


def test_parse_items_categories_via_items_without_flag_is_legacy(conn):
    """Categorías dentro de items sin --categories → modo legacy (compat)."""
    rid = _new_receipt(conn, path="/tmp/d.jpg")
    items = [{"product": "tomate", "qty": 1, "price": 2.0, "category": "alimentacion"}]
    res = svc.apply_receipt(conn, rid, items, store="T")
    assert res["itemized"] is False and res["expenses_count"] == 1
