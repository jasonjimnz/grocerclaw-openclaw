"""T49 (ola 6): price watch (alertas de precio) + best-value por unidad."""
from __future__ import annotations

import json
import sqlite3

import pytest

from grocerclaw import db as db_mod
from grocerclaw.services import actions as actions_svc
from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import receipts as rec_svc
from grocerclaw.services import stores as svc


# --- watch add / list / remove --------------------------------------------

def test_watch_add_list_remove(conn):
    w = svc.watch_add(conn, "Tomate", "lt", 1.50, store="Lidl")
    assert w["product"] == "Tomate" and w["store"] == "Lidl"
    assert w["operator"] == "lt" and w["threshold"] == 1.5
    assert w["active"] is True and w["triggered"] is False
    assert w["last_triggered_at"] is None
    listed = svc.watch_list(conn)
    assert len(listed) == 1 and listed[0]["id"] == w["id"]
    # upsert por producto+store (case-insensitive): actualiza y resetea estado
    w2 = svc.watch_add(conn, "tomate", "gt", 2.00, store="lidl")
    assert w2["id"] == w["id"] and w2["operator"] == "gt"
    assert w2["threshold"] == 2.0 and w2["store"] == "Lidl"
    assert len(svc.watch_list(conn)) == 1
    # mismo producto sin store → watch distinto (global)
    w3 = svc.watch_add(conn, "tomate", "lt", 1.20)
    assert w3["id"] != w["id"] and w3["store"] is None
    assert len(svc.watch_list(conn)) == 2
    # remove de tienda concreta y global
    r1 = svc.watch_remove(conn, "tomate", store="Lidl")
    assert r1["removed"] == 1 and r1["product"] == "tomate"
    assert [w["store"] for w in svc.watch_list(conn)] == [None]
    r2 = svc.watch_remove(conn, "TOMATE")
    assert r2["removed"] == 1
    assert svc.watch_list(conn) == []
    with pytest.raises(ValueError, match="No hay watch"):
        svc.watch_remove(conn, "tomate")


def test_watch_validation(conn):
    with pytest.raises(ValueError):
        svc.watch_add(conn, "  ", "lt", 1.0)
    with pytest.raises(ValueError):
        svc.watch_add(conn, "tomate", "eq", 1.0)
    with pytest.raises(ValueError):
        svc.watch_add(conn, "tomate", "lt", -1)
    with pytest.raises(ValueError):
        svc.watch_add(conn, "tomate", "lt", float("nan"))


def test_watch_list_shows_last_price_when_not_triggered(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    w = svc.watch_add(conn, "tomate", "lt", 1.50)
    w2 = svc.watch_add(conn, "tomate", "gt", 5.00, store="Mercadona")
    by_id = {x["id"]: x for x in svc.watch_list(conn)}
    assert by_id[w["id"]]["triggered"] is False
    assert by_id[w["id"]]["last_price"] == 1.9
    assert by_id[w["id"]]["last_store"] == "Mercadona"
    assert by_id[w2["id"]]["last_price"] == 1.9
    assert by_id[w2["id"]]["last_store"] == "Mercadona"


# --- trigger al actualizar precio -----------------------------------------

def test_set_price_triggers_lt_watch_and_logs(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    w = svc.watch_add(conn, "tomate", "lt", 1.50, store="Mercadona")
    # 1.60 no dispara; 1.40 sí
    svc.set_price(conn, "Mercadona", "tomate", 1.60, unit="kg")
    listed = svc.watch_list(conn)[0]
    assert listed["triggered"] is False and listed["last_triggered_at"] is None
    assert actions_svc.list_log(conn, kind="price_alert") == []
    svc.set_price(conn, "Mercadona", "tomate", 1.40, unit="kg")
    listed = svc.watch_list(conn)[0]
    assert listed["triggered"] is True
    assert listed["last_triggered_at"] is not None
    assert listed["last_price"] == 1.40 and listed["last_store"] == "Mercadona"
    log = actions_svc.list_log(conn, kind="price_alert")
    assert len(log) == 1
    entry = log[0]
    assert entry["payload"]["product"] == "tomate"
    assert entry["payload"]["store"] == "Mercadona"
    assert entry["payload"]["price"] == 1.40
    assert entry["payload"]["operator"] == "lt"
    assert entry["payload"]["threshold"] == 1.50
    assert entry["payload"]["reversible"] is False
    assert entry["payload"]["severity"] == "info"
    assert entry["payload"]["watch_id"] == w["id"]
    # actualizar 1.55 no dispara de nuevo ni cambia el último disparo
    svc.set_price(conn, "Mercadona", "tomate", 1.55, unit="kg")
    assert len(actions_svc.list_log(conn, kind="price_alert")) == 1
    assert svc.watch_list(conn)[0]["last_price"] == 1.40


def test_gt_watch_and_store_scoping(conn):
    svc.set_price(conn, "Mercadona", "aceite", 5.20, unit="l")
    w_gt = svc.watch_add(conn, "aceite", "gt", 5.00)
    w_lidl = svc.watch_add(conn, "aceite", "lt", 4.00, store="Lidl")
    # precio en Mercadona 5,50 dispara el global gt, NO el watch de Lidl
    svc.set_price(conn, "Mercadona", "aceite", 5.50, unit="l")
    by_id = {x["id"]: x for x in svc.watch_list(conn)}
    assert by_id[w_gt["id"]]["triggered"] is True
    assert by_id[w_gt["id"]]["last_price"] == 5.50
    assert by_id[w_lidl["id"]]["triggered"] is False
    # precio en Lidl 3,90 dispara el de Lidl (y también el global lt si lo hubiera)
    svc.set_price(conn, "Lidl", "aceite", 3.90, unit="l")
    by_id = {x["id"]: x for x in svc.watch_list(conn)}
    assert by_id[w_lidl["id"]]["triggered"] is True
    assert by_id[w_lidl["id"]]["last_price"] == 3.9
    assert by_id[w_lidl["id"]]["last_store"] == "Lidl"
    # el watch global gt no se re-dispara por un precio que no cumple gt
    log = actions_svc.list_log(conn, kind="price_alert")
    assert [e["payload"]["store"] for e in log] == ["Lidl", "Mercadona"]


def test_watch_edge_threshold_strict_and_other_product(conn):
    w = svc.watch_add(conn, "pan", "lt", 1.00)
    svc.set_price(conn, "Mercadona", "pan", 1.00)  # igual al umbral: lt estricto
    assert svc.watch_list(conn)[0]["triggered"] is False
    svc.set_price(conn, "Mercadona", "arroz", 0.10)  # otro producto
    assert svc.watch_list(conn)[0]["triggered"] is False
    svc.set_price(conn, "Mercadona", "pan", 0.99)
    assert svc.watch_list(conn)[0]["triggered"] is True
    assert svc.watch_list(conn)[0]["id"] == w["id"]
    # watch gt exactamente en el umbral tampoco dispara
    wg = svc.watch_add(conn, "sal", "gt", 2.00)
    svc.set_price(conn, "Mercadona", "sal", 2.00)
    assert next(x for x in svc.watch_list(conn) if x["id"] == wg["id"])["triggered"] is False
    svc.set_price(conn, "Mercadona", "sal", 2.01)
    assert next(x for x in svc.watch_list(conn) if x["id"] == wg["id"])["triggered"] is True


def test_receipt_apply_updates_price_and_triggers_watch(conn):
    w = svc.watch_add(conn, "tomate", "lt", 1.50, store="Lidl")
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
            ("/tmp/t49.png", "TOTAL 1.40 EUR"))
        rid = int(cur.lastrowid)
    rec_svc.apply_receipt(
        conn, rid,
        [{"product": "tomate", "qty": 1, "unit": "kg", "price": 1.40,
          "category": "alimentacion"}],
        store="Lidl", categories=["alimentacion"])
    listed = svc.watch_list(conn)[0]
    assert listed["id"] == w["id"] and listed["triggered"] is True
    assert listed["last_price"] == 1.40 and listed["last_store"] == "Lidl"
    assert len(actions_svc.list_log(conn, kind="price_alert")) == 1


# --- alerts + digest -------------------------------------------------------

def test_alerts_and_digest_include_triggered_price_alert(conn):
    svc.watch_add(conn, "tomate", "lt", 1.50)
    svc.set_price(conn, "Mercadona", "tomate", 1.40, unit="kg")
    al = alerts_svc.alerts(conn, on="2026-12-19")
    assert al["counts"]["price_alert"] == 1
    pa = [a for a in al["alerts"] if a["type"] == "price_alert"]
    assert len(pa) == 1
    a = pa[0]
    assert a["severity"] == "info" and a["reversible"] is False
    assert a["product"] == "tomate" and a["store"] == "Mercadona"
    assert a["price"] == 1.40 and a["threshold"] == 1.50 and a["operator"] == "lt"
    assert a["triggered_at"] and a["watch_id"]
    assert "Alerta de precio" in a["message"] and "1.40" in a["message"]
    dg = digest_svc.morning(conn, on="2026-12-19")
    assert "price_alerts" in dg["sections"]
    assert dg["price_alerts"]["count"] == 1
    line = next(l for l in dg["text"].splitlines() if l.startswith("🏷️ Precio"))
    assert "tomate" in line and "Mercadona" in line
    assert "1,40 €" in line and "< 1,50 €" in line
    assert all(len(l) < 300 for l in dg["text"].splitlines())
    # sin disparo no hay sección ni alerta
    svc.watch_remove(conn, "tomate")
    dg2 = digest_svc.morning(conn, on="2026-12-19")
    assert "price_alerts" not in dg2["sections"]
    al2 = alerts_svc.alerts(conn, on="2026-12-19")
    assert al2["counts"]["price_alert"] == 0


# --- best value ------------------------------------------------------------

def test_best_value_kg_and_tie(conn):
    svc.set_price(conn, "Mercadona", "tomate", 2.70, unit="kg", size=1.5)  # 1.80/kg
    svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")             # 1.50/kg
    svc.set_price(conn, "Ahorramas", "tomate", 1.50, unit="kg")           # 1.50/kg
    bv = svc.best_value(conn, "tomate")
    assert bv["product"] == "tomate" and bv["unit"] == "kg"
    assert bv["best"]["store"] == "Alcampo"  # empate → tienda id menor
    assert bv["best"]["unit"] == "kg" and bv["best"]["price_per_unit"] == 1.5
    assert bv["runner_up"]["store"] == "Ahorramas"
    assert bv["runner_up"]["price_per_unit"] == 1.5
    assert bv["spread_pct"] == 0.0
    assert bv["unit_mismatch"] is False
    assert bv["as_of"] and "T" in bv["as_of"]
    assert bv["offers_count"] == 3
    # con un solo precio runner_up/spread_pct null
    svc.set_price(conn, "Lidl", "leche", 0.95, unit="ud")
    one = svc.best_value(conn, "leche")
    assert one["runner_up"] is None and one["spread_pct"] is None
    assert one["best"]["price_per_unit"] == 0.95 and one["best"]["unit"] == "ud"


def test_best_value_normalizes_l_ml_and_ud(conn):
    svc.set_price(conn, "Mercadona", "aceite", 1.90, unit="ml", size=500)  # 3.80/l
    svc.set_price(conn, "Carrefour", "aceite", 3.20, unit="l")             # 3.20/l
    bv = svc.best_value(conn, "aceite")
    assert bv["unit"] == "l" and bv["best"]["store"] == "Carrefour"
    assert bv["best"]["price_per_unit"] == 3.2
    assert bv["runner_up"]["store"] == "Mercadona"
    assert bv["runner_up"]["price_per_unit"] == 3.8
    assert bv["runner_up"]["unit"] == "l"
    assert bv["spread_pct"] == 18.75
    svc.set_price(conn, "Alcampo", "huevos", 4.20, unit="ud", size=6)      # 0.70/ud
    svc.set_price(conn, "Mercadona", "huevos", 0.95, unit="ud")            # 0.95/ud
    eggs = svc.best_value(conn, "huevos")
    assert eggs["best"]["store"] == "Alcampo" and eggs["best"]["price_per_unit"] == 0.7
    assert eggs["spread_pct"] == 35.71


def test_best_value_unit_mismatch_groups(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    svc.set_price(conn, "Lidl", "tomate", 1.00, unit="ud")
    bv = svc.best_value(conn, "tomate")
    assert bv["unit_mismatch"] is True
    assert any("unit_mismatch" in w for w in bv["warnings"])
    assert [g["unit"] for g in bv["groups"]] == ["kg", "ud"]
    kg = next(g for g in bv["groups"] if g["unit"] == "kg")
    ud = next(g for g in bv["groups"] if g["unit"] == "ud")
    assert kg["best"]["store"] == "Alcampo" and kg["best"]["price_per_unit"] == 1.5
    assert kg["runner_up"]["store"] == "Mercadona"
    assert ud["best"]["store"] == "Lidl" and ud["runner_up"] is None
    assert bv["best"]["store"] == "Alcampo"  # grupo con más ofertas (kg)


def test_best_value_missing_unit_compares_direct_with_warning(conn):
    svc.set_price(conn, "Mercadona", "misterio", 2.00, unit="ud")
    svc.set_price(conn, "Lidl", "misterio", 1.50, unit="ud")
    # forzamos unidad vacía en una fila (sin unidad reconocible)
    with conn:
        conn.execute("UPDATE prices SET unit = '' WHERE product = 'misterio' "
                     "AND store_id = (SELECT id FROM stores WHERE name='Mercadona')")
    bv = svc.best_value(conn, "misterio")
    assert any("unit_missing" in w for w in bv["warnings"])
    assert any("precio directo" in w for w in bv["warnings"])
    assert bv["best"]["store"] == "Lidl" and bv["best"]["price_per_unit"] == 1.5
    assert bv["runner_up"]["store"] == "Mercadona"
    assert bv["runner_up"]["price_per_unit"] == 2.0


def test_best_value_all_products_and_errors(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    svc.set_price(conn, "Lidl", "leche", 0.95, unit="ud")
    allb = svc.best_value(conn)
    assert allb["count"] == 2
    by = {p["product"]: p for p in allb["products"]}
    assert set(by) == {"tomate", "leche"}
    assert by["tomate"]["best"]["store"] == "Alcampo"
    assert by["leche"]["best"]["store"] == "Lidl"
    assert allb["as_of"]
    with pytest.raises(ValueError, match="No hay precios"):
        svc.best_value(conn, "inexistente")
    with pytest.raises(ValueError):
        svc.best_value(conn, "  ")


def test_format_best_value_table(conn):
    svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    bv = svc.best_value(conn, "tomate")
    txt = svc.format_best_value_table(bv)
    assert "Mejor valor por unidad" in txt
    assert "tomate" in txt and "Alcampo" in txt and "1.50 €/kg" in txt
    assert "Mercadona" in txt and "spread" in txt
    all_txt = svc.format_best_value_table(svc.best_value(conn))
    assert "tomate" in all_txt


# --- migración idempotente -------------------------------------------------

def test_migration_creates_price_watches_idempotent(tmp_path):
    old = tmp_path / "old.db"
    raw = sqlite3.connect(old)
    raw.executescript("""
        CREATE TABLE stores (id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
        CREATE TABLE prices (store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
            product TEXT NOT NULL COLLATE NOCASE,
            price REAL NOT NULL,
            unit TEXT NOT NULL DEFAULT 'ud',
            size REAL NOT NULL DEFAULT 1,
            unit_price REAL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            PRIMARY KEY (store_id, product));
        INSERT INTO stores(id, name) VALUES (1, 'Mercadona');
        INSERT INTO prices(store_id, product, price, unit, unit_price) VALUES (1, 'tomate', 1.90, 'kg', 1.90);
    """)
    raw.commit()
    raw.close()
    for _ in range(2):
        c = db_mod.open_db(old)
        try:
            tables = {r[0] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            assert "price_watches" in tables
            assert c.execute("SELECT COUNT(*) FROM prices").fetchone()[0] == 1
            if _ == 1:
                svc.watch_add(c, "tomate", "lt", 1.50)
                assert len(svc.watch_list(c)) == 1
        finally:
            c.close()


# --- CLI -------------------------------------------------------------------

def test_cli_price_watch_and_best_value(cli):
    code, out = cli("price", "watch", "add", "--product", "tomate",
                    "--lt", "1.50", "--store", "Mercadona")
    assert code == 0 and out["watch"]["product"] == "tomate"
    assert out["watch"]["operator"] == "lt" and out["watch"]["store"] == "Mercadona"
    code, out = cli("price", "watch", "add", "--product", "leche", "--gt", "2")
    assert code == 0 and out["watch"]["operator"] == "gt"
    code, out = cli("price", "watch", "list")
    assert code == 0 and out["count"] == 2
    by = {w["product"]: w for w in out["watches"]}
    assert by["tomate"]["triggered"] is False
    assert by["leche"]["triggered"] is False
    # price set dispara el watch
    code, _ = cli("price", "set", "Mercadona", "tomate", "1.40", "--unit", "kg")
    assert code == 0
    code, out = cli("price", "watch", "list")
    tom = next(w for w in out["watches"] if w["product"] == "tomate")
    assert tom["triggered"] is True and tom["last_price"] == 1.40
    assert tom["last_store"] == "Mercadona"
    code, al = cli("alerts", "--on", "2026-12-19")
    assert code == 0 and al["counts"]["price_alert"] == 1
    code, dg = cli("digest", "morning", "--on", "2026-12-19")
    assert code == 0 and "price_alerts" in dg["sections"]
    assert "Alerta de precio" not in dg["text"]  # línea usa 🏷️ Precio
    assert "🏷️ Precio tomate en Mercadona" in dg["text"]
    code, rm = cli("price", "watch", "remove", "--product", "tomate")
    assert code == 0 and rm["removed"] == 1
    code, out = cli("price", "watch", "list")
    assert out["count"] == 1
    code, err = cli("price", "watch", "remove", "--product", "nada")
    assert code == 1 and "No hay watch" in err["error"]
    # best-value --json
    cli("price", "set", "Alcampo", "tomate", "1.30", "--unit", "kg")
    code, bv = cli("price", "compare", "--best-value", "--json", "tomate")
    assert code == 0 and bv["product"] == "tomate"
    assert bv["best"]["store"] == "Alcampo"
    assert bv["runner_up"]["store"] == "Mercadona"
    code, allv = cli("price", "compare", "--best-value", "--json")
    assert code == 0 and allv["count"] >= 1
    # compare sin producto y sin best-value → error
    code, err = cli("price", "compare")
    assert code == 1 and "producto" in err["error"].lower()
