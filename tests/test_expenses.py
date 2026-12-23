"""Gastos: registro y resumen por periodo/categoría."""
from __future__ import annotations

import pytest

from grocerclaw.services import expenses as svc


def test_add_expense(conn):
    e = svc.add_expense(conn, 12.5, store="Mercadona", category="alimentacion")
    assert e["amount"] == 12.5
    assert e["store"] == "Mercadona"
    assert e["source"] == "manual"
    assert e["category"] == "alimentacion"
    with pytest.raises(ValueError):
        svc.add_expense(conn, 0)
    with pytest.raises(ValueError):
        svc.add_expense(conn, -3)


def test_summary_week_with_fixed_dates(conn):
    # Semana del lunes 2026-12-14 al domingo 2026-12-20
    svc.add_expense(conn, 10.0, store="Mercadona", category="alimentacion",
                    created_at="2026-12-15 10:00:00")
    svc.add_expense(conn, 5.5, store="Lidl", category="alimentacion",
                    created_at="2026-12-16 10:00:00")
    svc.add_expense(conn, 20.0, store="Farmacia", category="salud",
                    created_at="2026-12-17 10:00:00")
    svc.add_expense(conn, 99.0, store="Mercadona", category="alimentacion",
                    created_at="2026-12-10 10:00:00")  # semana anterior
    res = svc.summary(conn, period="week", on="2026-12-17")
    assert res["since"] == "2026-12-14" and res["until"] == "2026-12-20"
    assert res["total"] == 35.5
    assert res["count"] == 3
    assert res["by_category"][0]["category"] == "salud"
    assert res["by_category"][0]["total"] == 20.0
    stores = {s["store"]: s["total"] for s in res["by_store"]}
    assert stores == {"Farmacia": 20.0, "Mercadona": 10.0, "Lidl": 5.5}


def test_summary_month_and_category_filter(conn):
    svc.add_expense(conn, 30.0, store="Mercadona", category="alimentacion",
                    created_at="2026-12-01 09:00:00")
    svc.add_expense(conn, 70.0, store="Mercadona", category="alimentacion",
                    created_at="2026-12-31 20:00:00")
    svc.add_expense(conn, 15.0, store="Farmacia", category="salud",
                    created_at="2026-12-15 12:00:00")
    svc.add_expense(conn, 5.0, store="Mercadona", category="alimentacion",
                    created_at="2026-11-30 12:00:00")
    month = svc.summary(conn, period="month", on="2026-12-17")
    assert month["since"] == "2026-12-01" and month["until"] == "2026-12-31"
    assert month["total"] == 115.0
    food = svc.summary(conn, period="month", category="alimentacion", on="2026-12-17")
    assert food["total"] == 100.0
    assert food["count"] == 2
    assert food["category"] == "alimentacion"


def test_spent_between_and_validation(conn):
    svc.add_expense(conn, 7.25, created_at="2026-12-17 08:00:00")
    assert svc.spent_between(conn, "2026-12-14", "2026-12-20") == 7.25
    assert svc.spent_between(conn, "2026-12-01", "2026-12-10") == 0.0
    with pytest.raises(ValueError):
        svc.summary(conn, period="year")


# --- F1: leftover + ritmo diario en summary --------------------------------

def test_summary_month_with_global_monthly_budget(conn):
    from grocerclaw.services import goals as goals_svc
    goals_svc.set_goal(conn, "Hogar", 300, "month")
    svc.add_expense(conn, 181.64, store="Mercadona", category="alimentacion",
                    created_at="2026-12-15 10:00:00")
    res = svc.summary(conn, period="month", on="2026-12-17")
    assert res["total"] == 181.64
    assert res["left_to_spend"] == 118.36
    assert res["days_left"] == 15
    assert res["daily_pace"] == 7.89
    assert res["budget_goal"] == "Hogar" and res["budget_target"] == 300.0


def test_summary_month_without_global_budget_returns_nulls(conn):
    from grocerclaw.services import goals as goals_svc
    svc.add_expense(conn, 20.0, created_at="2026-12-10 10:00:00")
    res = svc.summary(conn, period="month", on="2026-12-17")
    assert res["left_to_spend"] is None and res["daily_pace"] is None
    assert res["days_left"] is None and res["budget_goal"] is None
    # Un objetivo por categoría NO es presupuesto global
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    res = svc.summary(conn, period="month", on="2026-12-17")
    assert res["left_to_spend"] is None and res["daily_pace"] is None


def test_summary_week_or_filtered_category_has_no_leftover(conn):
    from grocerclaw.services import goals as goals_svc
    goals_svc.set_goal(conn, "Hogar", 300, "month")
    svc.add_expense(conn, 50.0, category="alimentacion", created_at="2026-12-16 10:00:00")
    week = svc.summary(conn, period="week", on="2026-12-17")
    assert week["left_to_spend"] is None and week["daily_pace"] is None
    cat = svc.summary(conn, period="month", category="alimentacion", on="2026-12-17")
    assert cat["left_to_spend"] is None and cat["daily_pace"] is None
