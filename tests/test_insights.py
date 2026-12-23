"""T50 (ola 6): suggest insights — recurrencia + proactividad (solo propuestas)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from grocerclaw.cli import main
from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import settings as settings_svc
from grocerclaw.services import stores as stores_svc
from grocerclaw.services import suggest as svc

ROOT = Path(__file__).resolve().parents[1]


def _buy(conn, day, product, amount=2.0, category="alimentacion"):
    exp_svc.add_expense(conn, amount, category=category, description=product,
                        created_at=f"{day} 10:00:00")


def _snapshot(conn):
    tabs = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tabs}


# --- normalización de nombres ---------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("Tomate", "tomate"),
    ("TOMÁTE", "tomate"),
    ("Tomate 1 kg", "tomate"),
    ("tomate 1kg", "tomate"),
    ("Tomate (500 g)", "tomate"),
    ("Aceite de oliva 500ml", "aceite de oliva"),
    ("Leche 1 L", "leche"),
    ("Coca-Cola 2 uds", "coca-cola"),
    ("Pan de 500 g", "pan"),
    ("  Yogur   pack  ", "yogur"),
    ("Arroz", "arroz"),
])
def test_normalize_product_name(raw, expected):
    assert svc.normalize_product_name(raw) == expected


# --- recurring_due ---------------------------------------------------------

def test_recurring_due_three_regular_purchases(conn):
    for day in ("2026-11-20", "2026-11-27", "2026-12-04"):
        _buy(conn, day, "Tomate 1 kg", amount=3.0)
    res = svc.insights(conn, on="2026-12-14")
    rec = [i for i in res["insights"] if i["kind"] == "recurring_due"]
    assert len(rec) == 1
    it = rec[0]
    assert set(it) == {"id", "kind", "product", "evidence", "action",
                       "severity", "reversible"}
    assert it["product"] == "tomate"
    assert it["id"] == "recurring_due:tomate"
    assert it["severity"] in ("info", "warn") and it["reversible"] is True
    assert it["evidence"]["dates"] == ["2026-11-20", "2026-11-27", "2026-12-04"]
    assert it["evidence"]["observations"] == 3
    assert it["evidence"]["avg_interval_days"] == 7.0
    assert it["evidence"]["deviation_pct"] == 0.0
    assert it["evidence"]["days_since_last"] == 10
    assert len(it["evidence"]["purchases"]) == 3
    assert all(p["amount"] == 3.0 and p["date"] for p in it["evidence"]["purchases"])
    assert "\n" not in it["action"]
    assert "cada ~7 días" in it["action"]
    assert "la última hace 10 días" in it["action"]
    assert "añadir a la cesta" in it["action"]


def test_recurring_due_normalizes_names_and_accents(conn):
    _buy(conn, "2026-11-20", "Tomate 1 kg", 2.0)
    _buy(conn, "2026-11-27", "tomate", 2.5)
    _buy(conn, "2026-12-04", "TOMÁTE 500 g", 3.0)
    res = svc.insights(conn, on="2026-12-14")
    rec = [i for i in res["insights"] if i["kind"] == "recurring_due"]
    assert len(rec) == 1 and rec[0]["product"] == "tomate"
    assert rec[0]["evidence"]["observations"] == 3


def test_recurring_deviation_under_50_percent(conn):
    # intervalos 7 y 9 → media 8, desviación 12.5 % (<50 %) → insight
    for day in ("2026-11-20", "2026-11-27", "2026-12-06"):
        _buy(conn, day, "leche", 1.20)
    rec = [i for i in svc.insights(conn, on="2026-12-16")["insights"]
           if i["kind"] == "recurring_due"]
    assert len(rec) == 1
    assert rec[0]["evidence"]["avg_interval_days"] == 8.0
    assert rec[0]["evidence"]["deviation_pct"] == 12.5
    assert "cada ~8 días" in rec[0]["action"]


def test_no_pattern_irregular_insufficient_or_not_due(conn):
    # irregular: intervalos 2 y 20 → desviación 81.8 % (>=50 %) → nada
    for day in ("2026-11-01", "2026-11-03", "2026-11-23"):
        _buy(conn, day, "arroz", 2.0)
    # solo 2 compras → nada
    _buy(conn, "2026-11-20", "pan", 1.0)
    _buy(conn, "2026-11-27", "pan", 1.0)
    # regular pero no toca (última hace 2 días de 7) → nada
    for day in ("2026-12-01", "2026-12-08", "2026-12-15"):
        _buy(conn, day, "yogur", 1.0)
    res = svc.insights(conn, on="2026-12-17")
    rec = [i for i in res["insights"] if i["kind"] == "recurring_due"]
    assert rec == []
    assert res["insights"] == [] or all(
        i["kind"] != "recurring_due" for i in res["insights"])


# --- threshold_suggest -----------------------------------------------------

def test_threshold_suggest_frequent_without_low_stock(conn):
    for day in ("2026-12-01", "2026-12-05", "2026-12-10"):
        _buy(conn, day, "yogur", 1.5)
    inv_svc.set_quantity(conn, "yogur", 5, unit="ud")  # stock 5 > umbral global 1
    res = svc.insights(conn, on="2026-12-17")
    th = [i for i in res["insights"] if i["kind"] == "threshold_suggest"]
    assert len(th) == 1
    it = th[0]
    assert it["product"] == "yogur" and it["id"] == "threshold_suggest:yogur"
    assert it["severity"] == "info" and it["reversible"] is True
    ev = it["evidence"]
    assert ev["window_days"] == 14 and ev["purchase_count"] == 3
    assert ev["dates"] == ["2026-12-01", "2026-12-05", "2026-12-10"]
    assert ev["current_threshold"] == 1.0 and ev["proposed_threshold"] == 2
    assert ev["inventory_qty"] == 5.0 and ev["unit"] == "ud"
    assert len(ev["purchases"]) == 3 and all(p["amount"] == 1.5 for p in ev["purchases"])
    assert "Quizá el umbral de yogur debería ser 2 ud" in it["action"]
    assert "no baja del umbral actual" in it["action"]


def test_threshold_suggest_requires_stock_above_threshold(conn):
    for day in ("2026-12-01", "2026-12-05", "2026-12-10"):
        _buy(conn, day, "yogur", 1.5)
    # stock por debajo del umbral → no sugiere subir umbral
    inv_svc.set_quantity(conn, "yogur", 1, unit="ud")
    res = svc.insights(conn, on="2026-12-17")
    assert [i for i in res["insights"] if i["kind"] == "threshold_suggest"] == []
    # stock suficiente pero umbral ya >= propuesto → no sugiere
    inv_svc.set_quantity(conn, "yogur", 5, unit="ud")
    inv_svc.set_threshold(conn, "yogur", 2)
    res2 = svc.insights(conn, on="2026-12-17")
    assert [i for i in res2["insights"] if i["kind"] == "threshold_suggest"] == []


def test_threshold_suggest_sliding_14_day_window(conn):
    # 3 compras dentro de 14 días (11-29..12-13), aunque la última sea antigua
    _buy(conn, "2026-11-29", "coca-cola", 1.8)
    _buy(conn, "2026-12-13", "coca-cola", 1.8)
    _buy(conn, "2026-12-13", "coca-cola", 3.6)
    inv_svc.set_quantity(conn, "coca-cola", 4, unit="ud")
    th = [i for i in svc.insights(conn, on="2026-12-19")["insights"]
          if i["kind"] == "threshold_suggest"]
    assert len(th) == 1
    assert th[0]["evidence"]["dates"] == ["2026-11-29", "2026-12-13", "2026-12-13"]
    assert th[0]["evidence"]["purchase_count"] == 3
    assert th[0]["evidence"]["proposed_threshold"] == 2
    # si las 3 compras están separadas >14 días, no hay ventana válida
    _buy(conn, "2026-11-25", "snacks", 1.0)
    _buy(conn, "2026-12-15", "snacks", 1.0)
    _buy(conn, "2026-12-16", "snacks", 1.0)
    inv_svc.set_quantity(conn, "snacks", 4, unit="ud")
    th3 = [i for i in svc.insights(conn, on="2026-12-20")["insights"]
           if i["kind"] == "threshold_suggest" and i["product"] == "snacks"]
    assert th3 == []


# --- price_watch_suggest ---------------------------------------------------

def test_price_watch_suggest_without_active_watch(conn):
    stores_svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    stores_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    res = svc.insights(conn, on="2026-12-19")
    pw = [i for i in res["insights"] if i["kind"] == "price_watch_suggest"]
    assert len(pw) == 1
    it = pw[0]
    assert it["product"] == "tomate" and it["id"] == "price_watch_suggest:tomate"
    assert it["severity"] == "info" and it["reversible"] is True
    ev = it["evidence"]
    assert ev["spread_pct"] == 26.67
    assert ev["best"]["store"] == "Alcampo"
    assert ev["best"]["price_per_unit"] == 1.5
    assert len(ev["prices"]) == 2
    assert all(p["store"] and p["unit_price"] for p in ev["prices"])
    assert "Crea un price watch para tomate" in it["action"]
    assert "mejor valor actual: Alcampo" in it["action"]
    assert "1,50 €/kg" in it["action"]
    # con watch activo para el producto → ya no sugiere
    stores_svc.watch_add(conn, "tomate", "lt", 1.60)
    res2 = svc.insights(conn, on="2026-12-19")
    assert [i for i in res2["insights"] if i["kind"] == "price_watch_suggest"] == []
    # sin watch pero varianza <=15 % → no sugiere
    stores_svc.set_price(conn, "Mercadona", "pan", 1.00)
    stores_svc.set_price(conn, "Alcampo", "pan", 1.10)
    res3 = svc.insights(conn, on="2026-12-19")
    assert [i for i in res3["insights"] if i["kind"] == "price_watch_suggest"
            and i["product"] == "pan"] == []


def test_price_watch_suggest_normalizes_name_and_canonical_unit(conn):
    stores_svc.set_price(conn, "Mercadona", "Aceite 500 ml", 2.00, unit="ml", size=500)
    stores_svc.set_price(conn, "Alcampo", "aceite", 5.60, unit="l")
    pws = [i for i in svc.insights(conn, on="2026-12-19")["insights"]
           if i["kind"] == "price_watch_suggest"]
    assert len(pws) == 1
    assert pws[0]["product"] == "aceite"
    assert pws[0]["evidence"]["spread_pct"] == 40.0
    assert pws[0]["evidence"]["best"]["store"] == "Mercadona"
    assert pws[0]["evidence"]["best"]["price_per_unit"] == 4.0


# --- goal_drift ------------------------------------------------------------

def test_goal_drift_monthly_over_projection(conn):
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    exp_svc.add_expense(conn, 80.0, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    res = svc.insights(conn, on="2026-12-17")
    gd = [i for i in res["insights"] if i["kind"] == "goal_drift"]
    assert len(gd) == 1
    it = gd[0]
    assert it["product"] == "Alimentación"
    assert it["id"] == "goal_drift:alimentacion"
    assert it["severity"] == "warn" and it["reversible"] is True
    ev = it["evidence"]
    assert ev["target_amount"] == 100.0 and ev["spent"] == 80.0
    assert ev["projected_month_total"] > 100.0
    assert ev["forecast_status"] == "over"
    assert ev["period_start"] and ev["period_end"] and ev["dates"]
    assert "goal projection" in it["action"]
    assert "Alimentación" in it["action"]


def test_goal_drift_ignores_weekly_and_insufficient(conn):
    goals_svc.set_goal(conn, "Semana", 20, "week")
    goals_svc.set_goal(conn, "Hogar", 300, "month")
    res = svc.insights(conn, on="2026-12-17")
    assert [i for i in res["insights"] if i["kind"] == "goal_drift"] == []
    # gasto mensual reciente que NO supera el objetivo → sin drift
    exp_svc.add_expense(conn, 10.0, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    res2 = svc.insights(conn, on="2026-12-17")
    assert [i for i in res2["insights"] if i["kind"] == "goal_drift"] == []


# --- global: shape, orden, solo lectura, alerts/digest ---------------------

def test_insights_shape_determinism_and_read_only(conn):
    for day in ("2026-11-20", "2026-11-27", "2026-12-04"):
        _buy(conn, day, "Tomate 1 kg", 3.0)
    inv_svc.set_quantity(conn, "tomate", 6, unit="kg")
    for day in ("2026-12-14", "2026-12-15", "2026-12-16"):
        _buy(conn, day, "coca-cola", 1.8)
    inv_svc.set_quantity(conn, "coca-cola", 4, unit="ud")
    stores_svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    stores_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    exp_svc.add_expense(conn, 80.0, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    before = _snapshot(conn)
    res = svc.insights(conn, on="2026-12-17")
    after = _snapshot(conn)
    assert before == after, "suggest insights debe ser solo lectura"
    assert res["read_only"] is True and res["applied"] is False
    assert res["proposals_only"] is True
    assert res["date"] == "2026-12-17" and res["window_days"] == 90
    assert res["count"] == len(res["insights"]) == sum(res["by_kind"].values())
    assert res["count"] >= 4
    kinds = {i["kind"] for i in res["insights"]}
    assert {"recurring_due", "threshold_suggest", "price_watch_suggest",
            "goal_drift"} <= kinds
    allowed = {"info", "warn"}
    for it in res["insights"]:
        assert set(it) == {"id", "kind", "product", "evidence", "action",
                           "severity", "reversible"}
        assert it["severity"] in allowed and isinstance(it["reversible"], bool)
        assert it["evidence"] and isinstance(it["evidence"], dict)
        assert it["action"] and "\n" not in it["action"]
    assert len({i["id"] for i in res["insights"]}) == res["count"]
    # orden: warn antes que info; determinista
    ranks = [0 if i["severity"] == "warn" else 1 for i in res["insights"]]
    assert ranks == sorted(ranks)
    assert svc.insights(conn, on="2026-12-17") == res
    # el watch / insights no se han aplicado
    assert stores_svc.watch_list(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0] == 0


def test_digest_includes_top3_insights_and_alerts_kind_insight(conn):
    # 2 warn (goal_drift) + 3 info
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    goals_svc.set_goal(conn, "Hogar", 200, "month")
    for day in ("2026-11-20", "2026-11-27", "2026-12-04"):
        _buy(conn, day, "Tomate 1 kg", 3.0)
    inv_svc.set_quantity(conn, "tomate", 6, unit="kg")
    _buy(conn, "2026-12-15", "coca-cola", 1.8)
    _buy(conn, "2026-12-16", "coca-cola", 1.8)
    inv_svc.set_quantity(conn, "coca-cola", 4, unit="ud")
    stores_svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    stores_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    exp_svc.add_expense(conn, 80.0, category="alimentacion",
                        created_at="2026-12-16 10:00:00")
    all_ins = svc.insights(conn, on="2026-12-17")
    assert all_ins["count"] >= 4
    dg = digest_svc.morning(conn, on="2026-12-17")
    assert "insights" in dg["sections"]
    ins = dg["insights"]
    assert ins["count"] == 3 and ins["total_count"] == all_ins["count"]
    assert len(ins["items"]) == 3
    assert [i["severity"] for i in ins["items"]] == sorted(
        [i["severity"] for i in ins["items"]],
        key=lambda s: 0 if s == "warn" else 1)
    assert ins["items"][0]["kind"] == "goal_drift"
    lines = [l for l in dg["text"].splitlines() if l.startswith("💡")]
    assert len(lines) == 3 and all(len(l) < 300 for l in lines)
    assert any("goal projection" in l for l in lines)
    al = alerts_svc.alerts(conn, on="2026-12-17")
    assert al["counts"]["insight"] == all_ins["count"]
    ali = [a for a in al["alerts"] if a.get("kind") == "insight"]
    assert len(ali) == all_ins["count"]
    assert all(a["type"] == "insight" and a["insight_kind"] for a in ali)
    assert all(a["reversible"] is True for a in ali)


def test_digest_without_insights_has_no_section(conn):
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-19")
    dg = digest_svc.morning(conn, on="2026-12-17")
    assert "insights" not in dg["sections"] and "insights" not in dg
    al = alerts_svc.alerts(conn, on="2026-12-17")
    assert al["counts"]["insight"] == 0
    assert all(a.get("type") != "insight" for a in al["alerts"])


def test_suggest_plan_unchanged_and_no_side_effects(conn):
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-19")
    before_plan = svc.smart_plan(conn, on="2026-12-17")
    before = _snapshot(conn)
    svc.insights(conn, on="2026-12-17")
    after = _snapshot(conn)
    assert before == after
    assert svc.smart_plan(conn, on="2026-12-17") == before_plan
    assert "insights" not in before_plan


# --- CLI -------------------------------------------------------------------

def test_cli_suggest_insights_json_and_table(cli, conn):
    stores_svc.set_price(conn, "Mercadona", "tomate", 1.90, unit="kg")
    stores_svc.set_price(conn, "Alcampo", "tomate", 1.50, unit="kg")
    code, out = cli("suggest", "insights", "--on", "2026-12-19", "--json")
    assert code == 0 and out["read_only"] is True
    assert out["count"] == 1
    it = out["insights"][0]
    assert it["kind"] == "price_watch_suggest" and it["product"] == "tomate"
    assert it["action"].startswith("Crea un price watch")
    # tabla legible por subproceso (RawOutput no es JSON)
    p = subprocess.run(
        [sys.executable, "-m", "grocerclaw.cli", "--db", str(cli.db_path),
         "suggest", "insights", "--on", "2026-12-19", "--table"],
        capture_output=True, text=True, cwd=str(ROOT))
    assert p.returncode == 0, p.stderr
    assert "Insights" in p.stdout and "price_watch_suggest" in p.stdout
    assert "NO se aplica ningún cambio sin confirmación" in p.stdout
    # no aplica nada: sin watch y sin action_log
    assert stores_svc.watch_list(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM action_log").fetchone()[0] == 0
