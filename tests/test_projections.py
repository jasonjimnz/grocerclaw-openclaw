"""T51 (ola 6): goal projection + report anomalies (por categoría)."""
from __future__ import annotations

from pathlib import Path

import pytest

from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import reports as reports_svc

ROOT = Path(__file__).resolve().parents[1]


def _exp(conn, day, amount, category="alimentacion", desc=None):
    return exp_svc.add_expense(conn, amount, category=category,
                               description=desc,
                               created_at=f"{day} 10:00:00")


def _snapshot(conn):
    tabs = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tabs}


# --- goal projection -------------------------------------------------------

def test_projection_weighted_complete_weeks_and_goal_risk(conn):
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    # 3 semanas completas dentro de dic-2026: 50, 100, 150 (pesos 1,2,3)
    for day, amount in (("2026-12-10", 50), ("2026-12-17", 100),
                        ("2026-12-24", 150), ("2026-12-28", 80)):
        _exp(conn, day, amount)
    res = goals_svc.projection(conn, on="2026-12-29", month="2026-12")
    assert res["month"] == "2026-12" and res["as_of"] == "2026-12-29"
    assert res["count"] == 1 and len(res["goals"]) == 1
    p = res["goals"][0]
    for k in ("projected", "current", "goal", "variance_pct",
              "pace_weekly", "confidence", "as_of"):
        assert k in p, k
    assert p["projected_total"] == p["projected"]
    assert p["name"] == "Alimentación" and p["category"] == "alimentacion"
    assert p["current"] == 380.0 and p["goal"] == 300.0
    assert [w["total"] for w in p["complete_weeks"]] == [50.0, 100.0, 150.0]
    assert p["pace_weekly"] == 116.67  # (50*1 + 100*2 + 150*3) / (1+2+3)
    assert p["pace_basis"] == "complete_weeks_weighted"
    assert p["confidence"] == "alta"  # >=3 semanas completas
    assert p["days_left"] == 3 and p["weeks_remaining"] == 0.4286
    # 380 + 116.67 * (3/7) = 430.00
    assert p["projected"] == 430.0
    assert p["variance"] == 130.0 and p["variance_pct"] == 43.33
    assert p["as_of"] == "2026-12-29"

    # digest: sección goal_risk
    dg = digest_svc.morning(conn, on="2026-12-29")
    assert "goal_risk" in dg["sections"]
    assert dg["goal_risk"]["count"] == 1
    assert dg["goal_risk"]["items"][0]["name"] == "Alimentación"
    line = next(l for l in dg["text"].splitlines() if l.startswith("⚠️ Riesgo objetivo"))
    assert "Alimentación" in line and "430,00 €" in line and "+43,33 %" in line
    # alerts: kind goal_drift severity warn
    al = alerts_svc.alerts(conn, on="2026-12-29")
    assert al["counts"]["goal_drift"] == 1
    gd = [a for a in al["alerts"] if a["type"] == "goal_drift"]
    assert len(gd) == 1
    assert gd[0]["kind"] == "goal_drift" and gd[0]["severity"] == "warn"
    assert gd[0]["goal"] == "Alimentación" and gd[0]["projected"] == 430.0
    assert gd[0]["variance_pct"] == 43.33 and gd[0]["confidence"] == "alta"
    assert "Alimentación" in gd[0]["message"]


def test_projection_hybrid_pace7d_matches_goal_forecast(conn):
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    for day, amount in (("2026-12-10", 50), ("2026-12-15", 10),
                        ("2026-12-17", 30)):
        _exp(conn, day, amount)
    on = "2026-12-19"
    res = goals_svc.projection(conn, on=on)
    p = res["goals"][0]
    # 1 semana completa (50) + gasto últimos 7 días (40) → híbrido pace_7d
    assert len(p["complete_weeks"]) == 1
    assert p["last7_total"] == 40.0
    assert p["pace_basis"] == "pace_7d"
    assert p["confidence"] == "media"
    assert p["pace_weekly"] == 40.0 and p["pace_daily"] == 5.71
    assert p["current"] == 90.0
    fc = goals_svc.goal_progress(
        conn, goals_svc.list_goals(conn)[0], on=on)["forecast"]
    assert fc["source"] == "pace_7d"
    assert p["projected"] == fc["projected_month_total"] == 164.23
    assert p["variance_pct"] == round((164.23 - 300) / 300 * 100, 2)
    assert p["days_left"] == 13 and p["weeks_remaining"] == 1.8571
    # sin riesgo (proyectado < objetivo) → sin goal_risk ni goal_drift
    dg = digest_svc.morning(conn, on=on)
    assert "goal_risk" not in dg["sections"]
    al = alerts_svc.alerts(conn, on=on)
    assert al["counts"]["goal_drift"] == 0
    assert all(a["type"] != "goal_drift" for a in al["alerts"])


def test_projection_previous_month_fallback(conn):
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    _exp(conn, "2026-11-15", 140)
    res = goals_svc.projection(conn, on="2026-12-05")
    p = res["goals"][0]
    assert p["complete_weeks"] == []
    assert p["pace_basis"] == "previous_month"
    assert p["confidence"] == "baja"
    # noviembre tiene 30 días: 140 / (30/7) = 32.67 €/semana
    assert p["pace_weekly"] == 32.67
    assert p["current"] == 0.0 and p["days_left"] == 27
    # 0 + 32.67 * (27/7) = 126.01
    assert p["projected"] == 126.01
    assert p["variance_pct"] == 26.01
    assert p["as_of"] == "2026-12-05"
    dg = digest_svc.morning(conn, on="2026-12-05")
    assert "goal_risk" in dg["sections"]


def test_projection_no_data_low_confidence_no_false_positive(conn):
    goals_svc.set_goal(conn, "Hogar", 300, "month")
    p = goals_svc.projection(conn, on="2026-12-19")["goals"][0]
    assert p["current"] == 0.0 and p["projected"] == 0.0
    assert p["goal"] == 300.0 and p["variance_pct"] == -100.0
    assert p["pace_weekly"] == 0.0 and p["pace_basis"] == "none"
    assert p["confidence"] == "baja"
    assert p["variance_pct"] <= 0
    # con gasto corriente sin histórico tampoco inventa riesgo
    _exp(conn, "2026-12-01", 50)
    p2 = goals_svc.projection(conn, on="2026-12-19")["goals"][0]
    assert p2["confidence"] == "baja" and p2["pace_basis"] == "none"
    assert p2["projected"] == 50.0 and p2["variance_pct"] == -83.33
    dg = digest_svc.morning(conn, on="2026-12-19")
    assert "goal_risk" not in dg["sections"]
    al = alerts_svc.alerts(conn, on="2026-12-19")
    assert al["counts"]["goal_drift"] == 0
    assert all(a["type"] != "goal_drift" for a in al["alerts"])


def test_projection_week_goals_ignored_and_month_past_filter(conn):
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    goals_svc.set_goal(conn, "Semana", 20, "week")
    _exp(conn, "2026-11-10", 40)
    _exp(conn, "2026-11-20", 30)
    _exp(conn, "2026-12-17", 80)
    res = goals_svc.projection(conn, month="2026-11", on="2026-12-19")
    # solo objetivo mensual (weekly no aparece)
    assert res["count"] == 1 and res["goals"][0]["name"] == "Alimentación"
    p = res["goals"][0]
    assert res["month"] == "2026-11" and p["as_of"] == "2026-11-30"
    assert p["current"] == 70.0 and p["days_left"] == 0
    assert p["projected"] == 70.0 and p["variance_pct"] == -30.0
    assert p["confidence"] == "alta"  # 4 semanas completas en noviembre
    assert len(p["complete_weeks"]) == 4
    # filtro por nombre
    res_named = goals_svc.projection(conn, on="2026-12-19", name="alimentacion")
    assert res_named["count"] == 1
    with pytest.raises(ValueError, match="Objetivo no encontrado"):
        goals_svc.projection(conn, on="2026-12-19", name="noexiste")
    with pytest.raises(ValueError, match="Mes inválido"):
        goals_svc.projection(conn, month="2026-13")


def test_projection_no_monthly_goals_and_read_only(conn):
    goals_svc.set_goal(conn, "Semana", 20, "week")
    before = _snapshot(conn)
    res = goals_svc.projection(conn, on="2026-12-19")
    rep = reports_svc.report_anomalies(conn, on="2026-12-19")
    assert res["count"] == 0 and res["goals"] == []
    assert rep["count"] == 0 and rep["anomalies"] == []
    assert _snapshot(conn) == before


# --- report anomalies ------------------------------------------------------

def test_anomalies_up_down_noise_and_thresholds(conn):
    # Semana actual (on 2026-12-17): 14-20 dic; baseline 4 semanas: 16-nov..13-dic
    # alimentacion: 60 actual vs 10/semana → +500 % (flag up)
    _exp(conn, "2026-12-16", 60, "alimentacion")
    for day in ("2026-11-18", "2026-11-25", "2026-12-02", "2026-12-10"):
        _exp(conn, day, 10, "alimentacion")
    # transporte: 5 actual vs 20/semana → -75 % (flag down, current justo 5 €)
    _exp(conn, "2026-12-15", 5, "transporte")
    for day in ("2026-11-18", "2026-11-25", "2026-12-02", "2026-12-10"):
        _exp(conn, day, 20, "transporte")
    # snacks: spike +399 % pero actual 4.99 < 5 € → NO flag (ruido)
    _exp(conn, "2026-12-16", 4.99, "snacks")
    for day in ("2026-11-18", "2026-11-25", "2026-12-02", "2026-12-10"):
        _exp(conn, day, 1.0, "snacks")
    # hogar: estable 10 vs 10 → delta 0 %, NO flag
    _exp(conn, "2026-12-16", 10, "hogar")
    for day in ("2026-11-18", "2026-11-25", "2026-12-02", "2026-12-10"):
        _exp(conn, day, 10, "hogar")
    # higiene: 2 € sin baseline → por debajo de 5 €, NO flag
    _exp(conn, "2026-12-16", 2.0, "higiene")

    res = reports_svc.report_anomalies(conn, weeks=4, on="2026-12-17")
    assert res["date"] == "2026-12-17" and res["weeks"] == 4
    assert res["this_week"] == {"since": "2026-12-14", "until": "2026-12-20"}
    assert res["baseline"] == {"since": "2026-11-16", "until": "2026-12-13",
                               "weeks": 4}
    assert res["threshold_pct"] == 30.0 and res["min_current"] == 5.0
    cats = {c["category"]: c for c in res["categories"]}
    assert set(cats) == {"alimentacion", "transporte", "snacks", "hogar",
                         "higiene"}
    ali = cats["alimentacion"]
    assert ali == {"category": "alimentacion", "this_week": 60.0,
                   "baseline_avg": 10.0, "delta_pct": 500.0,
                   "direction": "up", "flagged": True}
    tr = cats["transporte"]
    assert tr["this_week"] == 5.0 and tr["baseline_avg"] == 20.0
    assert tr["delta_pct"] == -75.0 and tr["direction"] == "down"
    assert tr["flagged"] is True
    assert cats["snacks"]["delta_pct"] == 399.0 and cats["snacks"]["flagged"] is False
    assert cats["hogar"]["delta_pct"] == 0.0 and cats["hogar"]["direction"] == "same"
    assert cats["hogar"]["flagged"] is False
    assert cats["higiene"]["delta_pct"] is None and cats["higiene"]["flagged"] is False
    assert res["count"] == 2
    assert [a["category"] for a in res["anomalies"]] == ["alimentacion", "transporte"]
    for a in res["anomalies"]:
        assert set(a) == {"category", "this_week", "baseline_avg",
                          "delta_pct", "direction"}
    assert res["by_direction"] == {"up": 1, "down": 1}

    dg = digest_svc.morning(conn, on="2026-12-17")
    assert "anomalies" in dg["sections"]
    an = dg["anomalies"]
    assert an["count"] == 2 and an["weeks"] == 4
    assert [a["category"] for a in an["items"]] == ["alimentacion", "transporte"]
    lines = [l for l in dg["text"].splitlines() if l.startswith("🔎 Anomalía")]
    assert len(lines) == 2
    assert "alimentacion" in lines[0] and "+500 %" in lines[0]
    assert "transporte" in lines[1] and "-75 %" in lines[1]
    assert all("snacks" not in l for l in dg["text"].splitlines())


def test_anomalies_baseline_zero_new_spending_and_weeks_param(conn):
    # gasto nuevo ≥5 € sin baseline → flag con delta_pct None
    _exp(conn, "2026-12-16", 6.70, "higiene")
    res = reports_svc.report_anomalies(conn, weeks=4, on="2026-12-17")
    assert res["count"] == 1
    a = res["anomalies"][0]
    assert a["category"] == "higiene" and a["this_week"] == 6.7
    assert a["baseline_avg"] == 0.0 and a["delta_pct"] is None
    assert a["direction"] == "up"
    dg = digest_svc.morning(conn, on="2026-12-17")
    line = next(l for l in dg["text"].splitlines() if l.startswith("🔎 Anomalía"))
    assert "higiene" in line and "sin gasto en 4 semanas previas" in line
    # --weeks 2 cambia baseline (solo 2 previas)
    _exp(conn, "2026-12-03", 10, "ocio")
    _exp(conn, "2026-12-10", 10, "ocio")
    _exp(conn, "2026-12-11", 10, "ocio")
    res2 = reports_svc.report_anomalies(conn, weeks=2, on="2026-12-17")
    # ocio: basal 2 semanas = (0? semana 1-7 dic tiene 10 el 3; semana 8-14 tiene 20) = 15 €
    oc = next(c for c in res2["categories"] if c["category"] == "ocio")
    assert oc["baseline_avg"] == 15.0 and oc["this_week"] == 0.0
    assert oc["delta_pct"] == -100.0 and oc["flagged"] is False  # current 0 <5
    res4 = reports_svc.report_anomalies(conn, weeks=4, on="2026-12-17")
    oc4 = next(c for c in res4["categories"] if c["category"] == "ocio")
    assert oc4["baseline_avg"] == 7.5  # 30/4
    with pytest.raises(ValueError, match="weeks"):
        reports_svc.report_anomalies(conn, weeks=0)


def test_anomalies_no_flags_digest_omits_section(conn):
    _exp(conn, "2026-12-16", 10, "alimentacion")
    for day in ("2026-11-18", "2026-11-25", "2026-12-02", "2026-12-10"):
        _exp(conn, day, 10, "alimentacion")
    res = reports_svc.report_anomalies(conn, weeks=4, on="2026-12-17")
    assert res["count"] == 0 and res["anomalies"] == []
    dg = digest_svc.morning(conn, on="2026-12-17")
    assert "anomalies" not in dg["sections"] and "anomalies" not in dg


# --- CLI -------------------------------------------------------------------

def test_cli_goal_projection_and_report_anomalies(cli, conn):
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    _exp(conn, "2026-12-16", 60)
    _exp(conn, "2026-12-10", 10)
    _exp(conn, "2026-12-02", 10)
    _exp(conn, "2026-11-25", 10)
    _exp(conn, "2026-11-18", 10)
    code, out = cli("goal", "projection", "--on", "2026-12-17",
                    "--month", "2026-12")
    assert code == 0 and out["month"] == "2026-12" and out["count"] == 1
    p = out["goals"][0]
    assert p["projected"] > 100 and p["variance_pct"] > 0
    assert p["pace_weekly"] > 0 and p["confidence"] in ("alta", "media", "baja")
    assert p["as_of"] == "2026-12-17"
    code, err = cli("goal", "projection", "--month", "2026-13")
    assert code == 1 and "Mes inválido" in err["error"]
    code, out = cli("report", "anomalies", "--weeks", "4",
                    "--on", "2026-12-17", "--json")
    assert code == 0 and out["weeks"] == 4 and out["count"] >= 1
    ali = next(a for a in out["anomalies"] if a["category"] == "alimentacion")
    assert ali["this_week"] == 60.0 and ali["baseline_avg"] == 10.0
    assert ali["delta_pct"] == 500.0 and ali["direction"] == "up"
    code, err = cli("report", "anomalies", "--weeks", "0",
                    "--on", "2026-12-17")
    assert code == 1 and "weeks" in err["error"]


def test_skill_reports_documents_projection_and_anomalies():
    txt = (ROOT / "skills" / "reports" / "SKILL.md").read_text(encoding="utf-8")
    assert "goal projection" in txt and "report anomalies" in txt
    assert "confidence" in txt and "variance_pct" in txt
    assert "baseline_avg" in txt and "delta_pct" in txt
