"""T36: períodos de objetivo (weekly/monthly/daily), ventana y forecast semanal."""
from __future__ import annotations

import sqlite3

import pytest

from grocerclaw import db as db_mod
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import reports as reports_svc

ON = "2026-12-17"


def _receipt_expense(conn, amount, purchase_date, category="alimentacion",
                     created_at="2026-12-17 10:00:00"):
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
            ("/tmp/t36.png", "TOTAL", purchase_date))
        rid = int(cur.lastrowid)
    exp_svc.add_expense(conn, amount, category=category, source="receipt",
                        receipt_id=rid, created_at=created_at)
    return rid


# --- helper goal_window / normalize_period --------------------------------

def test_normalize_period_aliases_and_missing_default_month():
    assert goals_svc.normalize_period("weekly") == "week"
    assert goals_svc.normalize_period("week") == "week"
    assert goals_svc.normalize_period("monthly") == "month"
    assert goals_svc.normalize_period("month") == "month"
    assert goals_svc.normalize_period("daily") == "day"
    assert goals_svc.normalize_period("day") == "day"
    # backward-compat: sin period → monthly
    assert goals_svc.normalize_period(None) == "month"
    assert goals_svc.normalize_period("") == "month"
    with pytest.raises(ValueError):
        goals_svc.normalize_period("year")


def test_goal_window_by_period_and_weekdays():
    # 2026-12-17 es jueves
    assert goals_svc.goal_window({"period": "week"}, ON) == ("2026-12-14", "2026-12-20")
    assert goals_svc.goal_window({"period": "weekly"}, ON) == ("2026-12-14", "2026-12-20")
    assert goals_svc.goal_window({"period": "month"}, ON) == ("2026-12-01", "2026-12-31")
    assert goals_svc.goal_window({"period": "monthly"}, ON) == ("2026-12-01", "2026-12-31")
    assert goals_svc.goal_window({"period": "day"}, ON) == ("2026-12-17", "2026-12-17")
    assert goals_svc.goal_window({"period": "daily"}, ON) == ("2026-12-17", "2026-12-17")
    # sin period → monthly (default)
    assert goals_svc.goal_window({}, ON) == ("2026-12-01", "2026-12-31")
    assert goals_svc.goal_window({"period": None}, ON) == ("2026-12-01", "2026-12-31")
    with pytest.raises(ValueError):
        goals_svc.goal_window({"period": "year"}, ON)


def test_set_goal_accepts_aliases_and_stores_canonical(conn):
    g1 = goals_svc.set_goal(conn, "Semanal", 25, "weekly", category="alimentacion")
    assert g1["period"] == "week"
    g2 = goals_svc.set_goal(conn, "Mensual", 300, "monthly")
    assert g2["period"] == "month"
    g3 = goals_svc.set_goal(conn, "Diario", 5, "daily")
    assert g3["period"] == "day"
    by = {g["name"]: g for g in goals_svc.list_goals(conn)}
    assert by["Semanal"]["period"] == "week"
    assert by["Mensual"]["period"] == "month"
    assert by["Diario"]["period"] == "day"


# --- status por ventana ----------------------------------------------------

def test_status_weekly_daily_monthly_windows_and_purchase_dates(conn):
    goals_svc.set_goal(conn, "Mensual", 300, "month", category="alimentacion")
    goals_svc.set_goal(conn, "Semanal", 25, "week", category="alimentacion")
    goals_svc.set_goal(conn, "Diario", 5, "day", category="alimentacion")
    # A: 29/11 (fuera de diciembre y de la semana) creado 17/12
    _receipt_expense(conn, 48.53, "2026-11-29")
    # B: domingo 13/12 (fuera de la semana actual; dentro del mes y últimos 7)
    _receipt_expense(conn, 60.0, "2026-12-13")
    # C: martes 15/12 (semana actual, no hoy)
    _receipt_expense(conn, 10.0, "2026-12-15")
    # D: jueves 17/12 (hoy), subcategoría del árbol (lacteos → alimentacion)
    _receipt_expense(conn, 5.0, "2026-12-17", category="lacteos")
    # E: higiene fuera del alcance alimentacion
    _receipt_expense(conn, 20.0, "2026-11-29", category="higiene")
    # F: gasto manual de hoy (fallback created_at)
    exp_svc.add_expense(conn, 3.0, category="alimentacion",
                        created_at="2026-12-17 11:00:00")
    st = {g["name"]: g for g in goals_svc.status(conn, on=ON)}
    # mensual: se mantiene la semántica de gasto registrado (created_at)
    mens = st["Mensual"]
    assert mens["period"] == "month"
    assert (mens["period_start"], mens["period_end"]) == ("2026-12-01", "2026-12-31")
    assert mens["spent"] == 126.53  # A48.53+B60+C10+D5+F3 (E higiene fuera)
    # semanal: lunes 14 a domingo 20, SOLO hasta hoy, fecha de compra efectiva
    sem = st["Semanal"]
    assert sem["period"] == "week"
    assert (sem["period_start"], sem["period_end"]) == ("2026-12-14", "2026-12-20")
    assert sem["spent"] == 18.0  # C10 + D5 + F3; excluye 13/12 (B) y 29/11 (A)
    assert round(sum(x["amount"] for x in sem["breakdown"]), 2) == 18.0
    bd = {x["category"]: x for x in sem["breakdown"]}
    assert bd["alimentacion"]["amount"] == 13.0  # C10 + F3
    assert bd["lacteos"]["amount"] == 5.0        # D5 (subcategoría del árbol)
    assert sem["pct"] == 72.0 and sem["status"] == "ok"
    # diario: solo hoy 17/12
    dia = st["Diario"]
    assert dia["period"] == "day"
    assert (dia["period_start"], dia["period_end"]) == ("2026-12-17", "2026-12-17")
    assert dia["spent"] == 8.0  # D5 + F3; excluye 15/12 (C)
    assert dia["pct"] == 160.0 and dia["status"] == "exceeded"
    # F1 intacto: solo el mensual tiene left_to_spend/pace_daily/days_left
    assert mens["left_to_spend"] == 173.47 and mens["days_left"] == 15
    assert sem["left_to_spend"] is None and sem["pace_daily"] is None and sem["days_left"] is None
    assert dia["left_to_spend"] is None and dia["pace_daily"] is None and dia["days_left"] is None
    # el dinero gastado el 15/12 (C) sí está en la semana pero no en el día
    # y el 13/12 (B) está en el mes pero no en la semana


def test_weekly_goal_excludes_future_dates_after_today(conn):
    goals_svc.set_goal(conn, "Semanal", 25, "week", category="alimentacion")
    _receipt_expense(conn, 12.0, "2026-12-17")  # hoy
    _receipt_expense(conn, 99.0, "2026-12-19")  # sábado futuro (aún no cuenta)
    sem = goals_svc.status(conn, on=ON)[0]
    assert sem["spent"] == 12.0
    assert sem["period_end"] == "2026-12-20"


# --- forecast semanal ------------------------------------------------------

def test_weekly_forecast_projects_week_with_7d_pace(conn):
    goals_svc.set_goal(conn, "Semanal", 25, "week", category="alimentacion")
    _receipt_expense(conn, 20.0, "2026-12-13")  # en últimos 7, fuera de semana
    _receipt_expense(conn, 10.0, "2026-12-15")
    _receipt_expense(conn, 2.5, "2026-12-17", category="lacteos")
    sem = goals_svc.status(conn, on=ON)[0]
    assert sem["spent"] == 12.5
    f = sem["forecast"]
    assert f is not None and f["period"] == "week"
    assert f["period_start"] == "2026-12-14" and f["period_end"] == "2026-12-20"
    assert f["days_left"] == 4  # jueves 17..domingo 20 incluyendo hoy
    assert f["last7_total"] == 32.5  # 20 (13/12) + 10 + 2.5
    assert f["pace_avg_7d"] == 4.64  # 32.5/7 = 4.642857
    expected = round(12.5 + 4.64 * 4, 2)  # 31.06
    assert f["projected_week_total"] == expected == 31.06
    assert f["projected_period_total"] == 31.06
    assert "projected_month_total" not in f
    assert f["projected_pct"] == 124.2 and f["forecast_status"] == "over"
    assert f["source"] == "pace_7d" and f["fallback_used"] is False
    # no es la proyección mensual (15 días)
    assert f["projected_week_total"] != round(12.5 + 4.64 * 15, 2)
    # goal forecast devuelve lo mismo
    fc = goals_svc.forecast(conn, on=ON)
    assert fc["count"] == 1 and fc["goals"][0]["forecast"] == f


def test_weekly_forecast_insufficient_and_daily_none(conn):
    goals_svc.set_goal(conn, "Semanal", 25, "week", category="alimentacion")
    goals_svc.set_goal(conn, "Diario", 5, "day", category="alimentacion")
    st = {g["name"]: g for g in goals_svc.status(conn, on=ON)}
    wf = st["Semanal"]["forecast"]
    assert wf is not None and wf["forecast_status"] == "insufficient"
    assert wf["projected_week_total"] is None and wf["projected_pct"] is None
    assert wf["source"] == "insufficient"
    assert "sin gastos" in wf["reason"]
    # diario sin forecast multi-día
    assert st["Diario"]["forecast"] is None
    fc = goals_svc.forecast(conn, on=ON)
    by = {g["name"]: g for g in fc["goals"]}
    assert by["Semanal"]["forecast"] is not None
    assert by["Diario"]["forecast"] is None


def test_monthly_forecast_still_uses_month_days(conn):
    goals_svc.set_goal(conn, "Mensual", 300, "month", category="alimentacion")
    _receipt_expense(conn, 10.0, "2026-12-16")
    m = goals_svc.status(conn, on=ON)[0]
    f = m["forecast"]
    assert f["period"] == "month" and f["days_left"] == 15
    # 10/7 = 1.428571 → 1.43; 10 + 1.43*15 = 31.45
    assert f["projected_month_total"] == 31.45
    assert f["projected_period_total"] == 31.45
    assert "projected_week_total" not in f


# --- report month coherente ------------------------------------------------

def test_report_month_goals_periods_match_goal_status(conn):
    goals_svc.set_goal(conn, "Mensual", 300, "month", category="alimentacion")
    goals_svc.set_goal(conn, "Semanal", 25, "week", category="alimentacion")
    _receipt_expense(conn, 50.0, "2026-12-13")
    _receipt_expense(conn, 10.0, "2026-12-15")
    exp_svc.add_expense(conn, 4.0, category="alimentacion", created_at="2026-12-17 09:00:00")
    rep = reports_svc.report_month(conn, on=ON)
    rep_goals = {g["name"]: g for g in rep["goals"]}
    status = {g["name"]: g for g in goals_svc.status(conn, on=ON)}
    assert rep_goals["Mensual"]["spent"] == status["Mensual"]["spent"] == 64.0
    assert rep_goals["Semanal"]["spent"] == status["Semanal"]["spent"] == 14.0
    for name in ("Mensual", "Semanal"):
        assert rep_goals[name]["period"] == status[name]["period"]
        assert rep_goals[name]["period_start"] == status[name]["period_start"]
        assert rep_goals[name]["period_end"] == status[name]["period_end"]
    assert rep_goals["Semanal"]["period"] == "week"
    assert rep_goals["Mensual"]["period"] == "month"


# --- migración y CLI -------------------------------------------------------

def test_migration_old_goals_check_allows_day(tmp_path):
    old = tmp_path / "old.db"
    raw = sqlite3.connect(old)
    raw.executescript("""
        CREATE TABLE goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            target_amount REAL NOT NULL,
            period TEXT NOT NULL CHECK (period IN ('week', 'month')),
            category TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
        INSERT INTO goals(name, target_amount, period) VALUES ('Viejo', 40, 'week');
    """)
    raw.commit()
    raw.close()
    c = db_mod.open_db(old)
    try:
        old_goal = goals_svc.list_goals(c)[0]
        assert old_goal["name"] == "Viejo" and old_goal["period"] == "week"
        new_goal = goals_svc.set_goal(c, "Diario", 5, "daily")
        assert new_goal["period"] == "day"
        assert len(goals_svc.list_goals(c)) == 2
    finally:
        c.close()
    c2 = db_mod.open_db(old)  # idempotente
    try:
        assert len(goals_svc.list_goals(c2)) == 2
        sql = c2.execute("SELECT sql FROM sqlite_master WHERE name='goals'").fetchone()[0]
        assert "'day'" in sql.lower()
    finally:
        c2.close()


def test_cli_goal_period_aliases_and_weekly_forecast(cli):
    code, out = cli("goal", "set", "Semanal", "25", "weekly", "--category", "alimentacion")
    assert code == 0 and out["goal"]["period"] == "week"
    code, out = cli("goal", "set", "Diario", "5", "daily")
    assert code == 0 and out["goal"]["period"] == "day"
    cli("expense", "add", "10", "--category", "alimentacion", "--date", "2026-12-16")
    cli("expense", "add", "2", "--category", "alimentacion", "--date", "2026-12-17")
    code, st = cli("goal", "status", "--on", ON)
    by = {g["name"]: g for g in st["goals"]}
    assert by["Semanal"]["spent"] == 12.0
    assert by["Semanal"]["forecast"]["period"] == "week"
    assert by["Semanal"]["forecast"]["days_left"] == 4
    code, fc = cli("goal", "forecast", "--on", ON, "--name", "Semanal")
    # last7=12, pace 12/7=1.714→1.71, 12 + 1.71*4 = 18.84
    assert code == 0 and fc["goals"][0]["forecast"]["projected_week_total"] == 18.84
    code, dia = cli("goal", "forecast", "--on", ON, "--name", "Diario")
    assert code == 0 and dia["goals"][0]["forecast"] is None
    assert dia["goals"][0]["spent"] == 2.0
