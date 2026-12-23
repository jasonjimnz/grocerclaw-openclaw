"""Capa de acceso a SQLite para GrocerClaw.

Una sola base de datos local (`data/grocerclaw.db` por defecto, configurable
con `--db` o la variable de entorno `GROCERCLAW_DB`). WAL + foreign keys.

El esquema es la versión del challenge (DESIGN §4), derivada del modelo de
dominio de GrocerAI v1: profiles, stores, prices, inventory, cart, trips,
trip_items, receipts, expenses, goals y settings.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DEFAULT_DB = Path("data") / "grocerclaw.db"

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS profiles (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS stores (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS prices (
    store_id   INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    product    TEXT NOT NULL COLLATE NOCASE,
    price      REAL NOT NULL,
    unit       TEXT NOT NULL DEFAULT 'ud',
    size       REAL NOT NULL DEFAULT 1,
    unit_price REAL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (store_id, product)
);

CREATE TABLE IF NOT EXISTS price_watches (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    product           TEXT NOT NULL COLLATE NOCASE,
    store             TEXT,
    operator          TEXT NOT NULL CHECK (operator IN ('lt', 'gt')),
    threshold         REAL NOT NULL,
    active            INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    last_triggered_at TEXT,
    last_price        REAL,
    last_store        TEXT
);

CREATE TABLE IF NOT EXISTS price_history (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    product    TEXT NOT NULL COLLATE NOCASE,
    price      REAL NOT NULL,
    unit       TEXT NOT NULL DEFAULT 'ud',
    size       REAL NOT NULL DEFAULT 1,
    unit_price REAL,
    at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS inventory (
    product    TEXT PRIMARY KEY COLLATE NOCASE,
    quantity   REAL NOT NULL DEFAULT 0,
    unit       TEXT NOT NULL DEFAULT 'ud',
    threshold  REAL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    expires_on TEXT
);

CREATE TABLE IF NOT EXISTS cart (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product    TEXT NOT NULL COLLATE NOCASE,
    quantity   REAL NOT NULL DEFAULT 1,
    unit       TEXT NOT NULL DEFAULT 'ud',
    price      REAL,
    store_id   INTEGER REFERENCES stores(id) ON DELETE SET NULL,
    purpose    TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS trips (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    store_id    INTEGER REFERENCES stores(id) ON DELETE SET NULL,
    finished_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    total       REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS trip_items (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id  INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    product  TEXT NOT NULL,
    quantity REAL NOT NULL,
    unit     TEXT NOT NULL DEFAULT 'ud',
    price    REAL NOT NULL DEFAULT 0,
    purpose  TEXT
);

CREATE TABLE IF NOT EXISTS receipts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    image_path  TEXT NOT NULL,
    ocr_text    TEXT,
    parsed_json TEXT,
    applied     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    date        TEXT
);

CREATE TABLE IF NOT EXISTS expenses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    amount     REAL NOT NULL,
    store_id   INTEGER REFERENCES stores(id) ON DELETE SET NULL,
    category   TEXT NOT NULL DEFAULT 'general',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    source     TEXT NOT NULL DEFAULT 'manual'
               CHECK (source IN ('cart', 'receipt', 'manual', 'bank_csv')),
    receipt_id INTEGER REFERENCES receipts(id) ON DELETE SET NULL,
    description TEXT,
    memo       TEXT,
    member     TEXT,
    status     TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS goals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE COLLATE NOCASE,
    target_amount REAL NOT NULL,
    period        TEXT NOT NULL CHECK (period IN ('day', 'week', 'month')),
    category      TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- F2 (cargos recurrentes) fuera de scope (decisión 2026-12-17); recuperable en git b7307bd.

CREATE TABLE IF NOT EXISTS action_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created      TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    undone       INTEGER NOT NULL DEFAULT 0,
    tokens_in    INTEGER,
    tokens_out   INTEGER,
    cost_usd     REAL
);

CREATE TABLE IF NOT EXISTS flyers (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    store        TEXT,
    source_type  TEXT NOT NULL CHECK (source_type IN ('photo', 'pdf', 'manual')),
    title        TEXT,
    added_at     TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    valid_from   TEXT,
    valid_until  TEXT,
    status       TEXT NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active', 'expired', 'used')),
    source_ref   TEXT
);

CREATE TABLE IF NOT EXISTS flyer_products (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    flyer_id          INTEGER NOT NULL REFERENCES flyers(id) ON DELETE CASCADE,
    product           TEXT NOT NULL,
    unit              TEXT NOT NULL DEFAULT 'ud',
    promo_price       REAL NOT NULL,
    regular_price     REAL,
    quantity_limit    TEXT,
    notes             TEXT,
    verified_in_store INTEGER NOT NULL DEFAULT 0,
    used_at           TEXT
);

CREATE TABLE IF NOT EXISTS recipes (
    name       TEXT PRIMARY KEY COLLATE NOCASE,
    uses_json  TEXT NOT NULL,
    added_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    source     TEXT NOT NULL DEFAULT 'manual'
);

CREATE INDEX IF NOT EXISTS idx_action_log_kind ON action_log(kind, id);
CREATE INDEX IF NOT EXISTS idx_flyer_products_flyer ON flyer_products(flyer_id);
CREATE INDEX IF NOT EXISTS idx_flyer_products_product ON flyer_products(product);
CREATE INDEX IF NOT EXISTS idx_flyers_status ON flyers(status, valid_until);
CREATE INDEX IF NOT EXISTS idx_price_history_lookup
    ON price_history(store_id, product, at);
CREATE INDEX IF NOT EXISTS idx_price_watches_product
    ON price_watches(product, active);
CREATE INDEX IF NOT EXISTS idx_cart_product ON cart(product);
CREATE INDEX IF NOT EXISTS idx_trip_items_trip ON trip_items(trip_id);
CREATE INDEX IF NOT EXISTS idx_expenses_created ON expenses(created_at);
CREATE INDEX IF NOT EXISTS idx_expenses_category ON expenses(category);
CREATE INDEX IF NOT EXISTS idx_inventory_expires ON inventory(expires_on);
"""


def resolve_db_path(db_path: str | os.PathLike | None = None) -> Path:
    """Resuelve la ruta de la DB: arg > env GROCERCLAW_DB > data/grocerclaw.db."""
    if db_path:
        return Path(db_path)
    env = os.environ.get("GROCERCLAW_DB")
    if env:
        return Path(env)
    return DEFAULT_DB


def connect(db_path: str | os.PathLike | None = None) -> sqlite3.Connection:
    """Abre una conexión configurada (WAL, FKs activadas, filas como dict)."""
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn: sqlite3.Connection | None = None,
            db_path: str | os.PathLike | None = None) -> Path:
    """Crea el esquema si no existe (idempotente). Devuelve la ruta de la DB."""
    own = conn is None
    if own:
        conn = connect(db_path)
    assert conn is not None
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        if own:
            conn.close()
    return resolve_db_path(db_path)


def _migrate(conn: sqlite3.Connection) -> None:
    """Migraciones idempotentes sobre DBs existentes (esquema v1 → v2+)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(expenses)")}
    if cols and "description" not in cols:
        conn.execute("ALTER TABLE expenses ADD COLUMN description TEXT")
    if cols and "status" not in cols:
        conn.execute("ALTER TABLE expenses ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
    if cols and "memo" not in cols:
        conn.execute("ALTER TABLE expenses ADD COLUMN memo TEXT")
    # T62: atribución familiar (metadata, no permisos): member nullable.
    if cols and "member" not in cols:
        conn.execute("ALTER TABLE expenses ADD COLUMN member TEXT")
    # T55: source='bank_csv' en el CHECK de expenses (recrear tabla, datos intactos)
    esql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='expenses'").fetchone()
    if esql and "'bank_csv'" not in str(esql[0]).lower():
        conn.execute("""
            CREATE TABLE expenses_new (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                amount     REAL NOT NULL,
                store_id   INTEGER REFERENCES stores(id) ON DELETE SET NULL,
                category   TEXT NOT NULL DEFAULT 'general',
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                source     TEXT NOT NULL DEFAULT 'manual'
                           CHECK (source IN ('cart', 'receipt', 'manual', 'bank_csv')),
                receipt_id INTEGER REFERENCES receipts(id) ON DELETE SET NULL,
                description TEXT,
                memo       TEXT,
                member     TEXT,
                status     TEXT NOT NULL DEFAULT 'active'
            )""")
        conn.execute(
            "INSERT INTO expenses_new(id, amount, store_id, category, created_at, "
            "source, receipt_id, description, memo, member, status) "
            "SELECT id, amount, store_id, category, created_at, source, "
            "receipt_id, description, memo, member, status FROM expenses")
        conn.execute("DROP TABLE expenses")
        conn.execute("ALTER TABLE expenses_new RENAME TO expenses")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_created ON expenses(created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_category ON expenses(category)")
    rcols = {r[1] for r in conn.execute("PRAGMA table_info(receipts)")}
    if rcols and "date" not in rcols:
        conn.execute("ALTER TABLE receipts ADD COLUMN date TEXT")
    # T35: umbral de stock por producto (NULL → aplica setting global).
    icols = {r[1] for r in conn.execute("PRAGMA table_info(inventory)")}
    if icols and "threshold" not in icols:
        conn.execute("ALTER TABLE inventory ADD COLUMN threshold REAL")
    # T36: goals.period admite 'day' además de 'week'/'month' (recrear CHECK).
    gsql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='goals'").fetchone()
    if gsql and "'day'" not in str(gsql[0]).lower():
        conn.execute("""
            CREATE TABLE goals_new (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                name          TEXT NOT NULL UNIQUE COLLATE NOCASE,
                target_amount REAL NOT NULL,
                period        TEXT NOT NULL CHECK (period IN ('day', 'week', 'month')),
                category      TEXT,
                created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            )""")
        conn.execute(
            "INSERT INTO goals_new(id, name, target_amount, period, category, created_at) "
            "SELECT id, name, target_amount, period, category, created_at FROM goals")
        conn.execute("DROP TABLE goals")
        conn.execute("ALTER TABLE goals_new RENAME TO goals")
    # T34: precios con unidad, tamaño de envase y €/unidad canónica.
    # Migración: precios existentes sin unidad → unidad de inventario si se
    # conoce (p. ej. tomate kg), si no 'ud' seguro; unit_price = price/(size×factor).
    pcols = {r[1] for r in conn.execute("PRAGMA table_info(prices)")}
    if pcols:
        fresh = "unit" not in pcols
        if fresh:
            conn.execute("ALTER TABLE prices ADD COLUMN unit TEXT NOT NULL DEFAULT 'ud'")
            conn.execute("ALTER TABLE prices ADD COLUMN size REAL NOT NULL DEFAULT 1")
            conn.execute("ALTER TABLE prices ADD COLUMN unit_price REAL")
            conn.execute(
                "UPDATE prices SET unit = COALESCE("
                "(SELECT i.unit FROM inventory i WHERE i.product = prices.product COLLATE NOCASE), "
                "'ud')")
        else:
            if "size" not in pcols:
                conn.execute("ALTER TABLE prices ADD COLUMN size REAL NOT NULL DEFAULT 1")
            if "unit_price" not in pcols:
                conn.execute("ALTER TABLE prices ADD COLUMN unit_price REAL")
        conn.execute(
            "UPDATE prices SET unit_price = ROUND(price / ("
            "(CASE WHEN size IS NULL OR size <= 0 THEN 1 ELSE size END) * "
            "(CASE WHEN lower(unit) IN ('g','ml') THEN 0.001 ELSE 1 END)"
            "), 4) WHERE unit_price IS NULL")
    hcols = {r[1] for r in conn.execute("PRAGMA table_info(price_history)")}
    if hcols:
        fresh = "unit" not in hcols
        if fresh:
            conn.execute("ALTER TABLE price_history ADD COLUMN unit TEXT NOT NULL DEFAULT 'ud'")
            conn.execute("ALTER TABLE price_history ADD COLUMN size REAL NOT NULL DEFAULT 1")
            conn.execute("ALTER TABLE price_history ADD COLUMN unit_price REAL")
            conn.execute(
                "UPDATE price_history SET unit = COALESCE("
                "(SELECT p.unit FROM prices p WHERE p.store_id = price_history.store_id "
                " AND p.product = price_history.product COLLATE NOCASE), "
                "(SELECT i.unit FROM inventory i WHERE i.product = price_history.product COLLATE NOCASE), "
                "'ud')")
            conn.execute(
                "UPDATE price_history SET size = COALESCE("
                "(SELECT p.size FROM prices p WHERE p.store_id = price_history.store_id "
                " AND p.product = price_history.product COLLATE NOCASE), 1)")
        else:
            if "size" not in hcols:
                conn.execute("ALTER TABLE price_history ADD COLUMN size REAL NOT NULL DEFAULT 1")
            if "unit_price" not in hcols:
                conn.execute("ALTER TABLE price_history ADD COLUMN unit_price REAL")
        conn.execute(
            "UPDATE price_history SET unit_price = ROUND(price / ("
            "(CASE WHEN size IS NULL OR size <= 0 THEN 1 ELSE size END) * "
            "(CASE WHEN lower(unit) IN ('g','ml') THEN 0.001 ELSE 1 END)"
            "), 4) WHERE unit_price IS NULL")


    # T53: uso LLM en action_log (columnas adicionales nullable; no cambia
    # las existentes). Migración idempotente.
    acols = {r[1] for r in conn.execute("PRAGMA table_info(action_log)")}
    if acols:
        if "tokens_in" not in acols:
            conn.execute("ALTER TABLE action_log ADD COLUMN tokens_in INTEGER")
        if "tokens_out" not in acols:
            conn.execute("ALTER TABLE action_log ADD COLUMN tokens_out INTEGER")
        if "cost_usd" not in acols:
            conn.execute("ALTER TABLE action_log ADD COLUMN cost_usd REAL")


def open_db(db_path: str | os.PathLike | None = None) -> sqlite3.Connection:
    """Conecta y garantiza esquema (atajo usado por CLI y tests)."""
    conn = connect(db_path)
    init_db(conn)
    return conn
