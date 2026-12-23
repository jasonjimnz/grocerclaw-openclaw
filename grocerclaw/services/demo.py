"""Semilla de base de datos demo (`grocerclaw init --demo`, T44).

Crea una DB realista y **determinista** (fecha de referencia fija 2026-12-19,
timestamps fijos y VACUUM INTO final → mismo sha256 en dos ejecuciones):
3 tiendas, 10 items de inventario con caducidades próximas, 8 gastos en dos
semanas (2 recibos mock aplicados + 6 manuales), 2 objetivos (mensual +
semanal) y 4 precios con unidad e historial (F4).

Nunca toca una DB existente salvo `--force` explícito.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .. import db as db_mod
from . import goals as goals_svc
from . import inventory as inv_svc
from . import receipts as rec_svc
from . import stores as stores_svc
from .expenses import add_expense

DEMO_DATE = "2026-12-19"
SEED = "fixed-2026-12-19"

DEMO_STORES = ["Mercadona", "Lidl", "Alcampo"]

DEMO_INVENTORY = [
    # (producto, cantidad, unidad, caduca)
    ("leche", 4, "ud", "2026-12-20"),
    ("yogur", 2, "ud", "2026-12-21"),
    ("pan", 1, "ud", "2026-12-20"),
    ("tomate", 2, "kg", "2026-12-22"),
    ("huevos", 6, "ud", "2026-12-24"),
    ("manzana", 3, "ud", "2026-12-25"),
    ("aceite", 1, "l", "2026-12-28"),
    ("pasta", 2, "ud", "2027-01-10"),
    ("arroz", 1, "kg", "2027-01-15"),
    ("gel", 1, "ud", None),
]

DEMO_RECEIPTS = [
    {
        "store": "Mercadona", "date": "2026-12-15",
        "ocr_text": "MERCADONA\n15/12/2026\nTOTAL 7.05 EUR",
        "items": [
            {"product": "tomate", "qty": 2, "unit": "kg", "price": 1.60},
            {"product": "arroz", "qty": 1, "unit": "kg", "price": 1.15},
            {"product": "leche", "qty": 2, "unit": "ud", "price": 0.95},
            {"product": "pan", "qty": 1, "unit": "ud", "price": 0.80},
        ],
        "total": 7.05,
    },
    {
        "store": "Lidl", "date": "2026-12-16",
        "ocr_text": "LIDL\n16/12/2026\nTOTAL 8.20 EUR",
        "items": [
            {"product": "huevos", "qty": 1, "unit": "ud", "price": 1.90},
            {"product": "aceite", "qty": 1, "unit": "l", "price": 5.20},
            {"product": "pasta", "qty": 1, "unit": "ud", "price": 1.10},
        ],
        "total": 8.20,
    },
]

DEMO_EXPENSES = [
    # (fecha, importe, tienda, categoría, descripción)
    ("2026-12-06", 12.40, "Alcampo", "alimentacion", None),
    ("2026-12-08", 6.50, "Mercadona", "higiene", None),
    ("2026-12-10", 9.85, "Lidl", "alimentacion", None),
    ("2026-12-12", 15.20, "Alcampo", "alimentacion", None),
    ("2026-12-13", 4.99, "Mercadona", "ocio", None),
    ("2026-12-18", 11.10, "Lidl", "alimentacion", None),
]

DEMO_PRICES = [
    # (tienda, producto, precio, unidad, tamaño) — tomate Mercadona tiene historial
    ("Mercadona", "tomate", 1.60, "kg", 1.0),
    ("Mercadona", "tomate", 1.90, "kg", 1.0),
    ("Alcampo", "tomate", 1.50, "kg", 1.0),
    ("Mercadona", "leche", 0.95, "ud", 1.0),
    ("Lidl", "aceite", 5.20, "l", 1.0),
]

DEMO_GOALS = [
    ("Alimentación", 300, "month", "alimentacion"),
    ("Semana", 60, "week", None),
]

FIXED_TS = "2026-12-19 08:00:00"


def demo_counts(conn: sqlite3.Connection) -> dict:
    tables = ["stores", "prices", "price_history", "inventory", "receipts",
              "expenses", "goals", "action_log"]
    return {t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
            for t in tables}


def _normalize_timestamps(conn: sqlite3.Connection) -> None:
    """Fija todos los timestamps (sin datetime('now')) para determinismo."""
    with conn:
        conn.execute("UPDATE stores SET created_at = '2026-12-01 09:00:00'")
        conn.execute(f"UPDATE inventory SET updated_at = '{FIXED_TS}'")
        conn.execute("UPDATE receipts SET created_at = date(date) || ' 09:00:00'")
        conn.execute(f"UPDATE goals SET created_at = '{FIXED_TS}'")
        conn.execute("UPDATE prices SET updated_at = '2026-12-18 10:00:00'")
        for row in conn.execute("SELECT id FROM price_history ORDER BY id").fetchall():
            conn.execute(
                "UPDATE price_history SET at = ? WHERE id = ?",
                ("2026-12-15 10:00:00", row[0]))
        conn.execute(f"UPDATE action_log SET created = '{FIXED_TS}'")


def seed_demo(db_path: str | Path, force: bool = False) -> dict:
    """Crea la DB demo determinista en `db_path`."""
    target = Path(db_path)
    if target.exists() and not force:
        raise ValueError(
            f"La DB ya existe: {target} (usa --force para sobrescribirla)")
    target.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(target) + suffix)
        if p.exists():
            p.unlink()
    seed_path = Path(str(target) + ".seed.tmp")
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(seed_path) + suffix)
        if p.exists():
            p.unlink()
    conn = db_mod.open_db(seed_path)
    try:
        for name in DEMO_STORES:
            stores_svc.create_store(conn, name)
        # 2 recibos mock aplicados (legacy: 1 gasto por recibo)
        for rec in DEMO_RECEIPTS:
            with conn:
                cur = conn.execute(
                    "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
                    (f"demo:{rec['store'].lower()}_{rec['date']}.png",
                     rec["ocr_text"], rec["date"]))
            rid = int(cur.lastrowid)
            rec_svc.apply_receipt(conn, rid, rec["items"], store=rec["store"],
                                  total=rec["total"], date=rec["date"])
        # 6 gastos manuales (2 semanas)
        for day, amount, store, category, desc in DEMO_EXPENSES:
            add_expense(conn, amount, store=store, category=category,
                        description=desc, created_at=f"{day} 10:00:00")
        # inventario final con caducidades próximas
        for product, quantity, unit, expires in DEMO_INVENTORY:
            inv_svc.set_quantity(conn, product, quantity, unit=unit,
                                 expires_on=expires)
        # precios con unidad e historial (F4); limpiamos los auto-precios de recibos
        with conn:
            conn.execute("DELETE FROM prices")
            conn.execute("DELETE FROM price_history")
        for store, product, price, unit, size in DEMO_PRICES:
            stores_svc.set_price(conn, store, product, price, unit=unit, size=size)
        # objetivos: 1 mensual por categoría + 1 semanal global
        for name, amount, period, category in DEMO_GOALS:
            goals_svc.set_goal(conn, name, amount, period, category=category)
        _normalize_timestamps(conn)
        conn.commit()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
    finally:
        conn.close()
    # VACUUM INTO a la ruta final → fichero determinista (como backup T25)
    if target.exists():
        target.unlink()
    src = sqlite3.connect(str(seed_path))
    try:
        src.execute("VACUUM INTO ?", (str(target),))
    finally:
        src.close()
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(seed_path) + suffix)
        if p.exists():
            p.unlink()
    check = sqlite3.connect(str(target))
    try:
        integrity = str(check.execute("PRAGMA integrity_check").fetchone()[0])
        counts = demo_counts(check)
        n_tables = int(check.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'").fetchone()[0])
    finally:
        check.close()
    if integrity != "ok":
        raise RuntimeError(f"integrity_check de la DB demo falló: {integrity}")
    return {"status": "ok", "mode": "demo", "db": str(target),
            "date": DEMO_DATE, "seed": SEED, "integrity": integrity,
            "tables": n_tables, "counts": counts,
            "demo": {"stores": len(DEMO_STORES),
                     "inventory": len(DEMO_INVENTORY),
                     "expenses": counts["expenses"],
                     "receipts": counts["receipts"],
                     "goals": counts["goals"],
                     "prices": counts["prices"],
                     "price_history": counts["price_history"]}}


def run_demo(db_path: str | Path, force: bool = False, on: str | None = None,
             skills_dir: str | None = None, llm_url: str | None = None,
             llm_timeout: int = 5, api_key: str | None = None) -> dict:
    """`grocerclaw demo` (T47): atajo de init --demo + doctor + suggest plan +
    digest en una sola llamada (reutiliza las funciones existentes).

    - Si la DB no existe (o `force=True`) siembra la demo determinista; si ya
      existe y no hay `force`, NO la toca (`seeded: false`) y opera sobre ella.
    - `on` por defecto = fecha de referencia de la demo (`2026-12-19`).
    """
    from . import digest as digest_svc
    from . import doctor as doctor_svc
    from . import suggest as suggest_svc
    path = Path(db_path)
    existed = path.exists()
    seed_result = None
    if force or not existed:
        seed_result = seed_demo(path, force=force)
    conn = db_mod.open_db(path)
    try:
        day = on or DEMO_DATE
        plan = suggest_svc.smart_plan(conn, on=day)
        digest = digest_svc.morning(conn, on=day)
    finally:
        conn.close()
    doctor = doctor_svc.doctor(path, skills_dir=skills_dir, llm_url=llm_url,
                               llm_timeout=llm_timeout, api_key=api_key)
    return {
        "mode": "demo",
        "date": day,
        "db": str(path),
        "existing": existed,
        "seeded": seed_result is not None,
        "seed": {"date": DEMO_DATE, "seed": SEED,
                 "counts": (seed_result or {}).get("counts")},
        "verdict": doctor["verdict"],
        "doctor": doctor,
        "plan": plan,
        "digest": digest,
    }
