"""Gastos (`expenses`): registro y resumen por periodo/categoría."""
from __future__ import annotations

import sqlite3
from datetime import datetime

from .core import clean_name, days_left, money, one, period_bounds, rows, tx
from .stores import create_store, find_store


def _decorate(row: dict) -> dict:
    row["amount"] = money(row["amount"])
    return row


def add_expense(conn: sqlite3.Connection, amount: float, store: str | None = None,
                category: str | None = None, source: str = "manual",
                created_at: str | None = None,
                receipt_id: int | None = None,
                description: str | None = None,
                memo: str | None = None,
                member: str | None = None) -> dict:
    value = money(amount)
    if value <= 0:
        raise ValueError("El importe debe ser mayor que 0")
    if source not in ("manual", "cart", "receipt", "bank_csv"):
        raise ValueError(f"Origen inválido: {source}")
    store_obj = create_store(conn, store) if store else None
    if category is None or not str(category).strip():
        from .categorize import categorize
        category_value, _source = categorize(description=description, store=store,
                                             db=conn)
    else:
        category_value = clean_name(category)
    if created_at:
        created = str(created_at).strip().replace("T", " ")
    else:
        created = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with tx(conn):
        desc = clean_name(description) if description else None
        memo_value = clean_name(memo) if memo else None
        member_value = clean_name(member) if member else None
        cur = conn.execute(
            "INSERT INTO expenses(amount, store_id, category, created_at, source, "
            "receipt_id, description, memo, member) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (value, store_obj["id"] if store_obj else None, category_value,
             created, source, receipt_id, desc if desc else None, memo_value,
             member_value if member_value else None))
        expense_id = cur.lastrowid
    row = get_expense(conn, int(expense_id))  # type: ignore[arg-type]
    assert row is not None
    return row


def get_expense(conn: sqlite3.Connection, expense_id: int) -> dict | None:
    r = one(conn.execute(
        "SELECT e.id, e.amount, e.store_id, s.name AS store, e.category, "
        "e.created_at, e.source, e.receipt_id, e.description, e.memo, e.member, e.status "
        "FROM expenses e LEFT JOIN stores s ON s.id = e.store_id WHERE e.id = ?",
        (expense_id,)))
    return _decorate(r) if r else None


def list_expenses(conn: sqlite3.Connection, limit: int = 50,
                  include_undone: bool = False,
                  by: str | None = None) -> list[dict]:
    conds: list[str] = []
    args: list[object] = []
    if not include_undone:
        conds.append("e.status = 'active'")
    if by is not None and str(by).strip():
        conds.append("e.member = ? COLLATE NOCASE")
        args.append(clean_name(str(by)))
    where = ("WHERE " + " AND ".join(conds) + " ") if conds else ""
    args.append(max(1, int(limit)))
    return [_decorate(r) for r in rows(conn.execute(
        "SELECT e.id, e.amount, e.store_id, s.name AS store, e.category, "
        "e.created_at, e.source, e.receipt_id, e.description, e.memo, e.member, e.status "
        "FROM expenses e LEFT JOIN stores s ON s.id = e.store_id "
        f"{where}ORDER BY e.created_at DESC, e.id DESC LIMIT ?", tuple(args)))]


def _share(part: float, total: float) -> float:
    return round(float(part) / float(total) * 100.0, 1) if total else 0.0


def spent_between(conn: sqlite3.Connection, since: str, until: str,
                  category: str | None = None) -> float:
    """Gasto acumulado entre dos fechas ISO (incluidas)."""
    args: list[object] = [since, until]
    sql = ("SELECT COALESCE(SUM(amount), 0) AS spent FROM expenses "
           "WHERE status = 'active' AND date(created_at) BETWEEN date(?) AND date(?)")
    if category:
        sql += " AND category = ? COLLATE NOCASE"
        args.append(clean_name(category))
    r = one(conn.execute(sql, tuple(args)))
    return money(r["spent"]) if r else 0.0


_EFF_PURCHASE_DATE = (
    "date(COALESCE((SELECT r.date FROM receipts r WHERE r.id = e.receipt_id), "
    "e.created_at))")


def spent_for_goal(conn: sqlite3.Connection, since: str, until: str,
                   category: str | None = None,
                   purchase_date: bool = False) -> float:
    """Gasto del periodo para un objetivo (T31): suma a nivel de categoría MADRE.

    ``category=None`` → todos los gastos activos del periodo (objetivo global).
    Si la categoría pertenece a un árbol (p. ej. `alimentacion`), suma la madre
    y todas sus subcategorías (lacteos, bebida, carnicos, huerto, horneados…).
    Si es desconocida, su madre es ella misma (solo esa categoría).
    ``purchase_date=True`` (T36) filtra por fecha de COMPRA efectiva
    (receipts.date si el gasto viene de recibo; si no created_at).
    """
    date_expr = _EFF_PURCHASE_DATE if purchase_date else "date(e.created_at)"
    if not category or not str(category).strip():
        row = conn.execute(
            "SELECT COALESCE(SUM(e.amount), 0) FROM expenses e "
            f"WHERE e.status = 'active' AND {date_expr} BETWEEN date(?) AND date(?)",
            (since, until)).fetchone()
        return money(row[0] if row else 0.0)
    from .categorize import children_of
    scope = children_of(category, conn)
    rows_all = rows(conn.execute(
        "SELECT e.category AS category, e.amount AS amount FROM expenses e "
        f"WHERE e.status = 'active' AND {date_expr} BETWEEN date(?) AND date(?)",
        (since, until)))
    from .categorize import parent_of
    total = 0.0
    for r in rows_all:
        if parent_of(r["category"], conn) in scope:
            total += float(r["amount"] or 0)
    return money(total)


def category_breakdown(conn: sqlite3.Connection, since: str, until: str,
                       category: str | None = None,
                       purchase_date: bool = False) -> list[dict]:
    """Desglose por categoría (subcategoría) dentro del alcance de un objetivo."""
    from .categorize import parent_of
    date_expr = _EFF_PURCHASE_DATE if purchase_date else "date(e.created_at)"
    rows_all = rows(conn.execute(
        "SELECT e.category AS category, e.amount AS amount FROM expenses e "
        f"WHERE e.status = 'active' AND {date_expr} BETWEEN date(?) AND date(?)",
        (since, until)))
    mother = parent_of(category, conn) if category else None
    agg: dict[str, dict] = {}
    for r in rows_all:
        cat = clean_name(r["category"]).lower()
        if mother is not None and parent_of(cat, conn) != mother:
            continue
        entry = agg.setdefault(cat, {"category": cat, "parent": parent_of(cat, conn),
                                     "amount": 0.0, "count": 0})
        entry["amount"] = money(entry["amount"] + float(r["amount"] or 0))
        entry["count"] += 1
    out = sorted(agg.values(), key=lambda x: (-x["amount"], x["category"]))
    return out


def summary(conn: sqlite3.Connection, period: str = "week",
            category: str | None = None, on: str | None = None) -> dict:
    since, until = period_bounds(period, on)
    args: list[object] = [since, until]
    where = "WHERE e.status = 'active' AND date(e.created_at) BETWEEN date(?) AND date(?)"
    if category:
        where += " AND e.category = ? COLLATE NOCASE"
        args.append(clean_name(category))
    total_row = one(conn.execute(
        f"SELECT COALESCE(SUM(e.amount), 0) AS total, COUNT(*) AS n FROM expenses e {where}",
        tuple(args)))
    total = money(total_row["total"]) if total_row else 0.0
    count = int(total_row["n"]) if total_row else 0
    by_category = [
        {"category": r["category"], "total": money(r["total"]), "count": int(r["n"])}
        for r in rows(conn.execute(
            f"SELECT e.category AS category, SUM(e.amount) AS total, COUNT(*) AS n "
            f"FROM expenses e {where} GROUP BY e.category ORDER BY total DESC, category COLLATE NOCASE",
            tuple(args)))]
    by_store = [
        {"store": r["store"], "total": money(r["total"]), "count": int(r["n"])}
        for r in rows(conn.execute(
            f"SELECT COALESCE(s.name, '(sin tienda)') AS store, SUM(e.amount) AS total, "
            f"COUNT(*) AS n FROM expenses e LEFT JOIN stores s ON s.id = e.store_id "
            f"{where} GROUP BY COALESCE(s.name, '(sin tienda)') "
            f"ORDER BY total DESC, store COLLATE NOCASE", tuple(args)))]
    # F1: «seguro para gastar» si existe presupuesto mensual global (category NULL)
    left_to_spend = None
    daily_pace = None
    days = None
    budget_goal = None
    budget_target = None
    if period == "month" and not category:
        from .goals import global_monthly_goal
        goal = global_monthly_goal(conn)
        if goal:
            budget_goal = goal["name"]
            budget_target = money(goal["target_amount"])
            left_to_spend = money(budget_target - total)
            days = days_left(until, on)
            daily_pace = round(left_to_spend / days, 2)
    # T31: agregado por categoría madre (sin romper `by_category` actual)
    from .categorize import parent_of
    parent_agg: dict[str, dict] = {}
    for c in by_category:
        parent = parent_of(c["category"], conn) or c["category"]
        entry = parent_agg.setdefault(parent, {"parent": parent, "total": 0.0, "count": 0})
        entry["total"] = money(entry["total"] + c["total"])
        entry["count"] += c["count"]
    by_parent = sorted(parent_agg.values(), key=lambda x: (-x["total"], x["parent"]))
    for p in by_parent:
        p["pct"] = _share(p["total"], total)
    return {
        "period": period,
        "since": since,
        "until": until,
        "category": clean_name(category) if category else None,
        "total": total,
        "count": count,
        "by_category": by_category,
        "by_parent": by_parent,
        "by_store": by_store,
        "left_to_spend": left_to_spend,
        "daily_pace": daily_pace,
        "days_left": days,
        "budget_goal": budget_goal,
        "budget_target": budget_target,
    }
