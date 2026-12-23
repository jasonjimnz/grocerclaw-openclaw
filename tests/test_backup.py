"""T25: backup íntegro (VACUUM INTO) y export CSV/JSON de todas las tablas."""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3

import pytest

from grocerclaw.services import backup as svc
from grocerclaw.services import cart as cart_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import receipts as rec_svc
from grocerclaw.services import stores as store_svc


def _seed(conn):
    store_svc.set_price(conn, "Mercadona", "tomate", 1.60)
    store_svc.set_price(conn, "Mercadona", "tomate", 1.90)
    inv_svc.set_quantity(conn, "tomate", 2, unit="kg", expires_on="2026-12-20")
    cart_svc.add_item(conn, "pan", quantity=1, price=0.90)
    exp_svc.add_expense(conn, 12.5, store="Mercadona", category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    goals_svc.set_goal(conn, "Hogar", 300, "month")
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
                           ("/tmp/r.png", "TOTAL 3.00", "2026-12-15"))
        rid = int(cur.lastrowid)
    rec_svc.apply_receipt(conn, rid, [{"product": "leche", "qty": 2, "price": 0.95}],
                          store="Mercadona", categories=["alimentacion"])


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def test_backup_creates_verified_copy_with_same_counts(conn, tmp_path):
    _seed(conn)
    source_counts = svc.table_counts(conn)
    out = tmp_path / "b1.db"
    res = svc.backup_db(conn, out)
    assert out.is_file() and res["path"] == str(out)
    assert res["integrity"] == "ok"
    assert res["counts"] == source_counts
    assert res["tables"] == len(source_counts)
    assert res["total_rows"] == sum(source_counts.values())
    assert res["bytes"] == out.stat().st_size and res["sha256"] == _sha(out)
    # el backup es una DB SQLite válida e independiente
    copy = sqlite3.connect(out)
    try:
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert svc.table_counts(copy) == source_counts
        assert copy.execute("SELECT COUNT(*) FROM price_history").fetchone()[0] == source_counts["price_history"]
    finally:
        copy.close()
    # la fuente sigue operativa tras el backup
    exp_svc.add_expense(conn, 1.0, category="alimentacion")
    assert svc.table_counts(conn)["expenses"] == source_counts["expenses"] + 1


def test_two_backups_same_state_have_same_checksum(conn, tmp_path):
    _seed(conn)
    b1 = tmp_path / "b1.db"
    b2 = tmp_path / "b2.db"
    r1 = svc.backup_db(conn, b1)
    r2 = svc.backup_db(conn, b2)
    assert r1["sha256"] == r2["sha256"] == _sha(b1) == _sha(b2)
    # tras cambiar datos, el backup difiere (y los counts suben)
    exp_svc.add_expense(conn, 5.0, category="alimentacion")
    b3 = tmp_path / "b3.db"
    r3 = svc.backup_db(conn, b3)
    assert r3["sha256"] != r1["sha256"]
    assert r3["counts"]["expenses"] == r1["counts"]["expenses"] + 1


def test_backup_refuses_overwrite_unless_flag(conn, tmp_path):
    out = tmp_path / "b.db"
    svc.backup_db(conn, out)
    first = _sha(out)
    with pytest.raises(ValueError, match="ya existe"):
        svc.backup_db(conn, out)
    assert _sha(out) == first
    exp_svc.add_expense(conn, 3.0)
    res = svc.backup_db(conn, out, overwrite=True)
    assert _sha(out) == res["sha256"] != first
    with pytest.raises(ValueError, match="directorio"):
        svc.backup_db(conn, tmp_path, overwrite=True)


def test_export_json_all_tables_match_counts(conn, tmp_path):
    _seed(conn)
    out = tmp_path / "exp_json"
    res = svc.export_db(conn, fmt="json", out_dir=out)
    counts = svc.table_counts(conn)
    assert res["format"] == "json" and res["tables"] == len(counts)
    assert res["counts"] == counts and res["total_rows"] == sum(counts.values())
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format"] == "json" and manifest["counts"] == counts
    for table, n in counts.items():
        path = out / f"{table}.json"
        assert path.is_file(), table
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data, list) and len(data) == n, (table, len(data), n)
        assert manifest["tables"][table]["rows"] == n
        assert manifest["tables"][table]["columns"]
    stores = json.loads((out / "stores.json").read_text(encoding="utf-8"))
    assert stores[0]["name"] == "Mercadona"
    goals = json.loads((out / "goals.json").read_text(encoding="utf-8"))
    assert goals[0]["name"] == "Hogar" and goals[0]["target_amount"] == 300.0


def test_export_csv_all_tables_match_counts(conn, tmp_path):
    _seed(conn)
    out = tmp_path / "exp_csv"
    res = svc.export_db(conn, fmt="csv", out_dir=out)
    counts = svc.table_counts(conn)
    assert res["format"] == "csv" and res["counts"] == counts
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format"] == "csv"
    for table, n in counts.items():
        path = out / f"{table}.csv"
        assert path.is_file(), table
        with path.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))
        cols = manifest["tables"][table]["columns"]
        assert rows[0] == cols, table
        assert len(rows) == n + 1, (table, len(rows), n)
    with (out / "stores.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["name"] == "Mercadona"
    with (out / "inventory.csv").open(encoding="utf-8-sig", newline="") as fh:
        inv = {r["product"]: r for r in csv.DictReader(fh)}
    assert float(inv["tomate"]["qty"]) == 2.0
    # T35: CSV con BOM Excel, manifest.csv y columnas planificadas
    assert (out / "inventory.csv").read_bytes()[:3] == b"\xef\xbb\xbf"
    assert (out / "manifest.csv").is_file()
    assert inv["tomate"]["threshold"] == "" and inv["tomate"]["best_price"] == "1.9"


def test_export_invalid_format(conn, tmp_path):
    with pytest.raises(ValueError, match="formato"):
        svc.export_db(conn, fmt="xml", out_dir=tmp_path / "x")


def test_restore_hint_mentions_copy():
    hint = svc.restore_hint("/backups/b.db", "/data/grocerclaw.db")
    assert "restaurar" in hint.lower() and "/backups/b.db" in hint


def test_cli_backup_and_export(cli, tmp_path):
    cli("stores", "add", "Mercadona")
    cli("expense", "add", "9.5", "--store", "Mercadona", "--category", "alimentacion")
    b = tmp_path / "cli.db"
    code, out = cli("backup", "--out", str(b))
    assert code == 0 and out["integrity"] == "ok" and b.is_file()
    assert out["counts"]["stores"] == 1 and out["counts"]["expenses"] == 1
    code, out2 = cli("backup", "--out", str(b))
    assert code == 1 and "ya existe" in out2["error"]
    code, out3 = cli("backup", "--out", str(b), "--overwrite")
    assert code == 0 and out3["sha256"] == out["sha256"]

    out_dir = tmp_path / "cli_export"
    code, exp = cli("export", "--format", "json", "--out", str(out_dir))
    assert code == 0 and exp["format"] == "json"
    assert exp["counts"]["stores"] == 1 and (out_dir / "manifest.json").is_file()
    assert (out_dir / "expenses.json").is_file()
    csv_dir = tmp_path / "cli_csv"
    code, exp = cli("export", "--format", "csv", "--out", str(csv_dir))
    assert code == 0 and exp["format"] == "csv" and (csv_dir / "stores.csv").is_file()
