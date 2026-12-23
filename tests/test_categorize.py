"""T28 (G1): auto-categorización por reglas + aprendizaje de memoria."""
from __future__ import annotations

import json

import pytest

from grocerclaw.services import cart as cart_svc
from grocerclaw.services import categorize as svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import receipts as rec_svc
from grocerclaw.services import settings as settings_svc


# --- reglas base -----------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("Leche entera", "lacteos"),
    ("Yogures naturales", "lacteos"),
    ("Agua mineral 1.5 l", "bebida"),
    ("Coca Cola 2 ud", "bebida"),
    ("Pollo asado", "carnicos"),
    ("Jamon serrano", "carnicos"),
    ("Merluza", "pescado"),
    ("Tomates 2 kg", "huerto"),
    ("Lechuga", "huerto"),
    ("Manzanas", "fruta"),
    ("Plátano de Canarias", "fruta"),
    ("Pan de molde", "horneados"),
    ("Galletas maría", "horneados"),
    ("Arroz redondo", "despensa"),
    ("Aceite de oliva", "despensa"),
    ("Gel de ducha", "higiene"),
    ("Detergente 30 lavados", "higiene"),
    ("Bombillas LED", "hogar"),
    ("Pizza congelada", "congelados"),
    ("Patatas fritas", "snacks"),
])
def test_base_keyword_rules(conn, text, expected):
    cat, source = svc.categorize(description=text, db=conn)
    assert (cat, source) == (expected, "rules")


def test_default_when_no_rule_no_memory(conn):
    cat, source = svc.categorize(description="producto rarísimo xyz", db=conn)
    assert (cat, source) == ("alimentacion", "default")
    assert svc.categorize(description="", db=conn) == ("alimentacion", "default")
    assert svc.categorize(description=None, products=None, db=conn) == ("alimentacion", "default")


def test_products_list_and_determinism(conn):
    a = svc.categorize(description=None, products=["tomate", "pan"], store="Mercadona",
                       db=conn, on="2026-12-17")
    b = svc.categorize(description=None, products=["tomate", "pan"], store="Mercadona",
                       db=conn, on="2026-12-17")
    assert a == b == ("huerto", "rules")
    # también acepta products como string
    assert svc.categorize(description=None, products="leche", db=conn) == ("lacteos", "rules")


def test_settings_override_base_rules(conn):
    # la tabla base se puede sobrescribir entera con settings category_rules
    settings_svc.set_setting(conn, "category_rules",
                             json.dumps({"super": ["producto x", "leche"]}))
    assert svc.categorize(description="producto x", db=conn) == ("super", "rules")
    # "leche" ahora es super por el override; lo que no esté en el override cae a default
    assert svc.categorize(description="leche", db=conn) == ("super", "rules")
    assert svc.categorize(description="tomate", db=conn) == ("alimentacion", "default")
    info = svc.list_categories(conn)
    assert info["rules_source"] == "settings"


# --- reglas explícitas de usuario -----------------------------------------

def test_explicit_rule_set_beats_keyword_and_plural(conn):
    res = svc.set_product_rule(conn, "tomate", "hortufa")
    assert res["product"] == "tomate" and res["category"] == "hortufa"
    assert svc.categorize(description="tomate", db=conn) == ("hortufa", "rules")
    assert svc.categorize(description="Tomates", db=conn) == ("hortufa", "rules")
    # «tomate cherry» es otro producto (no lo captura la regla exacta de tomate):
    # cae en la regla por palabra huerto
    assert svc.categorize(description="tomate cherry", db=conn) == ("huerto", "rules")
    # no afecta a otros productos
    assert svc.categorize(description="lechuga", db=conn) == ("huerto", "rules")
    # persistido en settings category_products
    settings = {s["key"]: s["value"] for s in settings_svc.list_settings(conn)}
    assert json.loads(settings["category_products"]) == {"tomate": "hortufa"}


def test_explicit_rule_unset_idempotent(conn):
    svc.set_product_rule(conn, "tomate", "hortufa")
    res = svc.unset_product_rule(conn, "tomates")
    assert res["removed"] is True and res["removed_keys"] == ["tomate"]
    assert res["explicit_rules"] == {}
    assert svc.categorize(description="tomate", db=conn) == ("huerto", "rules")
    res2 = svc.unset_product_rule(conn, "tomate")
    assert res2["removed"] is False
    with pytest.raises(ValueError):
        svc.set_product_rule(conn, " ", "x")
    with pytest.raises(ValueError):
        svc.set_product_rule(conn, "x", "  ")


# --- aprendizaje (memoria de último uso) ----------------------------------

def test_learned_memory_from_previous_expense(conn):
    # primera vez: sin regla para "quinoa" → default; usuario la categoriza a mano
    assert svc.categorize(description="quinoa", db=conn) == ("alimentacion", "default")
    exp_svc.add_expense(conn, 3.5, category="despensa", description="quinoa")
    # siguiente vez sin categoría: aprende de la memoria (source learned)
    assert svc.categorize(description="quinoa", db=conn) == ("despensa", "learned")
    # plural/singular simple y acentos
    exp_svc.add_expense(conn, 2.0, category="despensa", description="quinoa")
    assert svc.categorize(description="quinoas", db=conn) == ("despensa", "learned")
    mem = svc.learned_memory(conn)
    assert any(m["product"] == "quinoa" and m["category"] == "despensa" and m["uses"] == 2
               for m in mem)


def test_learned_memory_uses_most_recent_category(conn):
    exp_svc.add_expense(conn, 2.0, category="hogar", description="producto xyz",
                        created_at="2026-12-10 10:00:00")
    exp_svc.add_expense(conn, 2.0, category="ocio", description="producto xyz",
                        created_at="2026-12-12 10:00:00")
    assert svc.categorize(description="producto xyz", db=conn) == ("ocio", "learned")
    info = svc.list_categories(conn)
    entry = next(m for m in info["learned"] if m["product"] == "producto xyz")
    assert entry["category"] == "ocio" and entry["uses"] == 2
    assert entry["last_used"] == "2026-12-12 10:00:00"


def test_keyword_rules_take_precedence_over_learned_memory(conn):
    # memoria manual de tomate → aberracion; la regla por palabra (huerto) gana
    exp_svc.add_expense(conn, 2.0, category="aberracion", description="tomate")
    assert svc.categorize(description="tomate", db=conn) == ("huerto", "rules")


def test_explicit_rule_takes_precedence_over_learned_and_rules(conn):
    exp_svc.add_expense(conn, 2.0, category="otra", description="tomate")
    svc.set_product_rule(conn, "tomate", "hortufa")
    assert svc.categorize(description="tomates", db=conn) == ("hortufa", "rules")


def test_existing_expenses_not_rewritten(conn):
    exp_svc.add_expense(conn, 10.0, category="alimentacion", description="tomate")
    svc.set_product_rule(conn, "tomate", "hortufa")
    # las categorías ya guardadas no se tocan en masa
    row = exp_svc.list_expenses(conn)[0]
    assert row["category"] == "alimentacion"
    new = exp_svc.add_expense(conn, 5.0, description="tomate")  # sin categoría
    assert new["category"] == "hortufa"
    cats = sorted(e["category"] for e in exp_svc.list_expenses(conn))
    assert cats == ["alimentacion", "hortufa"]


def test_memory_ignores_undone_and_empty_descriptions(conn):
    exp_svc.add_expense(conn, 2.0, category="ocio", description="cosa rara")
    with conn:
        conn.execute("UPDATE expenses SET status='undone'")
    assert svc.categorize(description="cosa rara", db=conn) == ("alimentacion", "default")
    exp_svc.add_expense(conn, 1.0, category="ocio")  # sin description
    assert all(m["product"] for m in svc.learned_memory(conn))


# --- receipt itemization + llm_extract ------------------------------------

def test_receipt_itemization_fills_missing_categories_and_respects_provided(conn):
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
                           ("/tmp/r.png", "TOTAL 10.00 EUR"))
        rid = int(cur.lastrowid)
    items = [{"product": "tomate", "qty": 2, "unit": "kg", "price": 1.5},
             {"product": "gel", "qty": 1, "unit": "ud", "price": 2.5},
             {"product": "producto raro xyz", "qty": 1, "unit": "ud", "price": 1.0}]
    res = rec_svc.apply_receipt(
        conn, rid, items, store="Mercadona",
        categories=[None, "drogueria", None], total=8.0)
    assert res["itemized"] is True and res["expenses_count"] == 3
    cats = {e["description"]: e["category"] for e in res["expenses"]}
    assert cats["tomate"] == "huerto"            # autollenado con regla
    assert cats["gel"] == "drogueria"            # categoría provista respetada
    assert cats["producto raro xyz"] == "alimentacion"  # default
    sources = {c["product"]: c["source"] for c in res["category_sources"]}
    assert sources["tomate"] == "rules"
    assert sources["gel"] == "provided"
    assert sources["producto raro xyz"] == "default"
    parsed = json.loads(rec_svc.get_receipt(conn, rid)["parsed_json"])
    assert {p["product"]: p["category_source"] for p in parsed} == {
        "tomate": "rules", "gel": "provided", "producto raro xyz": "default"}


def test_receipt_itemization_uses_user_rule_and_learns_from_llm_category(conn):
    svc.set_product_rule(conn, "tomate", "hortufa")
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
                           ("/tmp/r2.png", "TOTAL 5.00 EUR"))
        rid = int(cur.lastrowid)
    res = rec_svc.apply_receipt(
        conn, rid,
        [{"product": "tomate", "qty": 1, "price": 1.0},
         {"product": "quinoa", "qty": 1, "price": 2.0}],
        categories=[None, "semillas"])
    cats = {e["description"]: e["category"] for e in res["expenses"]}
    assert cats == {"tomate": "hortufa", "quinoa": "semillas"}
    # la categoría provista por el LLM queda aprendida para la próxima vez
    assert svc.categorize(description="quinoa", db=conn) == ("semillas", "learned")


def test_llm_extract_missing_category_none_and_apply_fills(conn, tmp_path, monkeypatch):
    from grocerclaw.services import llm_extract as llm_svc
    extraction = {"store": "Mercadona", "date": "2026-12-17", "currency": "EUR",
                  "total": 3.0,
                  "items": [{"product": "leche", "qty": 1, "unit": "l", "price": 3.0,
                             "category": None}]}
    norm, errors = llm_svc.normalize_extraction(extraction)
    assert errors == [] and norm["items"][0]["category"] is None
    assert llm_svc.validate_extraction(norm) == []
    res = llm_svc.extract_receipt_text(
        "TOTAL 3.00 EUR",
        transport=lambda url, payload, timeout: {
            "choices": [{"finish_reason": "stop",
                         "message": {"content": json.dumps(extraction)}}]})
    ext = res["extraction"]
    assert res["source"] == "llm_json_schema"
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
                           ("/tmp/r3.png", "TOTAL 3.00 EUR"))
        rid = int(cur.lastrowid)
    applied = rec_svc.apply_receipt(
        conn, rid, ext["items"], store=ext["store"], total=ext["total"],
        categories=[i["category"] for i in ext["items"]])
    assert applied["expenses"][0]["category"] == "lacteos"
    assert applied["expenses"][0]["description"] == "leche"


# --- CLI -------------------------------------------------------------------

def test_cli_expense_add_auto_category_and_manual_source(cli):
    # regla por palabra → source rules
    code, out = cli("expense", "add", "3.5", "--store", "Mercadona",
                    "--description", "Leche entera", "--date", "2026-12-17")
    assert code == 0 and out["expense"]["category"] == "lacteos"
    assert out["category_source"] == "rules"
    # default → alimentacion / default
    code, out = cli("expense", "add", "2", "--description", "producto raro xyz",
                    "--date", "2026-12-17")
    assert code == 0 and out["expense"]["category"] == "alimentacion"
    assert out["category_source"] == "default"
    # manual gana y alimenta la memoria → siguiente sin categoría: learned
    code, out = cli("expense", "add", "4", "--description", "producto raro xyz",
                    "--category", "hogar", "--date", "2026-12-17")
    assert code == 0 and out["expense"]["category"] == "hogar"
    assert out["category_source"] == "manual"
    code, out = cli("expense", "add", "1.5", "--description", "producto raro xyz",
                    "--date", "2026-12-18")
    assert code == 0 and out["expense"]["category"] == "hogar"
    assert out["category_source"] == "learned"


def test_cli_category_list_set_unset(cli):
    cli("expense", "add", "3", "--description", "quinoa", "--category", "despensa",
        "--date", "2026-12-17")
    code, out = cli("category", "list")
    assert code == 0 and out["count"] >= 1 and out["default_category"] == "alimentacion"
    entry = next(e for e in out["learned"] if e["product"] == "quinoa")
    assert entry["category"] == "despensa" and entry["uses"] == 1
    assert out["explicit_rules"] == {}

    code, out = cli("category", "set", "tomate", "hortufa")
    assert code == 0 and out["explicit_rules"] == {"tomate": "hortufa"}
    code, out = cli("expense", "add", "2", "--description", "tomates")
    assert out["expense"]["category"] == "hortufa" and out["category_source"] == "rules"
    code, out = cli("category", "list")
    assert out["explicit_rules"] == {"tomate": "hortufa"}

    code, out = cli("category", "unset", "tomates")
    assert code == 0 and out["removed"] is True and out["explicit_rules"] == {}
    code, out = cli("expense", "add", "2", "--description", "tomates")
    assert out["expense"]["category"] == "huerto" and out["category_source"] == "rules"


def test_cli_receipt_apply_missing_categories_autofill(cli, monkeypatch):
    from grocerclaw.services import receipts as receipts_svc
    monkeypatch.setattr(receipts_svc, "ocr_image",
                        lambda path, lang="spa+eng", timeout=120: "TOTAL 4.00 EUR")
    code, out = cli("receipt", "ocr", "/tmp/t28.png")
    rid = out["receipt"]["id"]
    items = json.dumps([{"product": "leche", "qty": 1, "unit": "l", "price": 2.0},
                        {"product": "pan", "qty": 2, "unit": "ud", "price": 1.0}])
    code, applied = cli("receipt", "apply", rid, "--items", items,
                        "--categories", "[null, null]", "--store", "Mercadona")
    assert code == 0 and applied["itemized"] is True
    cats = {e["description"]: e["category"] for e in applied["expenses"]}
    assert cats == {"leche": "lacteos", "pan": "horneados"}
    sources = {c["product"]: c["source"] for c in applied["category_sources"]}
    assert sources == {"leche": "rules", "pan": "rules"}
