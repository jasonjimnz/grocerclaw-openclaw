"""T31: jerarquía de categorías madre→subcategoría en objetivos, informes, alertas."""
from __future__ import annotations

import json

import pytest

from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import categorize as cat_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import goals as goals_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import reports as reports_svc
from grocerclaw.services import settings as settings_svc


def _seed_hierarchy(conn):
    """Gastos de diciembre 2026 repartidos en categorías madre y subcategorías."""
    rows = [
        ("alimentacion", 50.0, "compra base"),
        ("lacteos", 20.0, "leche"),
        ("bebida", 10.0, "agua"),
        ("carnicos", 15.0, "pollo"),
        ("huerto", 5.0, "tomate"),
        ("horneados", 8.0, "pan"),
        ("higiene", 100.0, "gel"),
        ("hogar", 7.0, "bombilla"),
        ("otro", 3.0, "varios"),
    ]
    for cat, amount, desc in rows:
        exp_svc.add_expense(conn, amount, category=cat, description=desc,
                            created_at="2026-12-10 10:00:00")


# --- árbol / parent_of -----------------------------------------------------

def test_category_tree_and_parent_of():
    assert cat_svc.parent_of("alimentacion") == "alimentacion"
    for sub in ("lacteos", "bebida", "bebidas", "carnicos", "huerto", "horneados",
                "fruta", "despensa"):
        assert cat_svc.parent_of(sub) == "alimentacion", sub
    assert cat_svc.parent_of("Lácteos") == "alimentacion"
    assert cat_svc.parent_of("higiene") == "higiene"
    assert cat_svc.parent_of("hogar") == "hogar"
    assert cat_svc.parent_of("otro") == "otro"
    assert cat_svc.parent_of("transporte") == "transporte"  # desconocida → ella misma
    assert cat_svc.parent_of(None) is None
    tree = cat_svc.category_tree()
    assert set(tree) >= {"alimentacion", "higiene", "hogar", "otro"}
    assert "lacteos" in tree["alimentacion"] and "alimentacion" in tree["alimentacion"]
    scoped = cat_svc.children_of("alimentacion")
    assert {"alimentacion", "lacteos", "bebida", "carnicos", "huerto", "horneados"} <= scoped
    # una subcategoría consulta el árbol de su madre
    assert cat_svc.children_of("lacteos") == scoped


def test_category_tree_override_settings(conn):
    settings_svc.set_setting(conn, "category_tree", json.dumps({
        "alimentacion": ["lacteos", "huerto"],
        "higiene": ["higiene", "hogar"],
    }))
    assert cat_svc.parent_of("lacteos", conn) == "alimentacion"
    assert cat_svc.parent_of("hogar", conn) == "higiene"
    assert cat_svc.parent_of("bebida", conn) == "bebida"  # ya no está en el árbol
    tree = cat_svc.category_tree(conn)
    assert tree["higiene"] == ["higiene", "hogar"]
    info = cat_svc.list_categories(conn)
    assert info["category_tree"]["alimentacion"] == ["alimentacion", "lacteos", "huerto"]


# --- goals ---------------------------------------------------------------

def test_goal_sums_mother_and_subcategories_with_breakdown(conn):
    _seed_hierarchy(conn)
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    st = goals_svc.status(conn, on="2026-12-17")[0]
    assert st["category"] == "alimentacion" and st["parent"] == "alimentacion"
    # 50 + 20 + 10 + 15 + 5 + 8 = 108 (sin higiene/hogar/otro)
    assert st["spent"] == 108.0
    assert st["left_to_spend"] == 192.0
    assert st["pct"] == 36.0 and st["status"] == "ok"
    bd = {b["category"]: b for b in st["breakdown"]}
    assert set(bd) == {"alimentacion", "lacteos", "bebida", "carnicos", "huerto", "horneados"}
    assert bd["lacteos"]["amount"] == 20.0 and bd["lacteos"]["parent"] == "alimentacion"
    assert bd["horneados"]["amount"] == 8.0 and bd["horneados"]["count"] == 1
    assert round(sum(b["amount"] for b in st["breakdown"]), 2) == st["spent"]
    # los gastos reales NO se re-etiquetan
    cats = {r["category"] for r in exp_svc.list_expenses(conn, limit=100)}
    assert {"lacteos", "huerto", "horneados", "higiene", "hogar", "otro"} <= cats


def test_goal_mother_level_for_subcategory_goal_and_unknown_goal(conn):
    _seed_hierarchy(conn)
    exp_svc.add_expense(conn, 4.0, category="transporte", description="bus",
                        created_at="2026-12-10 10:00:00")
    goals_svc.set_goal(conn, "Lácteos", 100, "month", category="lacteos")
    goals_svc.set_goal(conn, "Higiene", 200, "month", category="higiene")
    goals_svc.set_goal(conn, "Hogar", 50, "month", category="hogar")
    goals_svc.set_goal(conn, "Transporte", 50, "month", category="transporte")
    goals_svc.set_goal(conn, "Global", 500, "month")  # category NULL → todo
    st = {g["name"]: g for g in goals_svc.status(conn, on="2026-12-17")}
    # un objetivo por subcategoría opera a nivel madre (lacteos → alimentacion)
    assert st["Lácteos"]["parent"] == "alimentacion" and st["Lácteos"]["spent"] == 108.0
    assert st["Higiene"]["parent"] == "higiene" and st["Higiene"]["spent"] == 100.0
    assert st["Hogar"]["parent"] == "hogar" and st["Hogar"]["spent"] == 7.0
    assert st["Transporte"]["parent"] == "transporte" and st["Transporte"]["spent"] == 4.0
    # global (category null): suma todo, parent null, breakdown con todo
    total = 50 + 20 + 10 + 15 + 5 + 8 + 100 + 7 + 3 + 4
    assert st["Global"]["category"] is None and st["Global"]["parent"] is None
    assert st["Global"]["spent"] == float(total)
    cats = {b["category"] for b in st["Global"]["breakdown"]}
    assert cats == {"alimentacion", "lacteos", "bebida", "carnicos", "huerto",
                    "horneados", "higiene", "hogar", "otro", "transporte"}


def test_goal_uses_overridden_tree(conn):
    settings_svc.set_setting(conn, "category_tree", json.dumps({
        "alimentacion": ["lacteos", "huerto"],
        "higiene": ["higiene", "hogar"],
    }))
    exp_svc.add_expense(conn, 10, category="alimentacion", created_at="2026-12-10 10:00:00")
    exp_svc.add_expense(conn, 20, category="lacteos", created_at="2026-12-10 10:00:00")
    exp_svc.add_expense(conn, 5, category="bebida", created_at="2026-12-10 10:00:00")
    exp_svc.add_expense(conn, 30, category="hogar", created_at="2026-12-10 10:00:00")
    exp_svc.add_expense(conn, 7, category="higiene", created_at="2026-12-10 10:00:00")
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    goals_svc.set_goal(conn, "Higiene", 100, "month", category="higiene")
    st = {g["name"]: g for g in goals_svc.status(conn, on="2026-12-17")}
    # alimentacion: alimentacion 10 + lacteos 20 (bebida ya no cuelga) = 30
    assert st["Alimentación"]["spent"] == 30.0
    # higiene: higiene 7 + hogar 30 = 37
    assert st["Higiene"]["spent"] == 37.0


# --- alerts / budget -------------------------------------------------------

def test_budget_alert_uses_mother_sum_and_includes_parent_breakdown(conn):
    exp_svc.add_expense(conn, 60.0, category="lacteos", created_at="2026-12-10 10:00:00")
    exp_svc.add_expense(conn, 50.0, category="huerto", created_at="2026-12-11 10:00:00")
    goals_svc.set_goal(conn, "Alimentación", 100, "month", category="alimentacion")
    bud = alerts_svc.budget(conn, on="2026-12-17")
    assert len(bud) == 1
    b = bud[0]
    assert b["goal"] == "Alimentación" and b["spent"] == 110.0
    assert b["status"] == "exceeded" and b["severity"] == "critical"
    assert b["parent"] == "alimentacion"
    bd = {x["category"]: x["amount"] for x in b["breakdown"]}
    assert bd == {"lacteos": 60.0, "huerto": 50.0}
    assert "110.00 € de 100.00 €" in b["message"]
    # un objetivo por subcategoría también usa la madre
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    goals_svc.set_goal(conn, "Lácteos", 50, "month", category="lacteos")
    bud = alerts_svc.budget(conn, on="2026-12-17")
    lact = next(x for x in bud if x["goal"] == "Lácteos")
    assert lact["spent"] == 110.0 and lact["parent"] == "alimentacion"


# --- reports / summary -----------------------------------------------------

def test_report_by_category_parent_and_by_parent(conn):
    _seed_hierarchy(conn)
    exp_svc.add_expense(conn, 4.0, category="transporte", description="bus",
                        created_at="2026-12-10 10:00:00")
    goals_svc.set_goal(conn, "Alimentación", 300, "month", category="alimentacion")
    rep = reports_svc.report_month(conn, on="2026-12-17")
    total = 50 + 20 + 10 + 15 + 5 + 8 + 100 + 7 + 3 + 4
    assert rep["total"] == float(total)
    bc = {c["category"]: c for c in rep["by_category"]}
    assert bc["lacteos"]["parent"] == "alimentacion"
    assert bc["higiene"]["parent"] == "higiene"
    assert bc["hogar"]["parent"] == "hogar"
    assert bc["transporte"]["parent"] == "transporte"
    bp = {p["parent"]: p for p in rep["by_parent"]}
    assert bp["alimentacion"]["total"] == 108.0 and bp["alimentacion"]["count"] == 6
    assert bp["higiene"]["total"] == 100.0
    assert bp["hogar"]["total"] == 7.0 and bp["otro"]["total"] == 3.0
    assert bp["transporte"]["total"] == 4.0
    assert round(sum(p["total"] for p in rep["by_parent"]), 2) == rep["total"]
    assert round(sum(p["pct"] for p in rep["by_parent"]), 1) == 100.0
    g = rep["goals"][0]
    assert g["name"] == "Alimentación" and g["spent"] == 108.0
    assert g["parent"] == "alimentacion"


def test_expense_summary_by_parent_keeps_by_category(conn):
    _seed_hierarchy(conn)
    res = exp_svc.summary(conn, period="month", on="2026-12-17")
    # by_category mantiene su formato actual (sin parent)
    assert all("category" in c and "total" in c for c in res["by_category"])
    assert all("parent" not in c for c in res["by_category"])
    bp = {p["parent"]: p for p in res["by_parent"]}
    assert bp["alimentacion"]["total"] == 108.0 and bp["alimentacion"]["count"] == 6
    assert bp["higiene"]["total"] == 100.0
    assert round(sum(p["total"] for p in res["by_parent"]), 2) == res["total"]
    bd = {c["category"]: c["total"] for c in res["by_category"]}
    assert bd["lacteos"] == 20.0 and bd["horneados"] == 8.0


def test_digest_budget_coherent_with_mother_hierarchy(conn):
    _seed_hierarchy(conn)
    goals_svc.set_goal(conn, "Hogar", 500, "month")  # global (category NULL)
    res = digest_svc.morning(conn, on="2026-12-17")
    b = res["budget"]
    assert b["goal"] == "Hogar" and b["parent"] is None
    assert b["spent"] == float(50 + 20 + 10 + 15 + 5 + 8 + 100 + 7 + 3)
    cats = {x["category"] for x in b["breakdown"]}
    assert {"lacteos", "huerto", "bebida", "higiene"} <= cats
    assert "Presupuesto Hogar (diciembre)" in res["text"]
    assert all(0 < len(l) < 300 for l in res["text"].splitlines())
    # sin objetivo global, la sección budget se omite aunque haya gastos
    with conn:
        conn.execute("DELETE FROM goals WHERE category IS NULL")
    res2 = digest_svc.morning(conn, on="2026-12-17")
    assert "budget" not in res2


# --- category list / CLI ---------------------------------------------------

def test_category_list_includes_tree_and_parents(conn):
    exp_svc.add_expense(conn, 20.0, category="lacteos", description="leche",
                        created_at="2026-12-10 10:00:00")
    info = cat_svc.list_categories(conn)
    assert "category_tree" in info and "lacteos" in info["category_tree"]["alimentacion"]
    entry = next(x for x in info["learned"] if x["product"] == "leche")
    assert entry["category"] == "lacteos" and entry["parent"] == "alimentacion"


def test_cli_goal_report_summary_digest_category(cli):
    cli("expense", "add", "50", "--category", "alimentacion", "--description", "base",
        "--date", "2026-12-10")
    cli("expense", "add", "20", "--category", "lacteos", "--description", "leche",
        "--date", "2026-12-10")
    cli("expense", "add", "15", "--category", "huerto", "--description", "tomate",
        "--date", "2026-12-10")
    cli("expense", "add", "70", "--category", "higiene", "--description", "gel",
        "--date", "2026-12-10")
    cli("goal", "set", "Alimentación", "300", "month", "--category", "alimentacion")
    cli("goal", "set", "Hogar", "300", "month")

    code, gs = cli("goal", "status", "--on", "2026-12-17")
    assert code == 0
    g = next(x for x in gs["goals"] if x["name"] == "Alimentación")
    assert g["parent"] == "alimentacion" and g["spent"] == 85.0
    assert g["left_to_spend"] == 215.0 and g["pct"] == 28.3
    bd = {b["category"]: b["amount"] for b in g["breakdown"]}
    assert bd == {"alimentacion": 50.0, "lacteos": 20.0, "huerto": 15.0}
    hogar = next(x for x in gs["goals"] if x["name"] == "Hogar")
    assert hogar["spent"] == 155.0 and hogar["parent"] is None

    code, rep = cli("report", "month", "--on", "2026-12-17")
    assert code == 0 and "by_parent" in rep
    bp = {p["parent"]: p for p in rep["by_parent"]}
    assert bp["alimentacion"]["total"] == 85.0 and bp["higiene"]["total"] == 70.0
    assert rep["by_parent"][0]["parent"] == "alimentacion"

    code, sm = cli("expense", "summary", "--period", "month", "--on", "2026-12-17")
    assert code == 0 and "by_parent" in sm
    assert {p["parent"]: p["total"] for p in sm["by_parent"]} == {
        "alimentacion": 85.0, "higiene": 70.0}

    code, dg = cli("digest", "morning", "--on", "2026-12-17")
    assert code == 0 and dg["budget"]["spent"] == 155.0
    assert any(b["category"] == "lacteos" for b in dg["budget"]["breakdown"])

    code, cats = cli("category", "list")
    assert code == 0 and "category_tree" in cats
    assert "lacteos" in cats["category_tree"]["alimentacion"]
    l = next(x for x in cats["learned"] if x["product"] == "leche")
    assert l["parent"] == "alimentacion"
