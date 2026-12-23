"""Objetivos de gasto (goals)."""
from __future__ import annotations

import pytest

from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as svc


def test_set_goal_and_upsert(conn):
    g = svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    assert g["name"] == "Alimentación" and g["period"] == "month"
    assert g["target_amount"] == 300.0
    g2 = svc.set_goal(conn, "alimentacion", 280, "week")
    assert g2["id"] == g["id"]
    assert g2["target_amount"] == 280.0
    assert g2["period"] == "week"
    assert g2["category"] is None
    assert len(svc.list_goals(conn)) == 1


def test_set_goal_validation(conn):
    with pytest.raises(ValueError):
        svc.set_goal(conn, "", 100, "month")
    with pytest.raises(ValueError):
        svc.set_goal(conn, "x", 0, "month")
    with pytest.raises(ValueError):
        svc.set_goal(conn, "x", 100, "year")


def test_goal_status_ok_warning_exceeded(conn):
    svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    # 150 € → ok (50%)
    exp_svc.add_expense(conn, 150.0, category="alimentacion", created_at="2026-12-10 10:00:00")
    st = svc.status(conn, on="2026-12-17")[0]
    assert st["spent"] == 150.0 and st["remaining"] == 150.0
    assert st["pct"] == 50.0 and st["status"] == "ok"
    assert st["period_start"] == "2026-12-01" and st["period_end"] == "2026-12-31"
    # 240/300 = 80% → warning
    exp_svc.add_expense(conn, 90.0, category="alimentacion", created_at="2026-12-12 10:00:00")
    st = svc.status(conn, on="2026-12-17")[0]
    assert st["spent"] == 240.0 and st["pct"] == 80.0 and st["status"] == "warning"
    # 310/300 → exceeded
    exp_svc.add_expense(conn, 70.0, category="alimentacion", created_at="2026-12-13 10:00:00")
    st = svc.status(conn, on="2026-12-17")[0]
    assert st["spent"] == 310.0 and st["status"] == "exceeded"
    assert st["remaining"] == -10.0


def test_goal_status_ignores_other_categories_and_other_months(conn):
    svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    exp_svc.add_expense(conn, 40.0, category="salud", created_at="2026-12-10 10:00:00")
    exp_svc.add_expense(conn, 60.0, category="alimentacion", created_at="2026-11-10 10:00:00")
    st = svc.status(conn, on="2026-12-17")[0]
    assert st["spent"] == 0.0 and st["status"] == "ok"


def test_week_goal_and_remove(conn):
    svc.set_goal(conn, "Semana", 50, "week")
    exp_svc.add_expense(conn, 45.0, created_at="2026-12-16 10:00:00")  # miércoles, semana 14-20
    exp_svc.add_expense(conn, 30.0, created_at="2026-12-21 10:00:00")  # lunes siguiente
    st = svc.status(conn, on="2026-12-17")[0]
    assert st["period_start"] == "2026-12-14" and st["period_end"] == "2026-12-20"
    assert st["spent"] == 45.0 and st["status"] == "warning"
    assert svc.remove_goal(conn, "semana") is True
    assert svc.remove_goal(conn, "semana") is False


# --- F1: seguro para gastar (leftover) y ritmo diario ----------------------

def test_monthly_global_goal_leftover_and_pace(conn):
    svc.set_goal(conn, "Hogar", 100, "month")  # global: category NULL
    exp_svc.add_expense(conn, 40.0, created_at="2026-12-10 10:00:00")
    st = svc.status(conn, on="2026-12-17")[0]
    assert st["category"] is None
    assert st["spent"] == 40.0
    assert st["left_to_spend"] == 60.0      # 100 - 40
    assert st["days_left"] == 15           # 17..31 dic, incluyendo hoy
    assert st["pace_daily"] == 4.0         # 60 / 15


def test_monthly_category_goal_gets_leftover_and_pace(conn):
    # Caso real de la DB remota: Alimentación 300 €/mes con 181,64 € gastados
    svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    exp_svc.add_expense(conn, 181.64, category="alimentacion", created_at="2026-12-15 10:00:00")
    st = svc.status(conn, on="2026-12-17")[0]
    assert st["spent"] == 181.64 and st["pct"] == 60.5 and st["status"] == "ok"
    assert st["left_to_spend"] == 118.36   # 300 - 181.64
    assert st["days_left"] == 15
    assert st["pace_daily"] == 7.89        # 118.36 / 15 = 7.8906…


def test_leftover_last_day_of_month_and_exceeded(conn):
    svc.set_goal(conn, "Hogar", 100, "month")
    exp_svc.add_expense(conn, 150.0, created_at="2026-12-20 10:00:00")
    st = svc.status(conn, on="2026-12-31")[0]
    assert st["days_left"] == 1
    assert st["left_to_spend"] == -50.0
    assert st["pace_daily"] == -50.0
    assert st["status"] == "exceeded"


def test_weekly_goal_has_no_leftover_fields(conn):
    svc.set_goal(conn, "Semana", 25, "week")
    exp_svc.add_expense(conn, 10.0, created_at="2026-12-16 10:00:00")
    st = svc.status(conn, on="2026-12-17")[0]
    assert st["left_to_spend"] is None
    assert st["pace_daily"] is None
    assert st["days_left"] is None


def test_global_monthly_goal_helper_first_by_id(conn):
    svc.set_goal(conn, "Hogar", 300, "month")
    svc.set_goal(conn, "Ocio", 120, "month")
    svc.set_goal(conn, "Alimentación", 200, "month", category="alimentacion")
    g = svc.global_monthly_goal(conn)
    assert g["name"] == "Hogar" and g["category"] is None
    assert svc.global_monthly_goal(conn)["target_amount"] == 300.0
