"""Alertas proactivas: stock bajo, caducidad próxima y presupuesto."""
from __future__ import annotations

from grocerclaw.services import alerts as svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import settings as settings_svc
from grocerclaw.services import stores as store_svc


def test_low_stock_threshold_default_and_override(conn):
    inv_svc.set_quantity(conn, "arroz", 0.5, unit="kg")
    inv_svc.set_quantity(conn, "aceite", 2.0, unit="l")
    inv_svc.set_quantity(conn, "sal", 0.0, unit="ud")
    alerts = svc.low_stock(conn)
    names = [a["product"] for a in alerts]
    assert "arroz" in names and "sal" in names and "aceite" not in names
    sal = next(a for a in alerts if a["product"] == "sal")
    assert sal["severity"] == "critical"
    arroz = next(a for a in alerts if a["product"] == "arroz")
    assert arroz["severity"] == "warning"
    # override explícito
    assert [a["product"] for a in svc.low_stock(conn, threshold=3)] == [
        "sal", "arroz", "aceite"]
    # umbral configurado en settings
    settings_svc.set_setting(conn, "low_stock_threshold", "1.5")
    assert [a["product"] for a in svc.low_stock(conn)] == ["sal", "arroz"]


def test_low_stock_suggests_best_price(conn):
    inv_svc.set_quantity(conn, "arroz", 0.2, unit="kg")
    store_svc.set_price(conn, "Mercadona", "arroz", 1.25)
    store_svc.set_price(conn, "Carrefour", "arroz", 1.10)
    alert = svc.low_stock(conn)[0]
    assert alert["best_price"] == {"store": "Carrefour", "price": 1.10}
    assert "Carrefour" in alert["message"]
    assert "1.10" in alert["message"]


def test_expiring_dates(conn):
    inv_svc.set_quantity(conn, "yogur", 4, expires_on="2026-12-16")  # caducado
    inv_svc.set_quantity(conn, "leche", 1, expires_on="2026-12-17")  # hoy
    inv_svc.set_quantity(conn, "jamon", 1, expires_on="2026-12-20")  # en 3 días
    inv_svc.set_quantity(conn, "pasta", 1, expires_on="2027-01-30")  # lejos
    inv_svc.set_quantity(conn, "sal", 1)  # sin fecha
    alerts = svc.expiring(conn, on="2026-12-17")
    days = {a["product"]: a["days_left"] for a in alerts}
    assert days == {"yogur": -1, "leche": 0, "jamon": 3}
    sev = {a["product"]: a["severity"] for a in alerts}
    assert sev["yogur"] == "critical" and sev["leche"] == "warning"
    assert "caducó hace 1 días" in next(a["message"] for a in alerts if a["product"] == "yogur")
    # ventana configurable
    assert len(svc.expiring(conn, on="2026-12-17", expiry_days=2)) == 2
    settings_svc.set_setting(conn, "expiry_days", "1")
    assert len(svc.expiring(conn, on="2026-12-17")) == 2


def test_budget_alerts_warning_and_exceeded(conn):
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    exp_svc.add_expense(conn, 85.0, category="alimentacion", created_at="2026-12-10 10:00:00")
    bud = svc.budget(conn, on="2026-12-17")
    assert len(bud) == 1 and bud[0]["severity"] == "warning"
    assert bud[0]["pct"] == 85.0
    exp_svc.add_expense(conn, 30.0, category="alimentacion", created_at="2026-12-11 10:00:00")
    bud = svc.budget(conn, on="2026-12-17")
    assert bud[0]["severity"] == "critical" and bud[0]["status"] == "exceeded"
    assert "+15.00" in bud[0]["message"]


def test_budget_no_alert_when_ok(conn):
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    exp_svc.add_expense(conn, 20.0, category="alimentacion", created_at="2026-12-10 10:00:00")
    assert svc.budget(conn, on="2026-12-17") == []


def test_aggregate_alerts(conn):
    inv_svc.set_quantity(conn, "arroz", 0.2, unit="kg")
    inv_svc.set_quantity(conn, "leche", 2, expires_on="2026-12-18")
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    exp_svc.add_expense(conn, 120.0, category="alimentacion", created_at="2026-12-10 10:00:00")
    res = svc.alerts(conn, on="2026-12-17")
    assert res["date"] == "2026-12-17"
    assert res["counts"] == {"low_stock": 1, "expiring": 1, "budget": 1,
                             "price_change": 0, "price_alert": 0,
                             "goal_drift": 1, "insight": 0}
    assert res["count"] == 4
    types = [a["type"] for a in res["alerts"]]
    assert types.count("low_stock") == 1 and types.count("expiring") == 1
    assert types.count("budget") == 1 and types.count("goal_drift") == 1
    gd = next(a for a in res["alerts"] if a["type"] == "goal_drift")
    assert gd["kind"] == "goal_drift" and gd["severity"] == "warn"
    assert gd["projected"] > gd["target_amount"] and gd["variance_pct"] > 0


def test_alerts_empty_db(conn):
    res = svc.alerts(conn)
    assert res["count"] == 0 and res["alerts"] == []


# --- F1: umbrales 75/90/100 % configurables -------------------------------

def test_budget_thresholds_default_75_90(conn):
    defaults = {s["key"]: s["value"] for s in settings_svc.list_settings(conn)}
    assert defaults["budget_warn_pct"] == "75"
    assert defaults["budget_crit_pct"] == "90"


def test_budget_threshold_75_warning_90_critical(conn):
    goals_svc.set_goal(conn, "Hogar", 100, "month")
    # 74 € → sin alerta
    exp_svc.add_expense(conn, 74.0, created_at="2026-12-10 10:00:00")
    assert svc.budget(conn, on="2026-12-17") == []
    # 1 € más → 75 % → warning
    exp_svc.add_expense(conn, 1.0, created_at="2026-12-11 10:00:00")
    bud = svc.budget(conn, on="2026-12-17")
    assert len(bud) == 1 and bud[0]["severity"] == "warning"
    assert bud[0]["pct"] == 75.0 and "umbral aviso 75%" in bud[0]["message"]
    # 89 € → 89 % → sigue warning
    exp_svc.add_expense(conn, 14.0, created_at="2026-12-12 10:00:00")
    bud = svc.budget(conn, on="2026-12-17")
    assert bud[0]["severity"] == "warning" and bud[0]["pct"] == 89.0
    # 90 € → 90 % → critical (aún no superado)
    exp_svc.add_expense(conn, 1.0, created_at="2026-12-13 10:00:00")
    bud = svc.budget(conn, on="2026-12-17")
    assert bud[0]["severity"] == "critical" and bud[0]["status"] != "exceeded"
    assert "umbral crítico 90%" in bud[0]["message"]
    assert bud[0]["left_to_spend"] == 10.0 and bud[0]["days_left"] == 15
    # 101 € → superado → critical con mensaje de exceso
    exp_svc.add_expense(conn, 11.0, created_at="2026-12-14 10:00:00")
    bud = svc.budget(conn, on="2026-12-17")
    assert bud[0]["severity"] == "critical" and bud[0]["status"] == "exceeded"
    assert "superado" in bud[0]["message"]


def test_budget_thresholds_configurable(conn):
    goals_svc.set_goal(conn, "Hogar", 100, "month")
    exp_svc.add_expense(conn, 60.0, created_at="2026-12-10 10:00:00")
    assert svc.budget(conn, on="2026-12-17") == []      # 60 % < 75 %
    settings_svc.set_setting(conn, "budget_warn_pct", "50")
    settings_svc.set_setting(conn, "budget_crit_pct", "60")
    bud = svc.budget(conn, on="2026-12-17")
    assert len(bud) == 1 and bud[0]["severity"] == "critical"
    assert bud[0]["warn_pct"] == 50.0 and bud[0]["crit_pct"] == 60.0
