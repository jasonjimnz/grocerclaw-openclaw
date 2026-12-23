"""T32 (G3): forecast de objetivos — pace 7 días, proyección, estados y fallback."""
from __future__ import annotations

import pytest

from grocerclaw.services import digest as digest_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import reports as reports_svc

ON = "2026-12-17"


def _receipt_expense(conn, rid_amount=30.0, purchase_date="2026-12-16",
                     created_at="2026-12-01 10:00:00", category="alimentacion"):
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text, date) VALUES (?, ?, ?)",
            ("/tmp/f.png", "TOTAL", purchase_date))
        rid = int(cur.lastrowid)
    exp_svc.add_expense(conn, rid_amount, category=category, source="receipt",
                        receipt_id=rid, created_at=created_at)
    return rid


def test_forecast_insufficient_without_data(conn):
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    st = goals_svc.status(conn, on=ON)[0]
    f = st["forecast"]
    assert f["forecast_status"] == "insufficient" and f["source"] == "insufficient"
    assert f["projected_month_total"] is None and f["projected_pct"] is None
    assert f["pace_avg_7d"] is None and f["fallback_used"] is False
    assert f["spent"] == 0.0 and f["target_amount"] == 300.0 and f["days_left"] == 15
    assert f["last7_total"] == 0.0
    assert len(f["pace_last7"]) == 7
    assert [d["date"] for d in f["pace_last7"]] == [
        "2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14",
        "2026-12-15", "2026-12-16", "2026-12-17"]
    assert all(d["amount"] == 0.0 for d in f["pace_last7"])
    assert "sin gastos" in f["reason"]


def test_forecast_pace_7d_projected_math(conn):
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    exp_svc.add_expense(conn, 100.0, category="alimentacion", created_at="2026-12-16 10:00:00")
    exp_svc.add_expense(conn, 50.0, category="alimentacion", created_at="2026-12-10 10:00:00")
    st = goals_svc.status(conn, on=ON)[0]
    assert st["spent"] == 150.0 and st["left_to_spend"] == 150.0
    f = st["forecast"]
    assert f["source"] == "pace_7d" and f["fallback_used"] is False
    assert f["last7_total"] == 100.0
    assert f["pace_avg_7d"] == 14.29  # 100 / 7 = 14.2857 → 14.29
    assert f["days_left"] == 15
    assert f["projected_month_total"] == 364.35  # 150 + 14.29 * 15
    assert f["projected_pct"] == 121.5
    assert f["forecast_status"] == "over"
    amounts = [d["amount"] for d in f["pace_last7"]]
    assert amounts == [0.0, 0.0, 0.0, 0.0, 0.0, 100.0, 0.0]
    assert f["on"] == "2026-12-17" and f["period_end"] == "2026-12-31"
    # el fallback NO se usa si hay gasto en 7 días
    assert "F1" not in (f["reason"] or "")


def test_forecast_uses_purchase_date_and_category_tree(conn):
    # gasto de recibo con fecha de COMPRA fuera de los 7 días (5/12) aunque
    # created_at sea 17/12: cuenta en spent, NO en pace_last7
    _receipt_expense(conn, 30.0, purchase_date="2026-12-05",
                     created_at="2026-12-17 10:00:00", category="alimentacion")
    # gasto de recibo con fecha de compra 16/12 (dentro) y created_at 01/12
    _receipt_expense(conn, 20.0, purchase_date="2026-12-16",
                     created_at="2026-12-01 10:00:00", category="lacteos")
    exp_svc.add_expense(conn, 50.0, category="higiene", created_at="2026-12-16 10:00:00")
    exp_svc.add_expense(conn, 10.0, category="alimentacion", created_at="2026-12-17 10:00:00")
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    goals_svc.set_goal(conn, "Global", 300, "month")
    st = {g["name"]: g for g in goals_svc.status(conn, on=ON)}
    al = st["Alimentación"]
    assert al["spent"] == 60.0  # 30 + 20 + 10 (higiene fuera)
    f = al["forecast"]
    # últimos 7 días (11..17) en ámbito madre alimentacion: lacteos 20 + 10 = 30
    assert f["last7_total"] == 30.0
    assert f["pace_avg_7d"] == 4.29  # 30/7=4.2857
    assert f["projected_month_total"] == 124.35  # 60 + 4.29*15
    assert f["forecast_status"] == "ok" and f["projected_pct"] == 41.4
    amounts = {d["date"]: d["amount"] for d in f["pace_last7"]}
    assert amounts["2026-12-16"] == 20.0 and amounts["2026-12-17"] == 10.0
    assert amounts["2026-12-05"] == 0.0 if "2026-12-05" in amounts else True
    assert sum(amounts.values()) == 30.0
    # global: suma también higiene (50) → last7 80; spent 110
    gl = st["Global"]["forecast"]
    assert gl["spent"] == 110.0 and gl["last7_total"] == 80.0
    assert gl["pace_avg_7d"] == 11.43  # 80/7=11.4285
    assert gl["projected_month_total"] == 281.45  # 110 + 11.43*15
    assert gl["forecast_status"] == "at_risk" and gl["projected_pct"] == 93.8


def test_forecast_status_boundaries(conn):
    goals_svc.set_goal(conn, "Meta", 100, "month")
    # spent 70: 63 fuera de ventana (día 1) + 7 en ventana (día 17)
    exp_svc.add_expense(conn, 63.0, created_at="2026-12-01 10:00:00")
    exp_svc.add_expense(conn, 7.0, created_at="2026-12-17 10:00:00")
    st = goals_svc.status(conn, on=ON)[0]
    f = st["forecast"]
    assert f["last7_total"] == 7.0 and f["pace_avg_7d"] == 1.0  # 7/7
    assert f["projected_month_total"] == 85.0  # 70 + 1.0*15
    assert f["projected_pct"] == 85.0 and f["forecast_status"] == "ok"  # ≤85 ok
    goals_svc.set_goal(conn, "Meta", 99, "month")
    f = goals_svc.status(conn, on=ON)[0]["forecast"]
    assert f["projected_pct"] == 85.9 and f["forecast_status"] == "at_risk"
    goals_svc.set_goal(conn, "Meta", 80, "month")
    f = goals_svc.status(conn, on=ON)[0]["forecast"]
    assert f["projected_pct"] == 106.2 and f["forecast_status"] == "over"
    # exactamente 100 % → at_risk
    goals_svc.set_goal(conn, "Meta", 85, "month")
    f = goals_svc.status(conn, on=ON)[0]["forecast"]
    assert f["projected_pct"] == 100.0 and f["forecast_status"] == "at_risk"


def test_forecast_fallback_pace_f1_when_no_last7_spend(conn):
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    exp_svc.add_expense(conn, 50.0, category="alimentacion", created_at="2026-12-01 10:00:00")
    st = goals_svc.status(conn, on=ON)[0]
    f = st["forecast"]
    assert st["left_to_spend"] == 250.0 and st["pace_daily"] == 16.67
    assert f["last7_total"] == 0.0
    assert f["source"] == "pace_f1" and f["fallback_used"] is True
    assert f["pace_avg_7d"] == 16.67
    assert f["projected_month_total"] == 300.0  # identidad F1 spent+restante
    assert f["projected_pct"] == 100.0 and f["forecast_status"] == "at_risk"
    assert "sin gasto en los últimos 7 días" in f["reason"]
    assert all(d["amount"] == 0.0 for d in f["pace_last7"])


def test_forecast_weekly_goal_projects_week_and_F1_fields_intact(conn):
    goals_svc.set_goal(conn, "Semanal", 25, "week", category="alimentacion")
    exp_svc.add_expense(conn, 10.0, category="alimentacion", created_at="2026-12-16 10:00:00")
    st = goals_svc.status(conn, on=ON)[0]
    # T36: forecast semanal proyecta la SEMANA (no None ni mes)
    assert st["left_to_spend"] is None and st["pace_daily"] is None and st["days_left"] is None
    assert st["spent"] == 10.0 and st["status"] == "ok"
    f = st["forecast"]
    assert f["period"] == "week" and f["period_end"] == "2026-12-20"
    assert f["days_left"] == 4  # jueves 17..domingo 20 incluyendo hoy
    assert f["last7_total"] == 10.0 and f["pace_avg_7d"] == 1.43
    assert f["projected_week_total"] == 15.72  # 10 + 1.43 * 4
    assert f["projected_period_total"] == 15.72
    assert "projected_month_total" not in f
    assert f["projected_pct"] == 62.9 and f["forecast_status"] == "ok"
    assert f["source"] == "pace_7d" and f["fallback_used"] is False
    fc = goals_svc.forecast(conn, on=ON)
    assert fc["count"] == 1 and fc["goals"][0]["forecast"] == f


def test_report_month_includes_forecast_and_digest_line(conn):
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    goals_svc.set_goal(conn, "Hogar", 300, "month")
    exp_svc.add_expense(conn, 100.0, category="alimentacion", created_at="2026-12-16 10:00:00")
    exp_svc.add_expense(conn, 50.0, category="higiene", created_at="2026-12-10 10:00:00")
    rep = reports_svc.report_month(conn, on=ON)
    # objetivo mensual principal = global Hogar (preferido)
    assert rep["forecast_goal"] == "Hogar"
    hogar = next(g for g in rep["goals"] if g["name"] == "Hogar")
    assert rep["forecast"] == hogar["forecast"]
    fc = rep["forecast"]
    # Hogar: spent 150, last7 purchase date includes 16/12 100 (10/12 outside 11..17)
    assert fc["spent"] == 150.0 and fc["last7_total"] == 100.0
    assert fc["projected_month_total"] == 364.35 and fc["forecast_status"] == "over"
    # report week: sin forecast mensual
    wk = reports_svc.report_week(conn, on=ON)
    assert wk["forecast"] is None and wk["forecast_goal"] is None

    dg = digest_svc.morning(conn, on=ON)
    assert dg["budget"]["forecast"] == fc
    lines = dg["text"].splitlines()
    assert all(0 < len(l) < 300 for l in lines)
    assert "📈 Proyección: ~364,35 € (ritmo 7 días) → SUPERADO" in lines
    assert lines.index("📈 Proyección: ~364,35 € (ritmo 7 días) → SUPERADO") == \
        [i for i, l in enumerate(lines) if l.startswith("📊 Presupuesto")][0] + 1


def test_digest_projection_fallback_and_insufficient_lines(conn):
    goals_svc.set_goal(conn, "Hogar", 300, "month")
    # insuficiente: sin gastos
    dg = digest_svc.morning(conn, on=ON)
    assert "📈 Proyección: sin datos suficientes todavía" in dg["text"].splitlines()
    # fallback F1: gasto antiguo (sin gasto en los últimos 7 días)
    exp_svc.add_expense(conn, 50.0, created_at="2026-12-01 10:00:00")
    dg = digest_svc.morning(conn, on=ON)
    line = "📈 Proyección: ~300,00 € (ritmo F1, sin gasto 7 días) → ARRIESGADO"
    assert line in dg["text"].splitlines()
    assert dg["budget"]["forecast"]["source"] == "pace_f1"
    assert all(0 < len(l) < 300 for l in dg["text"].splitlines())


def test_cli_goal_forecast(cli):
    cli("goal", "set", "Alimentación", "300", "month", "--category", "alimentacion")
    cli("goal", "set", "Hogar", "300", "month")  # global mensual (para digest)
    cli("goal", "set", "Semanal", "25", "week", "--category", "alimentacion")
    cli("expense", "add", "100", "--category", "alimentacion", "--date", "2026-12-16")
    cli("expense", "add", "50", "--category", "alimentacion", "--date", "2026-12-10")
    code, out = cli("goal", "forecast", "--on", "2026-12-17", "--name", "alimentacion")
    assert code == 0 and out["date"] == "2026-12-17" and out["count"] == 1
    g = out["goals"][0]
    assert g["name"] == "Alimentación"
    f = g["forecast"]
    assert f["spent"] == 150.0 and f["last7_total"] == 100.0
    assert f["pace_avg_7d"] == 14.29 and f["projected_month_total"] == 364.35
    assert f["forecast_status"] == "over" and f["source"] == "pace_7d"
    # sin filtro: incluye todos (semanal con forecast de SEMANA, no None)
    code, out2 = cli("goal", "forecast", "--on", "2026-12-17")
    assert code == 0 and out2["count"] == 3
    wk = next(g for g in out2["goals"] if g["name"] == "Semanal")
    assert wk["spent"] == 100.0  # solo lo gastado en la semana (16/12)
    wf = wk["forecast"]
    assert wf["period"] == "week" and wf["days_left"] == 4
    assert wf["last7_total"] == 100.0 and wf["pace_avg_7d"] == 14.29
    assert wf["projected_week_total"] == 157.16  # 100 + 14.29*4
    assert wf["forecast_status"] == "over"
    # goal status incluye forecast sin romper F1
    code, gs = cli("goal", "status", "--on", "2026-12-17")
    al = next(g for g in gs["goals"] if g["name"] == "Alimentación")
    assert al["forecast"]["projected_month_total"] == 364.35
    assert al["left_to_spend"] == 150.0 and al["pace_daily"] == 10.0 and al["days_left"] == 15
    # report month (objetivo mensual principal = global Hogar) y digest
    code, rep = cli("report", "month", "--on", "2026-12-17")
    assert code == 0 and rep["forecast"]["projected_month_total"] == 364.35
    assert rep["forecast_goal"] == "Hogar"
    code, dg = cli("digest", "morning", "--on", "2026-12-17")
    lines = dg["text"].splitlines()
    assert "📈 Proyección: ~364,35 € (ritmo 7 días) → SUPERADO" in lines
    assert all(len(l) < 300 for l in lines)
    # nombre inexistente
    code, err = cli("goal", "forecast", "--name", "NoExiste")
    assert code == 1 and "no encontrado" in err["error"]
    # determinista
    code, again = cli("goal", "forecast", "--on", "2026-12-17", "--name", "Alimentación")
    assert again == out
