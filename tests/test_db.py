"""Esquema SQLite v1: tablas esperadas, WAL e idempotencia."""
from __future__ import annotations

from grocerclaw import db as db_mod

EXPECTED_TABLES = {
    "profiles", "stores", "prices", "inventory", "cart", "trips", "trip_items",
    "receipts", "expenses", "goals", "settings", "price_history",
}


def test_schema_tables(conn):
    names = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
    assert EXPECTED_TABLES <= names


def test_wal_and_foreign_keys(conn):
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_init_db_idempotent(db_path):
    db_mod.init_db(db_path=db_path)
    db_mod.init_db(db_path=db_path)
    c = db_mod.connect(db_path)
    try:
        tables = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert EXPECTED_TABLES <= tables
    finally:
        c.close()


def test_required_columns(conn):
    def cols(table):
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}

    assert {"id", "name"} <= cols("profiles")
    assert {"id", "name", "notes"} <= cols("stores")
    assert {"store_id", "product", "price"} <= cols("prices")
    assert {"id", "store_id", "product", "price", "at"} <= cols("price_history")
    assert {"product", "quantity", "unit", "updated_at", "expires_on"} <= cols("inventory")
    assert {"product", "quantity", "unit", "price", "store_id", "purpose"} <= cols("cart")
    assert {"id", "store_id", "finished_at", "total"} <= cols("trips")
    assert {"id", "amount", "store_id", "category", "created_at", "source"} <= cols("expenses")
    assert {"id", "image_path", "ocr_text", "parsed_json", "applied", "created_at"} <= cols("receipts")
    assert {"id", "name", "target_amount", "period", "category", "created_at"} <= cols("goals")


def test_grocerclaw_db_env(tmp_path, monkeypatch):
    target = tmp_path / "env.db"
    monkeypatch.setenv("GROCERCLAW_DB", str(target))
    assert db_mod.resolve_db_path() == target
    assert db_mod.resolve_db_path("/x/y.db").as_posix() == "/x/y.db"


def test_migration_adds_receipts_date(tmp_path):
    import sqlite3
    path = tmp_path / "old2.db"
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE receipts (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "image_path TEXT NOT NULL, ocr_text TEXT, parsed_json TEXT, "
                "applied INTEGER NOT NULL DEFAULT 0, created_at TEXT)")
    raw.execute("INSERT INTO receipts(image_path, ocr_text) VALUES ('x.png','TOTAL 1.00')")
    raw.commit()
    raw.close()
    db_mod.init_db(db_path=path)
    db_mod.init_db(db_path=path)
    c = db_mod.connect(path)
    try:
        cols = {r[1] for r in c.execute("PRAGMA table_info(receipts)")}
        assert "date" in cols
        assert c.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1
    finally:
        c.close()
