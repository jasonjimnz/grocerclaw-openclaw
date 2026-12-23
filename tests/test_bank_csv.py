"""T55 (ola 7): import csv — extracto bancario/billing → gastos (local)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from grocerclaw import db as db_mod
from grocerclaw.services import actions as actions_svc
from grocerclaw.services import bank_csv as svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import stores as store_svc

ROOT = Path(__file__).resolve().parents[1]
ASSET = ROOT / "deploy" / "assets" / "demo" / "t55_bank_mock.csv"


def _snapshot(conn):
    tabs = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tabs}


def _write(tmp_path, name, text, encoding="utf-8"):
    p = tmp_path / name
    p.write_bytes(text.encode(encoding))
    return p


# --- parsing CSV: encoding/separador/cabeceras -----------------------------

def test_asset_mock_csv_detection():
    parsed = svc.load_csv(ASSET)
    assert parsed["encoding"] == "latin-1"
    assert parsed["separator"] == ";"
    assert parsed["column_map"]["date"] == "Fecha"
    assert parsed["column_map"]["amount"] == "Importe"
    assert parsed["column_map"]["description"] == "Concepto"
    assert parsed["column_map"]["indices"] == {
        "date": 0, "amount": 2, "description": 1}
    assert len(parsed["rows"]) == 13
    first = parsed["rows"][0]
    assert first["date"] == "2026-12-02" and first["amount"] == 45.2
    assert first["description"] == "COMPRA TARJETA MERCADONA S.A."


def test_detect_utf8_comma_and_header_variants(conn, tmp_path):
    p = _write(tmp_path, "c.csv",
               "Fecha;Descripción;Importe (€)\n"
               "2026-12-01;Supermercado Mercadona;12,50\n"
               "02-12-2026;FARMACIA CENTRAL;8,60\n"
               "03.12.2026;IBERDROLA LUZ;61,30\n")
    parsed = svc.load_csv(p)
    assert parsed["encoding"] == "utf-8" and parsed["separator"] == ";"
    assert parsed["column_map"]["description"] == "Descripción"
    assert parsed["rows"][0]["date"] == "2026-12-01"
    assert parsed["rows"][1]["date"] == "2026-12-02"
    assert parsed["rows"][2]["date"] == "2026-12-03"
    # BOM + coma + cabeceras alternativas
    p2 = _write(tmp_path, "bom.csv",
                "Fecha Operación,Detalle,Monto\n"
                "15/12/2026,Restaurante El Rincón,\"27,50\"\n",
                encoding="utf-8-sig")
    parsed2 = svc.load_csv(p2)
    assert parsed2["encoding"] == "utf-8-sig"
    assert parsed2["separator"] == ","
    assert parsed2["column_map"]["date"] == "Fecha Operación"
    assert parsed2["column_map"]["description"] == "Detalle"
    assert parsed2["column_map"]["amount"] == "Monto"
    assert parsed2["rows"][0]["amount"] == 27.5


def test_amount_and_date_formats(conn, tmp_path):
    p = _write(tmp_path, "amts.csv",
               "Fecha;Concepto;Importe\n"
               "2026-12-01;A;1.234,56\n"
               "2026-12-02;B;12,50 €\n"
               "2026-12-03;C;-12,50\n"
               "2026-12-04;D;(12,50)\n"
               "2026-12-05;E;12.50\n")
    parsed = svc.load_csv(p)
    amounts = [r["amount"] for r in parsed["rows"]]
    assert amounts == [1234.56, 12.5, 12.5, 12.5, 12.5]
    # importes inválidos / fechas inválidas
    bad = _write(tmp_path, "bad.csv", "Fecha,Concepto,Importe\n"
                                      "2026-12-01,X,no-num\n")
    with pytest.raises(ValueError, match="importe inválido"):
        svc.load_csv(bad)
    bad2 = _write(tmp_path, "bad2.csv", "Fecha,Concepto,Importe\n"
                                        "99/99/2026,X,10,00\n")
    with pytest.raises(ValueError, match="fecha inválida"):
        svc.load_csv(bad2)
    bad3 = _write(tmp_path, "bad3.csv", "Fecha,Concepto\n2026-12-01,X\n")
    with pytest.raises(ValueError, match="columnas requeridas"):
        svc.load_csv(bad3)
    with pytest.raises(ValueError, match="no encontrado"):
        svc.load_csv(tmp_path / "missing.csv")


# --- categorización local determinista ------------------------------------

def test_categorization_store_history_rules_fallback_and_no_llm(conn, tmp_path,
                                                               monkeypatch):
    # Mercadona existente con historial alimentacion; Lidl sin historial
    store_svc.create_store(conn, "Mercadona")
    store_svc.create_store(conn, "Lidl")
    exp_svc.add_expense(conn, 10.0, store="Mercadona", category="alimentacion",
                        created_at="2026-12-01 10:00:00")
    rows = [
        ("02/12/2026", "COMPRA TARJETA MERCADONA S.A.", "-45,20"),
        ("03/12/2026", "DROGUERÍA PRIMOR", "-12,40"),
        ("04/12/2026", "FARMACIA CENTRAL", "-8,60"),
        ("05/12/2026", "RESTAURANTE EL RINCÓN", "-27,50"),
        ("06/12/2026", "REPSOL GASOLINA", "-50,00"),
        ("07/12/2026", "RENFE CERCANÍAS", "-9,90"),
        ("08/12/2026", "IBERDROLA LUZ", "-61,30"),
        ("09/12/2026", "GAS NATURAL", "-34,15"),
        ("10/12/2026", "MÓVIL VODAFONE", "-15,00"),
        ("11/12/2026", "TRANSFERENCIA ENVIADA", "-100,00"),
    ]
    csv_text = "Fecha;Concepto;Importe\n" + "\n".join(
        f"{d};{c};{i}" for d, c, i in rows) + "\n"
    p = _write(tmp_path, "cats.csv", csv_text)
    res = svc.import_csv(conn, p, dry_run=True)
    prev = {r["description"]: r for r in res["preview"]}
    merc = prev["COMPRA TARJETA MERCADONA S.A."]
    assert merc["store"] == "Mercadona"
    assert merc["category"] == "alimentacion"
    assert merc["category_source"] == "store_history"
    expected = {
        "DROGUERÍA PRIMOR": ("drogueria", "rules"),
        "FARMACIA CENTRAL": ("farmacia", "rules"),
        "RESTAURANTE EL RINCÓN": ("restaurantes", "rules"),
        "REPSOL GASOLINA": ("transporte", "rules"),
        "RENFE CERCANÍAS": ("transporte", "rules"),
        "IBERDROLA LUZ": ("servicios", "rules"),
        "GAS NATURAL": ("servicios", "rules"),
        "MÓVIL VODAFONE": ("servicios", "rules"),
        "TRANSFERENCIA ENVIADA": ("otros", "fallback"),
    }
    for desc, (cat, source) in expected.items():
        assert prev[desc]["category"] == cat, desc
        assert prev[desc]["category_source"] == source, desc
        assert prev[desc]["store"] is None
    assert res["uncategorized"] == 1
    assert res["would_import"] == 10 and res["imported"] == 0
    assert res["categories"] == {
        "alimentacion": 1, "drogueria": 1, "farmacia": 1,
        "otros": 1, "restaurantes": 1, "servicios": 3, "transporte": 2}
    assert res["totals"]["alimentacion"] == 45.2
    assert res["totals"]["transporte"] == 59.9
    assert res["totals"]["servicios"] == 110.45
    assert res["totals"]["otros"] == 100.0
    # determinismo: mismo resultado en otra llamada
    assert svc.import_csv(conn, p, dry_run=True) == res


def test_store_map_override_and_validation(conn, tmp_path):
    store_svc.create_store(conn, "Mercadona")
    # historial alimentacion, pero store-map fuerza hogar
    exp_svc.add_expense(conn, 10.0, store="Mercadona", category="alimentacion",
                        created_at="2026-12-01 10:00:00")
    p = _write(tmp_path, "x.csv",
               "Fecha;Concepto;Importe\n"
               "02/12/2026;COMPRA MERCADONA;-20,00\n"
               "03/12/2026;PARKING CENTRO;-3,50\n")
    sm = tmp_path / "map.json"
    sm.write_text(json.dumps({"mercadona": "hogar", "parking": "transporte"}),
                  encoding="utf-8")
    res = svc.import_csv(conn, p, dry_run=True, store_map_path=sm)
    prev = {r["description"]: r for r in res["preview"]}
    assert prev["COMPRA MERCADONA"]["category"] == "hogar"
    assert prev["COMPRA MERCADONA"]["category_source"] == "store_map"
    assert prev["COMPRA MERCADONA"]["store"] == "Mercadona"
    assert prev["PARKING CENTRO"]["category"] == "transporte"
    assert prev["PARKING CENTRO"]["category_source"] == "store_map"
    assert res["store_map_used"] is True
    with pytest.raises(ValueError, match="store-map no encontrado"):
        svc.import_csv(conn, p, dry_run=True,
                       store_map_path=tmp_path / "nope.json")
    bad = tmp_path / "bad.json"
    bad.write_text("[1,2]", encoding="utf-8")
    with pytest.raises(ValueError, match="objeto JSON"):
        svc.import_csv(conn, p, dry_run=True, store_map_path=bad)


# --- dry-run / duplicados / import real / memo ----------------------------

def test_dry_run_no_writes_and_proposed_duplicates(conn, tmp_path):
    exp_svc.add_expense(conn, 45.2, store="Mercadona", category="alimentacion",
                        created_at="2026-12-02 10:00:00")
    p = _write(tmp_path, "d.csv",
               "Fecha;Concepto;Importe\n"
               "02/12/2026;COMPRA MERCADONA;-45,20\n"   # dup con expense previo
               "02/12/2026;COMPRA MERCADONA;-45,20\n"   # dup dentro del CSV
               "03/12/2026;FARMACIA CENTRAL;-8,60\n")
    before = _snapshot(conn)
    res = svc.import_csv(conn, p, dry_run=True)
    assert _snapshot(conn) == before
    assert res["dry_run"] is True and res["imported"] == 0
    assert res["batch_id"] is None and res["would_import"] == 1
    assert res["rows"] == 3 and res["skipped_dup"] == 2
    assert [p["duplicate"] for p in res["preview"]] == [True, True, False]
    assert res["categories"] == {"farmacia": 1}
    assert res["totals"] == {"farmacia": 8.6}
    assert res["column_map"]["date"] == "Fecha"
    assert res["column_map"]["indices"] == {
        "date": 0, "amount": 2, "description": 1}
    assert res["encoding"] == "utf-8" and res["separator"] == ";"


def test_import_real_creates_bank_csv_expenses_memo_and_batch(conn, tmp_path):
    store_svc.create_store(conn, "Mercadona")
    exp_svc.add_expense(conn, 10.0, store="Mercadona", category="alimentacion",
                        created_at="2026-12-01 10:00:00")
    p = _write(tmp_path, "imp.csv",
               "Fecha;Concepto;Importe\n"
               "02/12/2026;COMPRA MERCADONA S.A.;-45,20\n"
               "03/12/2026;FARMACIA CENTRAL;-8,60\n"
               "03/12/2026;FARMACIA CENTRAL;-8,60\n"
               "04/12/2026;TRANSFERENCIA ENVIADA;-100,00\n")
    res = svc.import_csv(conn, p)
    assert res["dry_run"] is False
    assert res["rows"] == 4 and res["imported"] == 3 and res["skipped_dup"] == 1
    assert res["uncategorized"] == 1
    assert res["categories"] == {"alimentacion": 1, "farmacia": 1, "otros": 1}
    assert res["totals"] == {"alimentacion": 45.2, "farmacia": 8.6, "otros": 100.0}
    assert isinstance(res["batch_id"], int)
    # expenses creados: bank_csv, memo original, fecha 12:00, tienda detectada
    bank_rows = [e for e in exp_svc.list_expenses(conn, limit=50)
                 if e["source"] == "bank_csv"]
    assert len(bank_rows) == 3
    by_memo = {e["memo"]: e for e in bank_rows}
    merc = by_memo["COMPRA MERCADONA S.A."]
    assert merc["amount"] == 45.2 and merc["category"] == "alimentacion"
    assert merc["store"] == "Mercadona"
    assert merc["created_at"] == "2026-12-02 12:00:00"
    assert merc["status"] == "active" and merc["description"] == "COMPRA MERCADONA S.A."
    assert by_memo["FARMACIA CENTRAL"]["category"] == "farmacia"
    assert by_memo["TRANSFERENCIA ENVIADA"]["category"] == "otros"
    # action_log bank_import con expense_ids exactos
    log = actions_svc.latest(conn, "bank_import")
    assert log["id"] == res["batch_id"]
    assert len(log["payload"]["expense_ids"]) == 3
    assert log["tokens_in"] is None and log["cost_usd"] is None
    assert set(log["payload"]["expense_ids"]) == {e["id"] for e in bank_rows}
    # reimportar el mismo CSV: todo duplicado, no crea batch ni filas
    n_logs = conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0]
    res2 = svc.import_csv(conn, p)
    assert res2["imported"] == 0 and res2["skipped_dup"] == 4
    assert res2["batch_id"] is None
    assert conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0] == n_logs
    assert len([e for e in exp_svc.list_expenses(conn, limit=100)
                if e["source"] == "bank_csv"]) == 3


def test_duplicate_key_includes_category(conn, tmp_path):
    exp_svc.add_expense(conn, 20.0, category="alimentacion",
                        created_at="2026-12-02 09:00:00")
    p = _write(tmp_path, "k.csv",
               "Fecha;Concepto;Importe\n"
               "02/12/2026;FARMACIA CENTRAL;-20,00\n"
               "02/12/2026;REPSOL GASOLINA;-20,00\n"
               "02/12/2026;COMPRA MERCADONA;-20,00\n")
    res = svc.import_csv(conn, p, dry_run=True)
    # misma fecha+importe pero distinta categoría → NO duplicado; el de
    # alimentacion sí coincide con el expense manual previo → skipped_dup=1
    assert res["skipped_dup"] == 1 and res["would_import"] == 2
    prev = {r["description"]: r for r in res["preview"]}
    assert prev["FARMACIA CENTRAL"]["duplicate"] is False
    assert prev["REPSOL GASOLINA"]["duplicate"] is False
    assert prev["COMPRA MERCADONA"]["duplicate"] is True


def test_import_asset_mock_expected_categories(conn):
    res = svc.import_csv(conn, ASSET, dry_run=True)
    assert res["rows"] == 13 and res["would_import"] == 13
    assert res["categories"] == {
        "alimentacion": 4, "drogueria": 1, "farmacia": 1, "otros": 1,
        "restaurantes": 1, "servicios": 3, "transporte": 2}
    assert res["uncategorized"] == 1
    assert res["totals"] == {
        "alimentacion": 131.95, "drogueria": 12.4, "farmacia": 8.6,
        "otros": 100.0, "restaurantes": 27.5, "servicios": 110.45,
        "transporte": 59.9}
    assert res["encoding"] == "latin-1" and res["separator"] == ";"
    assert all(not p["duplicate"] for p in res["preview"])


# --- undo ------------------------------------------------------------------

def test_undo_deletes_exact_batch_only(conn, tmp_path):
    exp_svc.add_expense(conn, 5.0, category="alimentacion",
                        created_at="2026-12-01 10:00:00")
    p1 = _write(tmp_path, "b1.csv",
                "Fecha;Concepto;Importe\n02/12/2026;FARMACIA;10,00\n")
    p2 = _write(tmp_path, "b2.csv",
                "Fecha;Concepto;Importe\n03/12/2026;IBERDROLA LUZ;20,00\n")
    r1 = svc.import_csv(conn, p1)
    r2 = svc.import_csv(conn, p2)
    assert r1["batch_id"] != r2["batch_id"]
    all_ids = {e["id"] for e in exp_svc.list_expenses(conn, limit=100)}
    assert len(all_ids) == 3
    undo = svc.undo_bank_import(conn, r1["batch_id"])
    assert undo["undone"] is True and undo["deleted"] == 1
    assert len(undo["expense_ids"]) == 1
    remaining = exp_svc.list_expenses(conn, limit=100)
    assert [e["memo"] for e in remaining if e["source"] == "bank_csv"] == [
        "IBERDROLA LUZ"]
    assert any(e["amount"] == 5.0 and e["source"] == "manual" for e in remaining)
    log = conn.execute("SELECT kind, undone FROM action_log WHERE id = ?",
                       (r1["batch_id"],)).fetchone()
    assert tuple(log) == ("bank_import", 1)
    ul = actions_svc.latest(conn, "bank_import_undo")
    assert ul["payload"]["batch_id"] == r1["batch_id"]
    assert ul["payload"]["deleted"] == 1
    # batch2 sigue activo/intacto
    log2 = conn.execute("SELECT undone FROM action_log WHERE id = ?",
                        (r2["batch_id"],)).fetchone()
    assert int(log2[0]) == 0
    with pytest.raises(ValueError, match="ya fue deshecho"):
        svc.undo_bank_import(conn, r1["batch_id"])
    with pytest.raises(ValueError, match="no encontrado"):
        svc.undo_bank_import(conn, 99999)
    # batch_id de otro kind no vale
    other = actions_svc.record(conn, "cart_clear", {})
    conn.commit()
    with pytest.raises(ValueError, match="no encontrado"):
        svc.undo_bank_import(conn, other)


# --- migración expenses (CHECK bank_csv + memo) ----------------------------

def test_expenses_migration_bank_csv_and_memo_idempotent(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute("""CREATE TABLE expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT, amount REAL NOT NULL,
        store_id INTEGER, category TEXT NOT NULL DEFAULT 'general',
        created_at TEXT, source TEXT NOT NULL DEFAULT 'manual'
        CHECK (source IN ('cart','receipt','manual')),
        receipt_id INTEGER, description TEXT)""")
    raw.execute("INSERT INTO expenses(amount, category, created_at, source, description) "
                "VALUES (4.0, 'general', '2026-12-01 10:00:00', 'manual', 'old')")
    raw.commit(); raw.close()
    for _ in range(2):
        db_mod.init_db(db_path=path)
        c = db_mod.open_db(path)
        try:
            cols = {r[1] for r in c.execute("PRAGMA table_info(expenses)")}
            assert {"memo", "status", "description", "source"} <= cols
            sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                            "AND name='expenses'").fetchone()[0]
            assert "bank_csv" in sql.lower()
            assert c.execute("SELECT COUNT(*) FROM expenses").fetchone()[0] >= 1
            assert c.execute("SELECT memo FROM expenses WHERE description='old'").fetchone()[0] is None
            # añadir bank_csv con memo funciona
            e = exp_svc.add_expense(c, 9.9, category="farmacia",
                                    source="bank_csv", description="FARMACIA",
                                    memo="FARMACIA original",
                                    created_at="2026-12-02 12:00:00")
            assert e["source"] == "bank_csv" and e["memo"] == "FARMACIA original"
            with pytest.raises(ValueError, match="Origen inválido"):
                exp_svc.add_expense(c, 1.0, source="otro")
        finally:
            c.close()


# --- CLI -------------------------------------------------------------------

def test_cli_import_dry_run_import_and_undo(cli, conn, tmp_path):
    exp_svc.add_expense(conn, 5.0, category="alimentacion",
                        created_at="2026-12-01 10:00:00")
    p = _write(tmp_path, "cli.csv",
               "Fecha;Concepto;Importe\n"
               "02/12/2026;COMPRA MERCADONA;-30,00\n"
               "03/12/2026;FARMACIA CENTRAL;-8,60\n")
    before = _snapshot(conn)
    code, dry = cli("import", "csv", str(p), "--dry-run")
    assert code == 0 and dry["dry_run"] is True
    assert dry["imported"] == 0 and dry["would_import"] == 2
    assert dry["column_map"]["date"] == "Fecha"
    assert _snapshot(conn) == before
    code, imp = cli("import", "csv", str(p))
    assert code == 0 and imp["imported"] == 2 and imp["batch_id"]
    assert imp["categories"] == {"alimentacion": 1, "farmacia": 1}
    assert imp["totals"] == {"alimentacion": 30.0, "farmacia": 8.6}
    code, dup = cli("import", "csv", str(p))
    assert code == 0 and dup["imported"] == 0 and dup["skipped_dup"] == 2
    code, und = cli("import", "undo", "--batch", imp["batch_id"])
    assert code == 0 and und["undone"] is True and und["deleted"] == 2
    # solo queda el gasto manual previo
    rows = exp_svc.list_expenses(conn, limit=50)
    assert len(rows) == 1 and rows[0]["amount"] == 5.0 and rows[0]["source"] == "manual"
    # errores CLI
    code, err = cli("import", "csv", str(tmp_path / "missing.csv"))
    assert code == 1 and "no encontrado" in err["error"]
    code, err2 = cli("import", "undo", "--batch", imp["batch_id"])
    assert code == 1 and "ya fue deshecho" in err2["error"]


def test_cli_import_store_map_file(cli, tmp_path):
    p = _write(tmp_path, "m.csv",
               "Fecha;Concepto;Importe\n02/12/2026;COMPRA MERCADONA;-20,00\n")
    sm = tmp_path / "map.json"
    sm.write_text(json.dumps({"mercadona": "hogar"}), encoding="utf-8")
    code, out = cli("import", "csv", str(p), "--dry-run", "--store-map", str(sm))
    assert code == 0 and out["preview"][0]["category"] == "hogar"
    assert out["preview"][0]["category_source"] == "store_map"
