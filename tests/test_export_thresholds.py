"""T35: export CSV plano por tabla + umbrales de stock por producto."""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from grocerclaw import db as db_mod
from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import backup as backup_svc
from grocerclaw.services import cart as cart_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import receipts as rec_svc
from grocerclaw.services import settings as settings_svc
from grocerclaw.services import stores as store_svc

PLANNED_EXPENSES = ["id", "date", "store", "product", "qty", "unit",
                    "unit_price", "total", "category", "parent", "source",
                    "receipt_id"]
PLANNED_INVENTORY = ["product", "store", "qty", "unit", "threshold",
                     "expires_on", "best_price", "last_updated"]


def _seed(conn):
    # Precios / inventario / umbral por producto
    store_svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    store_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    inv_svc.set_quantity(conn, "tomate", 2, unit="kg", expires_on="2026-12-20")
    inv_svc.set_threshold(conn, "tomate", 2.5)
    inv_svc.set_quantity(conn, "sal", 0, unit="ud")
    inv_svc.set_threshold(conn, "sal", 0)
    # Recibo itemizado → gasto con producto/qty/unidad/precio y parsed_json
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, date) VALUES (?, ?)",
            ("/tmp/r.png", "2026-12-15"))
        rid = int(cur.lastrowid)
    rec_svc.apply_receipt(
        conn, rid,
        [{"product": "leche", "qty": 2, "unit": "l", "price": 0.95,
          "size": 1, "category": "lacteos"}],
        store="Mercadona", categories=["lacteos"])
    # Gasto manual legacy (sin qty/unidad/precio de recibo)
    exp_svc.add_expense(conn, 5.0, store="Lidl", category="alimentacion",
                        description="compra suelta", created_at="2026-12-16 09:30:00")
    # Objetivo con subcategoría (parent)
    goals_svc.set_goal(conn, "Lácteos", 50, "month", category="lacteos")
    # Carrito y viaje
    cart_svc.add_item(conn, "pan", quantity=1, unit="ud", price=0.90,
                      store="Mercadona", purpose="desayuno")
    # setting con valor JSON (debe aplanarse, 0 JSON en CSV)
    settings_svc.set_setting(conn, "category_tree",
                             json.dumps({"alimentacion": ["lacteos", "bebida"]}))
    settings_svc.set_setting(conn, "low_stock_threshold", "1.5")
    return rid


# --- export CSV plano ------------------------------------------------------

def test_export_csv_planned_columns_flat_and_bom(conn, tmp_path):
    rid = _seed(conn)
    out = tmp_path / "csv"
    res = backup_svc.export_db(conn, fmt="csv", out_dir=out)
    counts = backup_svc.table_counts(conn)
    assert res["format"] == "csv" and res["counts"] == counts
    assert Path(res["manifest_csv"]).is_file()
    # todos los CSV con BOM UTF-8 (Excel)
    for p in out.glob("*.csv"):
        assert p.read_bytes()[:3] == b"\xef\xbb\xbf", p.name
    # columnas planificadas exactas
    with (out / "expenses.csv").open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == PLANNED_EXPENSES
        exp = {r["product"]: r for r in reader}
    with (out / "inventory.csv").open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == PLANNED_INVENTORY
        inv = {r["product"]: r for r in reader}
    # gasto itemizado enriquecido desde recibo (sin JSON)
    leche = exp["leche"]
    assert leche["store"] == "Mercadona" and leche["qty"] == "2.0"
    assert leche["unit"] == "l" and leche["unit_price"] == "0.95"
    assert leche["total"] == "1.9" and leche["category"] == "lacteos"
    assert leche["parent"] == "alimentacion" and leche["source"] == "receipt"
    assert leche["receipt_id"] == str(rid)
    assert len(leche["date"]) == 19 and "T" in leche["date"]
    manual = exp["compra suelta"]
    assert manual["qty"] == "" and manual["unit"] == "" and manual["unit_price"] == ""
    assert manual["total"] == "5.0" and manual["parent"] == "alimentacion"
    assert manual["date"] == "2026-12-16T09:30:00"
    # inventario: tienda/precio unitario más barato, umbral y fechas ISO
    tom = inv["tomate"]
    assert tom["store"] == "Alcampo" and tom["qty"] == "2.0"
    assert tom["unit"] == "kg" and tom["threshold"] == "2.5"
    assert tom["expires_on"] == "2026-12-20" and tom["best_price"] == "1.5"
    assert "T" in tom["last_updated"]
    assert inv["leche"]["threshold"] == ""
    assert inv["sal"]["threshold"] == "0.0"
    # goals con parent; receipts sin ocr/parsed; action_log sin payload_json
    with (out / "goals.csv").open(encoding="utf-8-sig", newline="") as fh:
        goals = list(csv.DictReader(fh))
    assert goals[0]["name"] == "Lácteos" and goals[0]["parent"] == "alimentacion"
    with (out / "receipts.csv").open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == backup_svc.PLANNED_COLUMNS["receipts"]
        assert "ocr_text" not in reader.fieldnames
        assert "parsed_json" not in reader.fieldnames
        rec = list(reader)[0]
    assert rec["id"] == str(rid) and rec["store"] == "Mercadona"
    assert rec["items_count"] == "1" and rec["date"] == "2026-12-15"
    with (out / "action_log.csv").open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == ["id", "kind", "created", "undone"]
        kinds = [r["kind"] for r in reader]
    assert "receipt_apply" in kinds
    # settings con JSON se aplana: sin llaves ni corchetes
    with (out / "settings.csv").open(encoding="utf-8-sig", newline="") as fh:
        settings = {r["key"]: r["value"] for r in csv.DictReader(fh)}
    assert "{" not in settings["category_tree"] and "[" not in settings["category_tree"]
    assert "lacteos" in settings["category_tree"]
    # 0 campos JSON/ blob en todos los CSV
    for p in out.glob("*.csv"):
        if p.name == "manifest.csv":
            continue
        with p.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            cols = next(reader)
            assert not any(c.endswith("_json") or c in ("ocr_text", "parsed_json")
                           for c in cols), (p.name, cols)
            for row in reader:
                for cell in row:
                    s = cell.strip()
                    assert not (s.startswith("{") or s.startswith("[")), (p.name, cell[:80])


def test_export_manifest_csv_and_all_idempotent_readonly(conn, tmp_path, cli):
    _seed(conn)
    out = tmp_path / "all"
    before_counts = backup_svc.table_counts(conn)
    before_exp = exp_svc.list_expenses(conn, limit=100)
    before_inv = inv_svc.list_inventory(conn)
    res = backup_svc.export_all(conn, out_dir=out)
    assert res["scope"] == "all" and res["format"] == "csv"
    assert Path(res["manifest_csv"]).is_file()
    with (out / "manifest.csv").open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == ["tabla", "filas", "sha256", "generado"]
        mrows = list(reader)
    assert len(mrows) == len(before_counts)
    by_table = {r["tabla"]: r for r in mrows}
    for table, n in before_counts.items():
        p = out / f"{table}.csv"
        assert by_table[table]["filas"] == str(n)
        assert by_table[table]["sha256"] == hashlib.sha256(p.read_bytes()).hexdigest()
        assert by_table[table]["generado"].endswith("Z")
    # export read-only: DB lógica intacta
    assert backup_svc.table_counts(conn) == before_counts
    assert exp_svc.list_expenses(conn, limit=100) == before_exp
    assert inv_svc.list_inventory(conn) == before_inv
    # idempotente: segunda pasada sobrescribe; CSV de datos idénticos
    data_sha = {t: by_table[t]["sha256"] for t in before_counts}
    res2 = backup_svc.export_all(conn, out_dir=out)
    assert res2["counts"] == before_counts
    for t, sha in data_sha.items():
        assert hashlib.sha256((out / f"{t}.csv").read_bytes()).hexdigest() == sha, t
    # CLI export all --out dir
    out_cli = tmp_path / "cli_all"
    code, cres = cli("export", "all", "--out", str(out_cli))
    assert code == 0 and cres["scope"] == "all"
    assert (out_cli / "manifest.csv").is_file()
    assert (out_cli / "expenses.csv").is_file() and (out_cli / "inventory.csv").is_file()
    assert cres["counts"] == before_counts
    # export JSON sigue disponible (compatibilidad T25)
    jout = tmp_path / "json"
    code, jres = cli("export", "--format", "json", "--out", str(jout))
    assert code == 0 and jres["format"] == "json"
    assert (jout / "manifest.json").is_file()


def test_export_csv_empty_tables_have_headers_only(conn, tmp_path):
    out = tmp_path / "empty"
    res = backup_svc.export_all(conn, out_dir=out)
    for table in ("expenses", "inventory", "prices", "goals", "receipts",
                  "trips", "cart", "settings", "action_log"):
        assert res["counts"][table] == 0
        with (out / f"{table}.csv").open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))
        assert len(rows) == 1 and rows[0] == backup_svc.PLANNED_COLUMNS[table]


# --- umbrales de stock por producto ---------------------------------------

def test_inventory_threshold_service_and_cli(conn, cli):
    inv_svc.set_quantity(conn, "leche", 1.5, unit="ud")
    inv_svc.set_quantity(conn, "sal", 2, unit="ud")
    assert inv_svc.get_item(conn, "leche")["threshold"] is None
    r = inv_svc.set_threshold(conn, "LECHE", 2)
    assert r["threshold"] == 2.0 and r["quantity"] == 1.5
    # ajustar/set_quantity preserva el umbral
    inv_svc.adjust(conn, "leche", 0.5)
    assert inv_svc.get_item(conn, "leche")["threshold"] == 2.0
    inv_svc.set_quantity(conn, "leche", 1.0)
    assert inv_svc.get_item(conn, "leche")["threshold"] == 2.0
    r0 = inv_svc.set_threshold(conn, "sal", 0)
    assert r0["threshold"] == 0.0
    assert inv_svc.clear_threshold(conn, "sal")["threshold"] is None
    with pytest.raises(ValueError):
        inv_svc.set_threshold(conn, "leche", -1)
    with pytest.raises(ValueError):
        inv_svc.set_threshold(conn, "inexistente", 2)
    with pytest.raises(ValueError):
        inv_svc.set_threshold(conn, "leche", float("nan"))
    with pytest.raises(ValueError):
        inv_svc.clear_threshold(conn, "inexistente")
    # CLI
    code, out = cli("inv", "threshold", "leche", "2")
    assert code == 0 and out["item"]["threshold"] == 2.0
    code, out = cli("inv", "threshold", "sal", "0")
    assert code == 0 and out["item"]["threshold"] == 0.0
    code, out = cli("inv", "list")
    by = {i["product"]: i for i in out["items"]}
    assert by["leche"]["threshold"] == 2.0 and by["sal"]["threshold"] == 0.0
    code, out = cli("inv", "threshold", "sal", "--clear")
    assert code == 0 and out["item"]["threshold"] is None
    code, out = cli("inv", "threshold", "sal")
    assert code == 1 and "umbral" in out["error"].lower()


def test_inventory_threshold_migration_old_db(tmp_path):
    old = tmp_path / "old.db"
    raw = sqlite3.connect(old)
    raw.executescript("""
        CREATE TABLE inventory (
            product TEXT PRIMARY KEY COLLATE NOCASE,
            quantity REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL DEFAULT 'ud',
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            expires_on TEXT);
        INSERT INTO inventory(product, quantity, unit) VALUES ('sal', 1, 'ud');
    """)
    raw.commit()
    raw.close()
    c = db_mod.open_db(old)
    try:
        item = inv_svc.get_item(c, "sal")
        assert item["quantity"] == 1.0 and item["threshold"] is None
        inv_svc.set_threshold(c, "sal", 3)
        assert inv_svc.get_item(c, "sal")["threshold"] == 3.0
    finally:
        c.close()
    c2 = db_mod.open_db(old)  # idempotente
    try:
        assert inv_svc.get_item(c2, "sal")["threshold"] == 3.0
    finally:
        c2.close()


def test_low_stock_uses_product_thresholds(conn):
    inv_svc.set_quantity(conn, "sal", 0, unit="ud")
    inv_svc.set_threshold(conn, "sal", 0)          # nunca avisa (ni agotado)
    inv_svc.set_quantity(conn, "leche", 1.5, unit="ud")
    inv_svc.set_threshold(conn, "leche", 2)        # warning a <2 (global 1.0 sería info)
    inv_svc.set_quantity(conn, "arroz", 0.5, unit="kg")  # sin umbral → global 1.0
    inv_svc.set_quantity(conn, "aceite", 5.0, unit="l")
    inv_svc.set_threshold(conn, "aceite", 4)       # 5 > 4 → info (oculto por defecto)
    out = inv_svc.low_stock(conn) if False else alerts_svc.low_stock(conn)
    names = [a["product"] for a in out]
    assert "sal" not in names
    assert names == ["arroz", "leche"]  # qty asc dentro de warning
    by = {a["product"]: a for a in out}
    assert by["leche"]["severity"] == "warning"
    assert by["leche"]["threshold"] == 2.0
    assert by["leche"]["threshold_source"] == "product"
    assert "umbral 2.0" in by["leche"]["message"]
    assert by["arroz"]["severity"] == "warning"
    assert by["arroz"]["threshold"] == 1.0
    assert by["arroz"]["threshold_source"] == "global"
    # show_info incluye aceite con su umbral de producto; sal sigue fuera
    full = alerts_svc.low_stock(conn, show_info=True)
    assert [a["product"] for a in full] == ["arroz", "leche", "aceite"]
    ace = next(a for a in full if a["product"] == "aceite")
    assert ace["severity"] == "info" and ace["threshold"] == 4.0
    assert "sal" not in [a["product"] for a in full]
    # cambiar el global no afecta a productos con umbral propio
    settings_svc.set_setting(conn, "low_stock_threshold", "2.0")
    inv_svc.set_quantity(conn, "pan", 1.0, unit="ud")
    out2 = alerts_svc.low_stock(conn)
    by2 = {a["product"]: a for a in out2}
    assert by2["pan"]["severity"] == "warning"
    assert by2["pan"]["threshold"] == 2.0
    assert by2["pan"]["threshold_source"] == "global"
    assert by2["leche"]["threshold"] == 2.0
    assert by2["leche"]["threshold_source"] == "product"
    assert "sal" not in by2
    # alerts() y digest respetan el umbral 0 (low_stock baja)
    res = alerts_svc.alerts(conn, on="2026-12-17")
    assert "sal" not in [a["product"] for a in res["alerts"]
                         if a["type"] == "low_stock"]
    digest = digest_svc.morning(conn, on="2026-12-17")
    assert "sal" not in [i["product"] for i in digest["low_stock"]["items"]]
    # restaurar al global: sal vuelve a aparecer como crítica
    inv_svc.clear_threshold(conn, "sal")
    names3 = [a["product"] for a in alerts_svc.low_stock(conn)]
    assert "sal" in names3
    sal = next(a for a in alerts_svc.low_stock(conn) if a["product"] == "sal")
    assert sal["severity"] == "critical" and sal["threshold_source"] == "global"
