"""Informes de gastos (F3): `report month|week` — SELECTs puros sobre la DB.

Incluye: total del periodo, desglose por categoría y tienda, comparativa con el
periodo anterior (Δ € y Δ %), estado de objetivos (F1) y top de items por
importe (desde `trip_items` y `receipts.parsed_json`).

Nota de scope: el informe NO incluye suscripciones/recurrentes (F2 fuera de
scope por decisión 2026-12-17; recuperable en git b7307bd).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

from . import goals as goals_svc
from .core import clean_name, money, parse_date, period_bounds, qty, rows

# Fecha efectiva de un gasto: la de compra del recibo (receipts.date) si el
# gasto viene de un recibo; fallback created_at (y manuales siempre created_at).
EXPENSE_DATE = ("date(COALESCE((SELECT r.date FROM receipts r "
                "WHERE r.id = e.receipt_id), e.created_at))")


def _previous_bounds(period: str, since: str) -> tuple[str, str]:
    """Bounds del periodo anterior (mes o semana) al que empieza en `since`."""
    prev_day = parse_date(since) - timedelta(days=1)
    return period_bounds(period, prev_day)


def _by_clause(by: str | None, alias: str = "e") -> tuple[str, list[object]]:
    """Filtro opcional de atribución familiar (metadata): `member` case-insensitive."""
    if by is None or not str(by).strip():
        return "", []
    return f" AND {alias}.member = ? COLLATE NOCASE", [clean_name(str(by))]


def _clean_by(by: str | None) -> str | None:
    if by is None or not str(by).strip():
        return None
    return clean_name(str(by))


def _totals(conn: sqlite3.Connection, since: str, until: str,
            by: str | None = None) -> tuple[float, int]:
    extra, extra_args = _by_clause(by)
    row = conn.execute(
        "SELECT COALESCE(SUM(e.amount), 0) AS total, COUNT(*) AS n FROM expenses e "
        f"WHERE e.status = 'active' AND {EXPENSE_DATE} BETWEEN date(?) AND date(?)"
        f"{extra}",
        (since, until, *extra_args)).fetchone()
    return money(row[0]), int(row[1])


def _share(part: float, total: float) -> float:
    return round(part / total * 100.0, 1) if total > 0 else 0.0


def _by_category(conn: sqlite3.Connection, since: str, until: str,
                 total: float, by: str | None = None) -> list[dict]:
    out = []
    from .categorize import parent_of
    extra, extra_args = _by_clause(by)
    for r in rows(conn.execute(
            "SELECT e.category AS category, COALESCE(SUM(e.amount), 0) AS total, COUNT(*) AS n "
            f"FROM expenses e WHERE e.status = 'active' AND {EXPENSE_DATE} BETWEEN date(?) AND date(?){extra} "
            "GROUP BY e.category ORDER BY total DESC, e.category COLLATE NOCASE",
            (since, until, *extra_args))):
        t = money(r["total"])
        out.append({"category": r["category"], "parent": parent_of(r["category"], conn),
                    "total": t, "count": int(r["n"]), "pct": _share(t, total)})
    return out


def _by_parent(conn: sqlite3.Connection, since: str, until: str,
               total: float, by: str | None = None) -> list[dict]:
    """Totales por categoría madre (T31) agregando el árbol de categorías."""
    from .categorize import parent_of
    agg: dict[str, dict] = {}
    extra, extra_args = _by_clause(by)
    for r in rows(conn.execute(
            "SELECT e.category AS category, COALESCE(SUM(e.amount), 0) AS total, COUNT(*) AS n "
            f"FROM expenses e WHERE e.status = 'active' AND {EXPENSE_DATE} BETWEEN date(?) AND date(?){extra} "
            "GROUP BY e.category ORDER BY total DESC, e.category COLLATE NOCASE",
            (since, until, *extra_args))):
        parent = parent_of(r["category"], conn) or r["category"]
        entry = agg.setdefault(parent, {"parent": parent, "total": 0.0, "count": 0})
        entry["total"] = money(entry["total"] + money(r["total"]))
        entry["count"] += int(r["n"])
    out = sorted(agg.values(), key=lambda x: (-x["total"], x["parent"]))
    for entry in out:
        entry["pct"] = _share(entry["total"], total)
    return out


def _by_store(conn: sqlite3.Connection, since: str, until: str,
              total: float, by: str | None = None) -> list[dict]:
    out = []
    extra, extra_args = _by_clause(by)
    for r in rows(conn.execute(
            "SELECT COALESCE(s.name, '(sin tienda)') AS store, "
            "COALESCE(SUM(e.amount), 0) AS total, COUNT(*) AS n "
            "FROM expenses e LEFT JOIN stores s ON s.id = e.store_id "
            f"WHERE e.status = 'active' AND {EXPENSE_DATE} BETWEEN date(?) AND date(?){extra} "
            "GROUP BY COALESCE(s.name, '(sin tienda)') "
            "ORDER BY total DESC, store COLLATE NOCASE", (since, until, *extra_args))):
        t = money(r["total"])
        out.append({"store": r["store"], "total": t, "count": int(r["n"]),
                    "pct": _share(t, total)})
    return out


def _top_items(conn: sqlite3.Connection, since: str, until: str,
               top: int = 10, by: str | None = None) -> list[dict]:
    """Top productos por importe en el periodo (trip_items + receipts.parsed_json).

    Con `by` (atribución metadata) solo se incluyen recibos con algún gasto
    atribuido a ese miembro; los viajes (`trip_items`) no tienen atribución y
    se omiten en el informe filtrado.
    """
    agg: dict[tuple[str, str], dict] = {}

    def add(product: str, quantity: float, unit: str, amount: float,
            source: str, store: str | None = None) -> None:
        name = clean_name(product)
        if not name:
            return
        unit_name = clean_name(unit or "ud") or "ud"
        key = (name.casefold(), unit_name.casefold())
        entry = agg.get(key)
        if entry is None:
            entry = {"product": name, "qty": 0.0, "unit": unit_name,
                     "amount": 0.0, "occurrences": 0, "sources": set(),
                     "store": store}
            agg[key] = entry
        entry["qty"] = qty(entry["qty"] + float(quantity or 0))
        entry["amount"] = money(entry["amount"] + float(amount or 0))
        entry["occurrences"] += 1
        entry["sources"].add(source)
        if not entry.get("store") and store:
            entry["store"] = store

    # 1) viajes de compra (trip_items: price = precio unitario)
    if not _clean_by(by):
        for r in rows(conn.execute(
                "SELECT ti.product, ti.quantity, ti.unit, ti.price, s.name AS store "
                "FROM trip_items ti JOIN trips t ON t.id = ti.trip_id "
                "LEFT JOIN stores s ON s.id = t.store_id "
                "WHERE date(t.finished_at) BETWEEN date(?) AND date(?)",
                (since, until))):
            line_amount = money(float(r["quantity"] or 0) * float(r["price"] or 0))
            add(r["product"], r["quantity"], r["unit"], line_amount, "trip", r["store"])

    # 2) recibos aplicados (parsed_json: expense_amount si existe, si no line_total)
    receipt_extra = ""
    receipt_args: list[object] = []
    if _clean_by(by):
        receipt_extra = (" AND EXISTS (SELECT 1 FROM expenses ex WHERE "
                         "ex.receipt_id = r.id AND ex.member = ? COLLATE NOCASE)")
        receipt_args.append(_clean_by(by))
    for r in rows(conn.execute(
            "SELECT r.parsed_json, s.name AS store FROM receipts r "
            "LEFT JOIN stores s ON s.id = (SELECT store_id FROM expenses "
            "  WHERE receipt_id = r.id ORDER BY id LIMIT 1) "
            "WHERE r.applied = 1 "
            "AND date(COALESCE(r.date, r.created_at)) BETWEEN date(?) AND date(?)"
            f"{receipt_extra}",
            (since, until, *receipt_args))):
        try:
            items = json.loads(r["parsed_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(items, dict):
            items = items.get("items", [])
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            name = it.get("product") or it.get("name") or ""
            quantity = float(it.get("qty", it.get("quantity", 1)) or 0)
            unit = it.get("unit") or "ud"
            if it.get("expense_amount") is not None:
                amount = float(it["expense_amount"])
            elif it.get("line_total") is not None:
                amount = float(it["line_total"])
            else:
                amount = quantity * float(it.get("price", 0) or 0)
            add(str(name), quantity, str(unit), amount, "receipt", r["store"])

    out = []
    for e in agg.values():
        out.append({
            "product": e["product"], "qty": qty(e["qty"]), "unit": e["unit"],
            "amount": money(e["amount"]), "occurrences": e["occurrences"],
            "sources": sorted(e["sources"]), "store": e.get("store"),
        })
    out.sort(key=lambda e: (-e["amount"], e["product"].casefold(), e["unit"].casefold()))
    limit = max(1, int(top))
    return out[:limit]


def build_report(conn: sqlite3.Connection, period: str = "month",
                 on: str | None = None, top: int = 10,
                 by: str | None = None) -> dict:
    """Informe de gastos del periodo (`month` o `week`) con comparativa.

    T62: `by` filtra por `expenses.member` (atribución metadata, no permisos);
    sin `by` el informe es idéntico al de siempre. `digest` no usa este filtro.
    """
    if period not in ("month", "week"):
        raise ValueError("El periodo del informe debe ser 'month' o 'week'")
    by_clean = _clean_by(by)
    since, until = period_bounds(period, on)
    prev_since, prev_until = _previous_bounds(period, since)
    total, count = _totals(conn, since, until, by=by_clean)
    prev_total, prev_count = _totals(conn, prev_since, prev_until, by=by_clean)
    delta = money(total - prev_total)
    if prev_total > 0:
        delta_pct = round(delta / prev_total * 100.0, 2)
    elif total == 0:
        delta_pct = 0.0
    else:
        delta_pct = None  # sin gasto en el periodo anterior: % no definido
    direction = "up" if delta > 0 else ("down" if delta < 0 else "same")
    goals = goals_svc.status(conn, on=on)
    forecast = None
    forecast_goal = None
    if period == "month":
        primary = None
        gm = goals_svc.global_monthly_goal(conn)
        if gm:
            primary = next((g for g in goals if g["id"] == gm["id"]), None)
        if primary is None:
            primary = next((g for g in goals if g["period"] == "month"), None)
        if primary is not None:
            forecast = primary.get("forecast")
            forecast_goal = primary["name"]
    return {
        "period": period,
        "label": (since[:7] if period == "month" else f"{since}..{until}"),
        "since": since,
        "until": until,
        "by": by_clean,
        "total": total,
        "count": count,
        "by_category": _by_category(conn, since, until, total, by=by_clean),
        "by_parent": _by_parent(conn, since, until, total, by=by_clean),
        "by_store": _by_store(conn, since, until, total, by=by_clean),
        "comparison": {
            "previous_since": prev_since,
            "previous_until": prev_until,
            "previous_label": (prev_since[:7] if period == "month"
                               else f"{prev_since}..{prev_until}"),
            "previous_total": prev_total,
            "previous_count": prev_count,
            "delta": delta,
            "delta_pct": delta_pct,
            "direction": direction,
        },
        "goals": goals,
        "forecast": forecast,
        "forecast_goal": forecast_goal,
        "top_items": _top_items(conn, since, until, top=top, by=by_clean),
    }


def report_month(conn: sqlite3.Connection, on: str | None = None,
                 top: int = 10, by: str | None = None) -> dict:
    return build_report(conn, period="month", on=on, top=top, by=by)


def report_week(conn: sqlite3.Connection, on: str | None = None,
                top: int = 10, by: str | None = None) -> dict:
    return build_report(conn, period="week", on=on, top=top, by=by)



# --- T51: anomalías por categoría (semana actual vs N semanas previas) ----

def _category_totals(conn: sqlite3.Connection, since: str, until: str,
                     by: str | None = None) -> dict[str, float]:
    """Gasto activo por categoría (tal cual, normalizada) con fecha de compra."""
    agg: dict[str, float] = {}
    extra, extra_args = _by_clause(by)
    for r in rows(conn.execute(
            "SELECT e.category AS category, COALESCE(SUM(e.amount), 0) AS total "
            "FROM expenses e WHERE e.status = 'active' AND "
            f"{EXPENSE_DATE} BETWEEN date(?) AND date(?){extra} GROUP BY e.category",
            (since, until, *extra_args))):
        cat = clean_name(r["category"]).lower() or "(sin categoría)"
        agg[cat] = money(agg.get(cat, 0.0) + money(r["total"]))
    return agg


def report_anomalies(conn: sqlite3.Connection, weeks: int = 4,
                     on: str | None = None,
                     threshold_pct: float = 30.0,
                     min_current: float = 5.0,
                     by: str | None = None) -> dict:
    """Anomalías por categoría (T51): semana actual vs media de N previas.

    - `this_week`: gasto de la semana calendario de `on` (lunes-domingo) por
      **fecha de compra efectiva** (`EXPENSE_DATE`), por categoría
      normalizada (tal como se guarda en `expenses`).
    - `baseline_avg`: media del gasto de las `weeks` semanas calendario
      completas anteriores (cada semana pesa igual; incluye ceros).
    - `delta_pct = (this_week - baseline_avg) / baseline_avg × 100`; si
      `baseline_avg == 0` y `this_week > 0` → `delta_pct = None` (sin base;
      convención igual que informes).
    - `flagged` (y lista `anomalies`): `this_week >= min_current` (5 €) y
      (`abs(delta_pct) >= threshold_pct` (30 %) si hay base; o gasto nuevo
      `baseline_avg == 0` con `this_week >= min_current`).
    """
    weeks = int(weeks)
    if weeks < 1:
        raise ValueError("weeks debe ser >= 1")
    by_clean = _clean_by(by)
    today = parse_date(on)
    cur_since, cur_until = period_bounds("week", today)
    cur_start_d = parse_date(cur_since)
    prev_windows: list[tuple[str, str]] = []
    for i in range(1, weeks + 1):
        ws = cur_start_d - timedelta(days=7 * i)
        we = ws + timedelta(days=6)
        prev_windows.append((ws.isoformat(), we.isoformat()))
    base_since = prev_windows[-1][0]
    base_until = prev_windows[0][1]
    cur = _category_totals(conn, cur_since, cur_until, by=by_clean)
    base_totals: dict[str, float] = {}
    for ws, we in prev_windows:
        for cat, total in _category_totals(conn, ws, we, by=by_clean).items():
            base_totals[cat] = money(base_totals.get(cat, 0.0) + total)
    cats = sorted(set(cur) | set(base_totals))
    categories: list[dict] = []
    anomalies: list[dict] = []
    for cat in cats:
        this_week = money(cur.get(cat, 0.0))
        total_base = money(base_totals.get(cat, 0.0))
        baseline_avg = money(total_base / weeks)
        if baseline_avg > 0:
            delta_pct = round((this_week - baseline_avg) / baseline_avg * 100.0, 2)
            direction = "up" if delta_pct > 0 else ("down" if delta_pct < 0 else "same")
            flagged = (abs(delta_pct) >= float(threshold_pct)
                       and this_week >= float(min_current))
        else:
            delta_pct = None
            direction = "up" if this_week > 0 else "same"
            flagged = this_week >= float(min_current)
        item = {
            "category": cat,
            "this_week": this_week,
            "baseline_avg": baseline_avg,
            "delta_pct": delta_pct,
            "direction": direction,
            "flagged": flagged,
        }
        categories.append(item)
        if flagged:
            anomalies.append({k: v for k, v in item.items() if k != "flagged"})
    return {
        "date": today.isoformat(),
        "weeks": weeks,
        "by": by_clean,
        "threshold_pct": float(threshold_pct),
        "min_current": float(min_current),
        "this_week": {"since": cur_since, "until": cur_until},
        "baseline": {"since": base_since, "until": base_until, "weeks": weeks},
        "categories": categories,
        "anomalies": anomalies,
        "count": len(anomalies),
        "by_direction": {
            "up": sum(1 for a in anomalies if a["direction"] == "up"),
            "down": sum(1 for a in anomalies if a["direction"] == "down"),
        },
    }
