"""T34: precios unitarios (€/kg, €/l, €/ud), migración y comparación honesta."""
from __future__ import annotations

import sqlite3

import pytest

from grocerclaw import db as db_mod
from grocerclaw.services import receipts as receipts_svc
from grocerclaw.services import stores as svc


# --- normalización de unidades --------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("kg", ("kg", "kg", 1.0)), ("KILOS", ("kg", "kg", 1.0)),
    ("g", ("g", "kg", 0.001)), ("gramos", ("g", "kg", 0.001)),
    ("l", ("l", "l", 1.0)), ("litros", ("l", "l", 1.0)),
    ("ml", ("ml", "l", 0.001)), ("mililitros", ("ml", "l", 0.001)),
    ("ud", ("ud", "ud", 1.0)), ("uds", ("ud", "ud", 1.0)),
    ("u", ("ud", "ud", 1.0)), ("unidades", ("ud", "ud", 1.0)),
    ("docena", ("ud", "ud", 1.0)), ("", ("ud", "ud", 1.0)),
    (None, ("ud", "ud", 1.0)),
])
def test_normalize_unit(raw, expected):
    assert svc.normalize_unit(raw) == expected


def test_compute_unit_price_and_validation():
    assert svc.compute_unit_price(3.20, "l", 1) == ("l", 1.0, 3.2)
    assert svc.compute_unit_price(1.90, "ml", 500) == ("ml", 500.0, 3.8)
    assert svc.compute_unit_price(2.70, "kg", 1.5) == ("kg", 1.5, 1.8)
    assert svc.compute_unit_price(4.20, "ud", 6) == ("ud", 6.0, 0.7)
    assert svc.compute_unit_price(12.0, "docena", 1) == ("ud", 1.0, 12.0)
    with pytest.raises(ValueError):
        svc.compute_unit_price(1.0, "kg", 0)
    with pytest.raises(ValueError):
        svc.compute_unit_price(1.0, "kg", -2)
    with pytest.raises(ValueError):
        svc.compute_unit_price(-1.0, "kg", 1)


# --- set_price / list / get con unidad, tamaño y unit_price ----------------

def test_set_price_unit_size_and_unit_price(conn):
    r = svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg", size=1)
    assert r == {"store": "Mercadona", "product": "tomate", "price": 1.90,
                 "unit": "kg", "size": 1.0, "unit_price": 1.9}
    r2 = svc.set_price(conn, "Carrefour", "tomate", 2.70, unit="kg", size=1.5)
    assert r2["unit"] == "kg" and r2["unit_price"] == 1.8
    r3 = svc.set_price(conn, "Lidl", "aceite", 1.90, unit="ml", size=500)
    assert r3["unit"] == "ml" and r3["unit_price"] == 3.8
    r4 = svc.set_price(conn, "Ahorramas", "aceite", 3.20, unit="l")
    assert r4["unit"] == "l" and r4["unit_price"] == 3.2
    r5 = svc.set_price(conn, "Alcampo", "huevos", 4.20, unit="ud", size=6)
    assert r5["unit_price"] == 0.7
    r6 = svc.set_price(conn, "Alcampo", "misterio", 2.0, unit="docena")
    assert r6["unit"] == "ud" and r6["unit_price"] == 2.0
    p = svc.get_price(conn, "Carrefour", "tomate")
    assert p["price"] == 2.70 and p["size"] == 1.5 and p["unit_price"] == 1.8
    listed = {x["store"]: x for x in svc.list_prices(conn, "tomate")}
    assert listed["Mercadona"]["unit"] == "kg"
    assert listed["Carrefour"]["unit_price"] == 1.8
    with pytest.raises(ValueError):
        svc.set_price(conn, "Mercadona", "x", 1.0, unit="kg", size=0)
    with pytest.raises(ValueError):
        svc.set_price(conn, "Mercadona", "x", -1.0)


# --- comparación honesta por unidad canónica -------------------------------

def test_compare_same_canonical_unit(conn):
    svc.set_price(conn, "Ahorramas", "aceite", 3.20, unit="l", size=1)
    svc.set_price(conn, "Mercadona", "aceite", 1.90, unit="ml", size=500)
    out = svc.compare_prices(conn, "aceite")
    assert out["product"] == "aceite" and out["count"] == 2
    assert out["unit_mismatch"] is False and out["warnings"] == []
    assert out["comparable"] is True and out["unit"] == "l"
    assert len(out["groups"]) == 1
    g = out["groups"][0]
    assert g["canonical_unit"] == "l" and g["count"] == 2
    prices = {p["store"]: p for p in g["prices"]}
    assert prices["Ahorramas"]["unit_price"] == 3.2
    assert prices["Mercadona"]["unit_price"] == 3.8
    assert prices["Ahorramas"]["unit"] == "l"
    assert prices["Mercadona"]["unit"] == "ml" and prices["Mercadona"]["size"] == 500
    assert out["best"]["store"] == "Ahorramas" and out["best"]["unit_price"] == 3.2
    assert prices["Ahorramas"]["best"] is True and prices["Mercadona"]["best"] is False


def test_compare_grams_vs_kilos_is_comparable(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    svc.set_price(conn, "Lidl", "tomate", 0.80, unit="g", size=500)  # 1,60 €/kg
    out = svc.compare_prices(conn, "tomate")
    assert out["unit_mismatch"] is False and out["comparable"] is True
    assert out["unit"] == "kg" and out["best"]["store"] == "Lidl"
    assert out["best"]["unit_price"] == 1.6


def test_compare_unit_mismatch_does_not_compare(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    svc.set_price(conn, "Carrefour", "tomate", 1.50, unit="kg")
    svc.set_price(conn, "Lidl", "tomate", 1.20, unit="ud")
    out = svc.compare_prices(conn, "tomate")
    assert out["unit_mismatch"] is True and out["comparable"] is False
    assert out["best"] is None and out["unit"] is None
    assert any("unit_mismatch" in w for w in out["warnings"])
    assert [g["canonical_unit"] for g in out["groups"]] == ["kg", "ud"]
    kg, ud = out["groups"]
    assert kg["count"] == 2 and kg["best"]["store"] == "Carrefour"
    assert ud["count"] == 1 and ud["best"]["store"] == "Lidl"
    # ningún grupo mezcla unidades canónicas
    assert all(p["canonical_unit"] == "kg" for p in kg["prices"])
    assert all(p["canonical_unit"] == "ud" for p in ud["prices"])


def test_compare_empty_and_validation(conn):
    out = svc.compare_prices(conn, "inexistente")
    assert out["count"] == 0 and out["groups"] == [] and out["best"] is None
    assert out["unit_mismatch"] is False
    with pytest.raises(ValueError):
        svc.compare_prices(conn, "  ")


# --- F4: historial guarda bruto + unitario y alerta compara €/unidad -------

def test_history_keeps_raw_and_unit_price(conn):
    svc.set_price(conn, "Mercadona", "aceite", 3.20, unit="l", size=1)
    svc.set_price(conn, "Mercadona", "aceite", 1.90, unit="ml", size=500)
    hist = svc.price_history(conn, "aceite")
    latest, first = hist["history"]
    assert first["price"] == 3.20 and first["unit_price"] == 3.2
    assert first["unit"] == "l" and first["size"] == 1.0
    assert latest["price"] == 1.90 and latest["unit"] == "ml"
    assert latest["size"] == 500.0 and latest["unit_price"] == 3.8
    # Δ bruto F4 intacto (3,20 → 1,90) y unitario disponible
    assert latest["delta"] == -1.30 and latest["delta_pct"] == -40.63


def test_price_changes_uses_unit_price_and_skips_mixed_units(conn):
    svc.set_price(conn, "Mercadona", "aceite", 3.20, unit="l", size=1)
    svc.set_price(conn, "Mercadona", "aceite", 1.90, unit="ml", size=500)
    changes = svc.price_changes(conn, min_pct=10.0)
    assert len(changes) == 1
    c = changes[0]
    assert c["product"] == "aceite" and c["unit"] == "l"
    assert c["previous_price"] == 3.2 and c["price"] == 3.8
    assert c["delta"] == 0.6 and c["change_pct"] == 18.75
    assert c["direction"] == "up"
    # cambio de unidad canónica (ud → kg) no genera comparación falsa
    svc.set_price(conn, "Lidl", "tomate", 1.0, unit="ud")
    svc.set_price(conn, "Lidl", "tomate", 1.8, unit="kg")
    assert [x for x in svc.price_changes(conn, min_pct=0.0)
            if x["product"] == "tomate"] == []


# --- migración de DB existente sin unit/size/unit_price --------------------

def test_migration_old_prices_without_unit(tmp_path):
    old = tmp_path / "old.db"
    raw = sqlite3.connect(old)
    raw.executescript("""
        CREATE TABLE stores (id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
        CREATE TABLE inventory (product TEXT PRIMARY KEY COLLATE NOCASE,
            quantity REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL DEFAULT 'ud',
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            expires_on TEXT);
        CREATE TABLE prices (store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
            product TEXT NOT NULL COLLATE NOCASE,
            price REAL NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            PRIMARY KEY (store_id, product));
        CREATE TABLE price_history (id INTEGER PRIMARY KEY AUTOINCREMENT,
            store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
            product TEXT NOT NULL COLLATE NOCASE,
            price REAL NOT NULL,
            at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
        INSERT INTO stores(id, name) VALUES (1, 'Mercadona'), (2, 'Lidl');
        INSERT INTO inventory(product, quantity, unit) VALUES ('tomate', 2, 'kg');
        INSERT INTO prices(store_id, product, price) VALUES (1, 'tomate', 1.90), (2, 'gel', 4.20);
        INSERT INTO price_history(store_id, product, price) VALUES
            (1, 'tomate', 1.60), (1, 'tomate', 1.90), (2, 'gel', 4.20);
    """)
    raw.commit()
    raw.close()
    c = db_mod.open_db(old)
    try:
        tom = {r["store"]: r for r in svc.list_prices(c, "tomate")}
        assert tom["Mercadona"]["unit"] == "kg"  # desde inventario
        assert tom["Mercadona"]["size"] == 1.0
        assert tom["Mercadona"]["price"] == 1.90
        assert tom["Mercadona"]["unit_price"] == 1.9
        gel = svc.get_price(c, "Lidl", "gel")
        assert gel["unit"] == "ud" and gel["price"] == 4.20  # sin inventario → ud
        assert gel["unit_price"] == 4.2
        hist = svc.price_history(c, "tomate")["history"]
        assert [h["unit"] for h in hist] == ["kg", "kg"]
        assert [h["unit_price"] for h in hist] == [1.9, 1.6]
        assert svc.price_history(c, "gel")["history"][0]["unit"] == "ud"
    finally:
        c.close()
    # idempotente: reabrir no duplica migración ni altera valores
    c2 = db_mod.open_db(old)
    try:
        assert svc.get_price(c2, "Mercadona", "tomate")["unit_price"] == 1.9
        cols = {r[1] for r in c2.execute("PRAGMA table_info(prices)")}
        assert {"unit", "size", "unit_price"} <= cols
    finally:
        c2.close()


# --- recibos: unit/size por item → precio de tienda -----------------------

def _receipt(conn, text="TOTAL 5.10 EUR"):
    cur = conn.execute(
        "INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)", ("/tmp/a.png", text))
    conn.commit()
    return int(cur.lastrowid)


def test_parse_items_size_and_validation():
    items = receipts_svc.parse_items([
        {"product": "aceite", "qty": 1, "unit": "ml", "price": 1.90, "size": 500},
        {"product": "leche", "qty": 1, "unit": "ud", "price": 0.95},
    ])
    assert items[0]["size"] == 500.0 and items[0]["line_total"] == 1.9
    assert items[1]["size"] == 1.0
    with pytest.raises(ValueError):
        receipts_svc.parse_items([{"product": "x", "qty": 1, "unit": "ud",
                                   "price": 1, "size": 0}])
    with pytest.raises(ValueError):
        receipts_svc.parse_items([{"product": "x", "qty": 1, "unit": "ud",
                                   "price": 1, "size": "abc"}])


def test_apply_receipt_updates_unit_price(conn):
    rid = _receipt(conn, "TOTAL 1.90 EUR")
    res = receipts_svc.apply_receipt(
        conn, rid,
        [{"product": "aceite", "qty": 1, "unit": "ml", "price": 1.90,
          "size": 500, "category": "alimentacion"}],
        store="Mercadona", categories=["alimentacion"])
    assert res["prices_updated_count"] == 1
    upd = res["prices_updated"][0]
    assert upd["unit"] == "ml" and upd["size"] == 500.0
    assert upd["price"] == 1.90 and upd["unit_price"] == 3.8
    p = svc.get_price(conn, "Mercadona", "aceite")
    assert p["price"] == 1.90 and p["unit"] == "ml" and p["unit_price"] == 3.8
    assert svc.get_price(conn, "Mercadona", "aceite")["size"] == 500.0


# --- LLM schema/normalize: size opcional ----------------------------------

def test_llm_normalize_size_default_and_value():
    from grocerclaw.services import llm_extract as svc_llm
    data = {
        "store": "Mercadona", "date": "2026-12-18", "currency": "EUR", "total": 5.10,
        "items": [
            {"product": "aceite", "qty": 1, "unit": "ml", "price": 1.90,
             "size": 500, "category": "alimentacion"},
            {"product": "aceite", "qty": 1, "unit": "l", "price": 3.20,
             "category": "alimentacion"},
            {"product": "agua", "qty": 1, "unit": "ud", "price": 0.5,
             "size": None, "category": None},
        ],
    }
    norm, errors = svc_llm.normalize_extraction(data)
    assert errors == []
    assert [i["size"] for i in norm["items"]] == [500.0, 1.0, 1.0]
    assert svc_llm.RECEIPT_SCHEMA["properties"]["items"]["items"]["properties"]["size"]["type"] == ["number", "null"]
    bad = dict(data, items=[{"product": "x", "qty": 1, "unit": "ud",
                             "price": 1, "size": 0, "category": None}])
    assert any("size" in e for e in svc_llm.validate_extraction(bad))


# --- CLI ------------------------------------------------------------------

def test_cli_price_set_unit_size_and_compare(cli):
    code, out = cli("price", "set", "Mercadona", "aceite", "1.90",
                    "--unit", "ml", "--size", "500")
    assert code == 0
    assert out["price"]["unit"] == "ml" and out["price"]["size"] == 500.0
    assert out["price"]["unit_price"] == 3.8
    code, out = cli("price", "set", "Carrefour", "aceite", "3.20", "--unit", "l")
    assert code == 0 and out["price"]["unit_price"] == 3.2
    code, out = cli("price", "compare", "aceite")
    assert code == 0 and out["unit_mismatch"] is False
    assert out["comparable"] is True and out["unit"] == "l"
    assert out["best"]["store"] == "Carrefour"
    # item ud vs kg → unit_mismatch, sin comparación cruzada
    cli("price", "set", "Mercadona", "tomate", "1.90", "--unit", "kg")
    cli("price", "set", "Lidl", "tomate", "1.50", "--unit", "ud")
    code, out = cli("price", "compare", "tomate")
    assert code == 0 and out["unit_mismatch"] is True
    assert out["comparable"] is False and out["best"] is None
    assert len(out["groups"]) == 2
