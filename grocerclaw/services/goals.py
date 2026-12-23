"""Objetivos de gasto (`goals`): semanales/mensuales, por categoría opcional."""
from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import timedelta

from . import actions
from .core import clean_name, days_left, money, one, parse_date, period_bounds, rows, tx
from .expenses import category_breakdown, spent_for_goal

PERIOD_ALIASES = {
    "day": "day", "daily": "day",
    "week": "week", "weekly": "week",
    "month": "month", "monthly": "month",
}


def normalize_period(period: str | None) -> str:
    """Normaliza 'daily'/'weekly'/'monthly' → 'day'/'week'/'month'.

    Backward-compat: sin period (None/'') → 'month' (mensual).
    """
    key = str(period).strip().lower() if period is not None else ""
    if not key or key == "none":
        return "month"
    if key not in PERIOD_ALIASES:
        raise ValueError(
            f"Periodo inválido: {period} (usa day/daily, week/weekly o month/monthly)")
    return PERIOD_ALIASES[key]


def goal_window(goal: dict | str | None, today: str | None = None) -> tuple[str, str]:
    """Ventana (start, end) ISO del objetivo según su período (T36).

    - ``daily``/``day`` → el día de `today`.
    - ``weekly``/``week`` → lunes a domingo de la semana de `today`.
    - ``monthly``/``month`` (o sin period, backward-compat) → mes corriente.
    """
    raw = goal.get("period") if isinstance(goal, dict) else goal
    period = normalize_period(raw)
    return period_bounds(period, today)


def _key(value: str) -> str:
    """Clave de comparación: minúsculas y sin acentos ('Alimentación' == 'alimentacion')."""
    decomposed = unicodedata.normalize("NFKD", clean_name(value).casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _row(conn: sqlite3.Connection, name: str) -> dict | None:
    """Busca un objetivo por nombre (casefold Unicode, sin acentos)."""
    key = _key(name)
    for r in rows(conn.execute(
            "SELECT id, name, target_amount, period, category, created_at "
            "FROM goals ORDER BY id")):
        if _key(r["name"]) == key:
            r["target_amount"] = money(r["target_amount"])
            r["period"] = normalize_period(r.get("period"))
            return r
    return None


def set_goal(conn: sqlite3.Connection, name: str, target_amount: float,
             period: str, category: str | None = None) -> dict:
    """Crea o actualiza (por nombre, case-insensitive) un objetivo de gasto."""
    clean = clean_name(name)
    if not clean:
        raise ValueError("El nombre del objetivo no puede estar vacío")
    try:
        period = normalize_period(period)
    except ValueError:
        raise ValueError(
            "El periodo debe ser 'day'/'daily', 'week'/'weekly' o 'month'/'monthly'") from None
    target = money(target_amount)
    if target <= 0:
        raise ValueError("La cantidad objetivo debe ser mayor que 0")
    cat = clean_name(category) if category else None
    existing = _row(conn, clean)
    with tx(conn):
        if existing:
            conn.execute(
                "UPDATE goals SET target_amount = ?, period = ?, category = ? WHERE id = ?",
                (target, period, cat, existing["id"]))
        else:
            conn.execute(
                "INSERT INTO goals(name, target_amount, period, category) VALUES (?, ?, ?, ?)",
                (clean, target, period, cat))
    row = _row(conn, clean)
    assert row is not None
    return row


def global_monthly_goal(conn: sqlite3.Connection) -> dict | None:
    """Presupuesto mensual global del hogar (objetivo month con category NULL).

    Si hay varios, devuelve el primero creado (id menor) para que el resultado
    sea determinista. Tolera period ausente/alias como mensual (T36).
    """
    for r in rows(conn.execute(
            "SELECT id, name, target_amount, period, category, created_at "
            "FROM goals WHERE category IS NULL ORDER BY id")):
        if normalize_period(r.get("period")) == "month":
            r["target_amount"] = money(r["target_amount"])
            r["period"] = "month"
            return r
    return None


def list_goals(conn: sqlite3.Connection) -> list[dict]:
    out = rows(conn.execute(
        "SELECT id, name, target_amount, period, category, created_at "
        "FROM goals ORDER BY name COLLATE NOCASE"))
    for r in out:
        r["target_amount"] = money(r["target_amount"])
        r["period"] = normalize_period(r.get("period"))
    return out


def remove_goal(conn: sqlite3.Connection, name: str) -> bool:
    goal = _row(conn, name)
    if not goal:
        return False
    with tx(conn):
        cur = conn.execute("DELETE FROM goals WHERE id = ?", (goal["id"],))
        actions.record(conn, "goal_remove", {"goal": goal})
    return cur.rowcount > 0


def undo_remove_goal(conn: sqlite3.Connection, name: str) -> dict:
    """Restaura el último objetivo eliminado que coincida con `name`."""
    key = _key(name)

    def match(payload: dict) -> bool:
        goal = payload.get("goal") or {}
        return _key(str(goal.get("name", ""))) == key

    log = actions.latest(conn, "goal_remove", match=match)
    if not log:
        raise ValueError(f"No hay ningún objetivo eliminado que deshacer: {name}")
    goal = log["payload"].get("goal") or {}
    if _row(conn, goal.get("name", "")):
        raise ValueError(f"Ya existe un objetivo llamado '{goal.get('name')}'")
    with tx(conn):
        gid = goal.get("id")
        id_free = (gid is not None and not conn.execute(
            "SELECT 1 FROM goals WHERE id = ?", (gid,)).fetchone())
        if id_free:
            conn.execute(
                "INSERT INTO goals(id, name, target_amount, period, category, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (gid, goal["name"], goal["target_amount"], goal["period"],
                 goal.get("category"), goal.get("created_at")))
        else:
            conn.execute(
                "INSERT INTO goals(name, target_amount, period, category, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (goal["name"], goal["target_amount"], goal["period"],
                 goal.get("category"), goal.get("created_at")))
        actions.mark_undone(conn, log["id"])
        undo_id = actions.record(conn, "goal_remove_undo", {
            "action_id": log["id"], "goal": goal["name"]})
    restored = _row(conn, goal["name"])
    return {"undone": True, "action_id": log["id"], "goal": restored,
            "action_log_id": undo_id}


EFF_DATE_SQL = ("date(COALESCE((SELECT r.date FROM receipts r WHERE r.id = e.receipt_id), "
                "e.created_at))")


def _purchase_date_rows(conn: sqlite3.Connection, since: str, until: str) -> list[dict]:
    """Gastos activos por FECHA DE COMPRA (recibo: receipts.date; si no created_at)."""
    return rows(conn.execute(
        "SELECT e.category AS category, e.amount AS amount, "
        f"{EFF_DATE_SQL} AS eff_date FROM expenses e "
        f"WHERE e.status = 'active' AND {EFF_DATE_SQL} BETWEEN date(?) AND date(?) "
        "ORDER BY eff_date, e.id", (since, until)))


def _forecast(conn: sqlite3.Connection, goal: dict, on, spent: float,
              days: int | None, pace_daily: float | None,
              until: str) -> dict | None:
    """Proyección de cierre del período (mensual o semanal; T32/T36).

    - ``pace_avg_7d``: media diaria de los últimos 7 días (hoy incluido) con
      fechas de COMPRA (T21b/F3) y alcance por árbol de categorías (T31).
    - Mensual: ``projected_month_total`` = spent + pace × días restantes del
      mes; semanal (T36): ``projected_week_total`` = spent + pace × días
      restantes de la semana (hasta el domingo, incluyendo hoy). En ambos
      ``projected_period_total`` es el total proyectado del período.
    - Fallback: si no hay gasto en los últimos 7 días y hay gasto en el
      período: mensual → ``source="pace_f1"`` (identidad F1, proyectado =
      objetivo); semanal → ritmo del gasto de la semana hasta hoy.
    - ``forecast_status``: ok (≤85 %), at_risk (85–100 %), over (>100 %),
      insufficient (sin gastos en el periodo ni en los últimos 7 días: no se
      inventan cifras, proyectado None).
    - ``pace_last7``: lista de 7 días {date, amount} (hoy-6 … hoy).
    - Objetivos diarios → ``None`` (no hay proyección multi-día).
    """
    period = normalize_period(goal.get("period"))
    if period not in ("week", "month"):
        return None
    from .categorize import parent_of
    today = parse_date(on)
    start_day = today - timedelta(days=6)
    mother = parent_of(goal.get("category"), conn) if goal.get("category") else None
    day_items = [(start_day + timedelta(days=i)).isoformat() for i in range(7)]
    per_day = {d: 0.0 for d in day_items}
    for r in _purchase_date_rows(conn, start_day.isoformat(), today.isoformat()):
        if mother is not None and parent_of(r["category"], conn) != mother:
            continue
        d = str(r["eff_date"])
        if d in per_day:
            per_day[d] = money(per_day[d] + float(r["amount"] or 0))
    pace_last7 = [{"date": d, "amount": money(per_day[d])} for d in day_items]
    last7_total = money(sum(per_day.values()))
    target = money(goal["target_amount"])
    days_left_val = int(days if days is not None else days_left(until, on))
    period_start, period_end = goal_window(goal, on)
    base = {
        "on": today.isoformat(),
        "period": period,
        "period_start": period_start,
        "period_end": period_end,
        "target_amount": target,
        "spent": money(spent),
        "days_left": days_left_val,
        "last7_total": last7_total,
        "pace_last7": pace_last7,
    }

    def _projected(total: float | None) -> dict:
        if period == "month":
            return {"projected_month_total": total, "projected_period_total": total}
        return {"projected_week_total": total, "projected_period_total": total}

    def _status_and_pct(projected: float) -> tuple[str, float]:
        pct = round((projected / target) * 100.0, 1) if target > 0 else 0.0
        if pct <= 85.0:
            st = "ok"
        elif pct <= 100.0:
            st = "at_risk"
        else:
            st = "over"
        return st, pct

    if last7_total > 0:
        pace_avg = round(last7_total / 7.0, 2)
        projected = money(spent + pace_avg * days_left_val)
        st, pct = _status_and_pct(projected)
        return {
            **base, **_projected(projected),
            "pace_avg_7d": pace_avg,
            "source": "pace_7d",
            "fallback_used": False,
            "projected_pct": pct,
            "forecast_status": st,
            "reason": None,
        }
    if spent > 0 and period == "month" and pace_daily is not None:
        # Fallback F1: pace_daily = restante / días; proyectar = objetivo
        projected = money(spent + money(pace_daily) * days_left_val)
        # evitar artefactos de redondeo de céntimos: la identidad F1 es target
        if abs(projected - target) <= 0.10:
            projected = target
        st, pct = _status_and_pct(projected)
        return {
            **base, **_projected(projected),
            "pace_avg_7d": money(pace_daily),
            "source": "pace_f1",
            "fallback_used": True,
            "projected_pct": pct,
            "forecast_status": st,
            "reason": "sin gasto en los últimos 7 días; se usa pace_daily F1",
        }
    if spent > 0 and period == "week":
        # Sin gasto en 7 días pero sí en la semana (p. ej. compra futura):
        # ritmo diario de la semana transcurrida hasta hoy.
        elapsed = max((today - parse_date(period_start)).days + 1, 1)
        pace_week = round(money(spent) / elapsed, 2)
        remaining_after_today = max(days_left_val - 1, 0)
        projected = money(spent + pace_week * remaining_after_today)
        st, pct = _status_and_pct(projected)
        return {
            **base, **_projected(projected),
            "pace_avg_7d": pace_week,
            "source": "pace_week",
            "fallback_used": True,
            "projected_pct": pct,
            "forecast_status": st,
            "reason": "sin gasto en los últimos 7 días; se usa ritmo de la semana",
        }
    return {
        **base, **_projected(None),
        "pace_avg_7d": None,
        "source": "insufficient",
        "fallback_used": False,
        "projected_pct": None,
        "forecast_status": "insufficient",
        "reason": "sin gastos en el periodo ni en los últimos 7 días",
    }


def goal_progress(conn: sqlite3.Connection, goal: dict,
                  on: str | None = None) -> dict:
    period = normalize_period(goal.get("period"))
    goal = {**goal, "period": period}
    since, until = goal_window(goal, on)
    today_iso = parse_date(on).isoformat()
    spent_until = min(until, today_iso)  # solo hasta hoy (sin gastos futuros)
    parent = None
    if goal.get("category"):
        from .categorize import parent_of
        parent = parent_of(goal["category"], conn)
    # T31: suma a nivel de categoría MADRE (incluye todas sus subcategorías)
    # T36: week/day por fecha de COMPRA efectiva (la semana/día corriente no
    # arrastra recibos antiguos registrados hoy); month mantiene la semántica
    # de gasto registrado (backward-compat F1/T32 y gate real 187,44 €).
    use_purchase_date = period in ("week", "day")
    spent = spent_for_goal(conn, since, spent_until, goal.get("category"),
                           purchase_date=use_purchase_date)
    breakdown = category_breakdown(conn, since, spent_until, goal.get("category"),
                                   purchase_date=use_purchase_date)
    target = money(goal["target_amount"])
    remaining = money(target - spent)
    pct = round((spent / target) * 100.0, 1) if target > 0 else 0.0
    if spent > target:
        status = "exceeded"
    elif spent >= round(target * 0.8, 2):
        status = "warning"
    else:
        status = "ok"
    # «Seguro para gastar» (F1): solo para objetivos mensuales (globales o por
    # categoría). left_to_spend = presupuesto − gastado; pace_daily = restante
    # entre los días que quedan del mes (incluyendo hoy).
    left_to_spend = None
    pace_daily = None
    days = None
    if period == "month":
        left_to_spend = money(target - spent)
        days = days_left(until, on)
        pace_daily = round(left_to_spend / days, 2)
    forecast = _forecast(conn, goal, on, spent, days, pace_daily, until)
    return {
        "id": goal["id"],
        "name": goal["name"],
        "target_amount": target,
        "period": period,
        "category": goal.get("category"),
        "parent": parent,
        "forecast": forecast,
        "period_start": since,
        "period_end": until,
        "spent": spent,
        "breakdown": breakdown,
        "remaining": remaining,
        "left_to_spend": left_to_spend,
        "pace_daily": pace_daily,
        "days_left": days,
        "pct": pct,
        "status": status,
    }


def status(conn: sqlite3.Connection, on: str | None = None) -> list[dict]:
    return [goal_progress(conn, g, on) for g in list_goals(conn)]


def forecast(conn: sqlite3.Connection, on: str | None = None,
             name: str | None = None) -> dict:
    """Proyección de objetivos (`goal forecast`): JSON determinista.

    Sin ``name`` devuelve todos los objetivos (cada uno con su bloque
    ``forecast`` mensual o semanal; los diarios lo llevan a ``None``). Con
    ``name`` filtra por nombre (casefold sin acentos) y lanza ValueError si no
    existe.
    """
    all_goals = list_goals(conn)
    if name:
        key = _key(name)
        all_goals = [g for g in all_goals if _key(g["name"]) == key]
        if not all_goals:
            raise ValueError(f"Objetivo no encontrado: {name}")
    items = [goal_progress(conn, g, on) for g in all_goals]
    return {"date": parse_date(on).isoformat(), "count": len(items), "goals": items}


# --- T51: proyección fin de mes vs objetivo -------------------------------

import calendar
import re as _re


def _parse_month(month: str | None, on: str | date | None) -> tuple[str, date]:
    """Devuelve (YYYY-MM, fecha de hoy/on) validando --month."""
    today = parse_date(on)
    if month is None or str(month).strip() == "":
        return today.strftime("%Y-%m"), today
    key = str(month).strip()
    if not _re.match(r"^\d{4}-(0[1-9]|1[0-2])$", key):
        raise ValueError(f"Mes inválido: {month} (formato YYYY-MM)")
    return key, today


def _month_end(month_key: str) -> str:
    year, mon = int(month_key[:4]), int(month_key[5:7])
    last = calendar.monthrange(year, mon)[1]
    return f"{year:04d}-{mon:02d}-{last:02d}"


def _complete_weeks_in_month(month_key: str, as_of: str) -> list[tuple[str, str]]:
    """Semanas completas (lunes-domingo) dentro del mes y terminadas <= as_of."""
    month_start = f"{month_key}-01"
    month_end = _month_end(month_key)
    start = parse_date(month_start)
    end = parse_date(month_end)
    as_of_d = parse_date(as_of)
    cursor = start - timedelta(days=start.weekday())  # lunes de la semana
    weeks: list[tuple[str, str]] = []
    while cursor <= end:
        w_start = cursor
        w_end = cursor + timedelta(days=6)
        if w_start >= start and w_end <= end and w_end <= as_of_d:
            weeks.append((w_start.isoformat(), w_end.isoformat()))
        cursor += timedelta(days=7)
    return weeks


def projection(conn: sqlite3.Connection, month: str | None = None,
               on: str | date | None = None,
               name: str | None = None) -> dict:
    """Proyección fin de mes vs objetivo (T51, extiende `goal forecast`).

    Solo objetivos **mensuales** (period=month), globales y por categoría.
    Por objetivo devuelve `{projected, current, goal, variance_pct,
    pace_weekly, confidence, as_of, ...}` (y alias `projected_total`).

    Fórmula (documentada; no modifica `goal forecast`/T50):
    - `current`: gasto registrado del mes hasta `as_of` (misma semántica
      mensual que `goal_progress`/T50: `date(expenses.created_at)` y árbol de
      categorías).
    - Semanas completas del mes (lunes-domingo, dentro del mes, terminadas
      <= `as_of`) con gasto por **fecha de compra efectiva** (recibo si
      existe; si no `created_at`): `pace_weekly` = media ponderada por
      recencia (peso 1..n, la más reciente pesa n).
    - Con **>=2** semanas completas: `projected = current + pace_weekly ×
      (días_restantes/7)` (`pace_basis="complete_weeks_weighted"`).
    - Con **1** semana completa (o semanas completas a cero) y gasto en los
      últimos 7 días: se usa el pace de 7 días del `goal forecast` T32
      (`media diaria redondeada a 2 decimales × días_restantes`;
      `pace_basis="pace_7d"`) para no sobreajustar una sola semana y
      mantener coherencia con `goal forecast`/`suggest insights` (T50).
    - Sin gasto en semanas completas ni en los últimos 7 días: si el mes
      anterior tiene gasto (fecha de compra), `pace_weekly` = gasto mes
      anterior / (días_mes/7) (`pace_basis="previous_month"`, confianza
      baja); si no hay datos, `pace_weekly=0`, `projected=current`,
      confianza baja.
    - `días_restantes`: desde `as_of` hasta fin de mes inclusive (0 si el mes
      ya terminó).
    - `confidence`: alta (>=3 semanas completas), media (1-2 semanas
      completas o pace 7d), baja (fallback mes anterior o sin datos).
    - `variance_pct = (projected - goal) / goal × 100` redondeado 2.
    """
    from . import expenses as expenses_svc
    month_key, today = _parse_month(month, on)
    year, mon = int(month_key[:4]), int(month_key[5:7])
    month_start = f"{month_key}-01"
    month_end = _month_end(month_key)
    if month_key < today.strftime("%Y-%m"):
        as_of_d = parse_date(month_end)
    else:
        as_of_d = min(today, parse_date(month_end))
    as_of = as_of_d.isoformat()
    remaining_days = 0
    if as_of_d < parse_date(month_end):
        remaining_days = (parse_date(month_end) - as_of_d).days + 1
    if as_of_d < parse_date(month_start):
        current_until = month_start
    else:
        current_until = min(as_of, month_end)

    goals = [g for g in list_goals(conn) if normalize_period(g.get("period")) == "month"]
    if name:
        key = _key(name)
        goals = [g for g in goals if _key(g["name"]) == key]
        if not goals:
            raise ValueError(f"Objetivo no encontrado: {name}")

    complete_weeks = _complete_weeks_in_month(month_key, as_of)
    out: list[dict] = []
    for g in goals:
        cat = g.get("category")
        target = money(g["target_amount"])
        current = money(expenses_svc.spent_for_goal(
            conn, month_start, current_until, cat, purchase_date=False))
        # gasto de cada semana completa (fecha de compra efectiva)
        week_spends: list[dict] = []
        for ws, we in complete_weeks:
            amt = money(expenses_svc.spent_for_goal(
                conn, ws, we, cat, purchase_date=True))
            week_spends.append({"since": ws, "until": we, "total": amt})
        n_weeks = len(week_spends)
        last7_start = (as_of_d - timedelta(days=6)).isoformat()
        last7_total = money(expenses_svc.spent_for_goal(
            conn, last7_start, as_of, cat, purchase_date=True))
        pace_daily = None
        basis = "none"
        pace_weekly = 0.0
        confidence = "baja"
        total_complete = money(sum(w["total"] for w in week_spends))
        if n_weeks >= 2 and total_complete > 0:
            # media ponderada por recencia: pesos 1..n (la última pesa n)
            weighted = sum((i + 1) * w["total"] for i, w in enumerate(week_spends))
            denom = sum(i + 1 for i in range(n_weeks))
            pace_weekly = money(weighted / denom) if denom else 0.0
            basis = "complete_weeks_weighted"
            confidence = "alta" if n_weeks >= 3 else "media"
            projected = money(current + pace_weekly * (remaining_days / 7.0))
            pace_daily = round(pace_weekly / 7.0, 2)
        elif last7_total > 0:
            # híbrido coherente con goal forecast/T50 (pace 7 días):
            # 1 semana completa, o semanas completas sin gasto, con gasto reciente
            pace_daily = round(last7_total / 7.0, 2)
            pace_weekly = money(last7_total)
            basis = "pace_7d"
            confidence = "media" if n_weeks >= 1 else "baja"
            projected = money(current + pace_daily * remaining_days)
        elif total_complete > 0:
            # 1 semana completa con gasto pero sin gasto en los últimos 7 días
            pace_weekly = money(week_spends[-1]["total"])
            basis = "complete_weeks_weighted"
            confidence = "media"
            projected = money(current + pace_weekly * (remaining_days / 7.0))
            pace_daily = round(pace_weekly / 7.0, 2)
        else:
            # sin gasto en semanas completas ni últimos 7 días: mes anterior
            prev_end = parse_date(month_start) - timedelta(days=1)
            prev_key = prev_end.strftime("%Y-%m")
            prev_start = f"{prev_key}-01"
            prev_spend = money(expenses_svc.spent_for_goal(
                conn, prev_start, prev_end.isoformat(), cat, purchase_date=True))
            if prev_spend > 0:
                days_in_prev = calendar.monthrange(prev_end.year, prev_end.month)[1]
                pace_weekly = money(prev_spend / (days_in_prev / 7.0))
                basis = "previous_month"
                confidence = "baja"
                projected = money(current + pace_weekly * (remaining_days / 7.0))
                pace_daily = round(pace_weekly / 7.0, 2)
            else:
                pace_weekly = 0.0
                basis = "none"
                confidence = "baja"
                projected = current
        variance = money(projected - target)
        variance_pct = round((projected - target) / target * 100.0, 2) if target > 0 else 0.0
        item = {
            "name": g["name"],
            "goal_name": g["name"],
            "category": cat,
            "month": month_key,
            "current": current,
            "projected": projected,
            "projected_total": projected,
            "goal": target,
            "variance": variance,
            "variance_pct": variance_pct,
            "pace_weekly": pace_weekly,
            "pace_daily": pace_daily,
            "confidence": confidence,
            "as_of": as_of,
            "days_left": remaining_days,
            "remaining_days": remaining_days,
            "weeks_remaining": round(remaining_days / 7.0, 4),
            "pace_basis": basis,
            "complete_weeks": week_spends,
            "last7_total": last7_total,
            "formula": (
                "projected = current + pace_weekly * (remaining_days/7)"
                if basis in ("complete_weeks_weighted", "previous_month")
                else ("projected = current + round(last7_total/7,2) * remaining_days"
                      if basis == "pace_7d" else "projected = current (sin datos)")
            ),
        }
        out.append(item)
    return {"month": month_key, "as_of": as_of, "date": today.isoformat(),
            "count": len(out), "goals": out}
