"""T58 (ola 8): modo receta — suggest LLM, add/list, missing + cesta, digest."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from grocerclaw.services import alerts as alerts_svc
from grocerclaw.services import cart as cart_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import llm_extract as llm_svc
from grocerclaw.services import recipes as svc
from grocerclaw.services import suggest as suggest_svc

ROOT = Path(__file__).resolve().parents[1]


def _mock_transport(recipes_data, usage=None, captured=None):
    resp = {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"recipes": recipes_data})}}]}
    if usage is not None:
        resp["usage"] = usage

    def transport(url, payload, timeout):
        if captured is not None:
            captured["url"] = url
            captured["payload"] = payload
            captured["timeout"] = timeout
        return resp
    return transport


def _seed_inv(conn):
    inv_svc.set_quantity(conn, "tomate", 6, unit="kg", expires_on="2026-12-19")
    inv_svc.set_quantity(conn, "leche", 4, unit="ud", expires_on="2026-12-25")
    inv_svc.set_quantity(conn, "arroz", 1, unit="kg")
    inv_svc.set_quantity(conn, "aceite", 0.5, unit="l")


# --- tabla / add / list / parse -------------------------------------------

def test_recipes_table_and_add_list_idempotent(conn):
    tabs = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "recipes" in tabs
    cols = [r[1] for r in conn.execute("PRAGMA table_info(recipes)")]
    assert cols == ["name", "uses_json", "added_at", "source"]
    r = svc.add_recipe(conn, "Tortilla de patatas",
                       "patata:3 ud,huevo:3 ud,cebolla:1 ud")
    assert r["name"] == "Tortilla de patatas" and r["source"] == "manual"
    assert r["uses"] == [
        {"product": "patata", "qty": 3.0, "unit": "ud"},
        {"product": "huevo", "qty": 3.0, "unit": "ud"},
        {"product": "cebolla", "qty": 1.0, "unit": "ud"},
    ]
    assert r["uses_count"] == 3 and r["added_at"]
    # upsert por nombre case-insensitive
    r2 = svc.add_recipe(conn, "tortilla de patatas", "patata:2 kg,queso:1 ud")
    assert r2["uses"] == [
        {"product": "patata", "qty": 2.0, "unit": "kg"},
        {"product": "queso", "qty": 1.0, "unit": "ud"},
    ]
    listed = svc.list_recipes(conn)
    assert len(listed) == 1
    assert listed[0]["name"].casefold() == "tortilla de patatas"
    assert svc.find_recipe(conn, "TORTILLA DE PATATAS")["uses"][0]["qty"] == 2.0
    assert svc.find_recipe(conn, "no existe") is None
    # sin --uses → receta vacía válida
    r3 = svc.add_recipe(conn, "Solo nombre")
    assert r3["uses"] == [] and r3["uses_count"] == 0
    with pytest.raises(ValueError, match="nombre"):
        svc.add_recipe(conn, "  ", "pan:1 ud")


def test_parse_uses_spec_variants():
    assert svc.parse_uses_spec("tomate:2 kg, queso:1 ud") == [
        {"product": "tomate", "qty": 2.0, "unit": "kg"},
        {"product": "queso", "qty": 1.0, "unit": "ud"},
    ]
    assert svc.parse_uses_spec("leche:2l,pan") == [
        {"product": "leche", "qty": 2.0, "unit": "l"},
        {"product": "pan", "qty": 1.0, "unit": "ud"},
    ]
    assert svc.parse_uses_spec([{"product": "tomate", "qty": 1.5,
                                 "unit": "kg"}]) == [
        {"product": "tomate", "qty": 1.5, "unit": "kg"}]
    assert svc.parse_uses_spec("") == [] and svc.parse_uses_spec(None) == []
    for bad in ("tomate:dos kg", "tomate:-2 kg", "tomate:0 ud"):
        with pytest.raises(ValueError):
            svc.parse_uses_spec(bad)
    with pytest.raises(ValueError):
        svc.parse_uses_spec(123)


# --- recipes suggest LLM ---------------------------------------------------

def test_suggest_normalizes_uses_missing_and_inventory_priority(conn):
    _seed_inv(conn)
    captured = {}
    recipes = [
        {
            "name": "Ensalada de tomate",
            "uses": [
                {"product": "TOMATE", "qty": 2, "unit": "kg"},
                {"product": "queso", "qty": 1, "unit": "ud"},
                {"product": "tomate", "qty": 9, "unit": "kg"},
                {"product": "unicornio", "qty": 1, "unit": "ud"},
            ],
            "missing": [
                {"product": "aceite de oliva", "qty": 1, "unit": "l"},
                {"product": "leche", "qty": 1, "unit": "ud"},
            ],
            "servings": 2,
            "note": "Usa el tomate que caduca antes.",
        },
        {
            "name": "Receta sin inventario",
            "uses": [{"product": "detergente", "qty": 1, "unit": "ud"}],
            "missing": [],
            "servings": 1,
            "note": "",
        },
        {
            "name": "Leche con arroz",
            "uses": [
                {"product": "leche", "qty": 1, "unit": "l"},  # unidad → ud inventario
                {"product": "arroz", "qty": 1, "unit": "kg"},
            ],
            "missing": [],
            "servings": 3,
            "note": "Postre rápido",
        },
    ]
    res = svc.suggest_recipes(
        conn, max_recipes=2, on="2026-12-17", base_url="http://mock/v1",
        model="mock-model",
        transport=_mock_transport(recipes,
                                  usage={"prompt_tokens": 100,
                                         "completion_tokens": 50},
                                  captured=captured))
    assert res["ok"] is True and res["count"] == 2
    assert res["inventory_count"] == 4 and res["generated_by"] == "llm"
    assert res["model"] == "mock-model"
    assert res["tokens_in"] == 100 and res["tokens_out"] == 50
    assert isinstance(res["latency_ms"], int) and res["latency_ms"] >= 0
    assert res["reason"] is None
    r1, r2 = res["recipes"]
    assert r1["name"] == "Ensalada de tomate"
    # uses SOLO productos del inventario, normalizados (nombre/unidad del inventario)
    assert r1["uses"] == [{"product": "tomate", "qty": 2.0, "unit": "kg"}]
    missing = {m["product"]: m for m in r1["missing"]}
    assert "queso" in missing and missing["queso"] == {
        "product": "queso", "qty": 1.0, "unit": "ud"}
    assert "unicornio" in missing  # use inexistente movido a missing, no a uses
    assert "aceite de oliva" in missing
    assert "leche" not in missing  # estaba en inventario: no es missing
    assert "detergente" not in [u["product"] for u in r1["uses"]]
    assert r1["servings"] == 2 and r1["note"].startswith("Usa el tomate")
    # la receta sin inventario se descarta; max=2 la corta
    assert r2["name"] == "Leche con arroz"
    assert r2["uses"] == [
        {"product": "leche", "qty": 1.0, "unit": "ud"},
        {"product": "arroz", "qty": 1.0, "unit": "kg"},
    ]
    assert r2["missing"] == [] and r2["servings"] == 3
    # prompt: contrato + inventario ordenado por caducidad (tomate 2 días primero)
    blob = json.dumps(captured["payload"], ensure_ascii=False)
    assert "days_until_expiry" in blob
    assert '"recipes"' in captured["payload"]["messages"][0]["content"]
    user = captured["payload"]["messages"][1]["content"]
    assert user.index('"tomate"') < user.index('"leche"') < user.index('"arroz"')
    inv_tom = {"product": "tomate", "qty": 6.0, "unit": "kg",
               "days_until_expiry": 2}
    assert '"product": "tomate"' in user and '"days_until_expiry": 2' in user
    assert captured["payload"]["temperature"] == 0
    assert res["expiring_soon"] and any(
        e["product"] == "tomate" for e in res["expiring_soon"])


def test_suggest_no_llm_returns_expiring_fallback(conn, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_MODEL", raising=False)
    _seed_inv(conn)

    def boom(*a, **k):
        raise AssertionError("no debe llamar al LLM")

    res = svc.suggest_recipes(conn, max_recipes=3, on="2026-12-17",
                              transport=boom)
    assert res["ok"] is False and res["reason"] == "no_llm"
    assert res["recipes"] == [] and res["count"] == 0
    assert res["generated_by"] is None
    assert "export GROCERCLAW_LLM_URL=" in res["action"]
    assert res["env"]["GROCERCLAW_LLM_URL"].startswith("http")
    assert res["inventory_count"] == 4
    exp = {e["product"]: e for e in res["expiring_soon"]}
    assert "tomate" in exp and exp["tomate"]["days_left"] == 2
    assert exp["tomate"]["qty"] == 6.0 and exp["tomate"]["unit"] == "kg"
    assert "arroz" not in exp  # sin caducidad


def test_suggest_llm_error_and_invalid_json_do_not_invent(conn):
    _seed_inv(conn)

    def boom(url, p, t):
        raise RuntimeError("sin red")

    res = svc.suggest_recipes(conn, on="2026-12-17", base_url="http://mock/v1",
                              transport=boom)
    assert res["ok"] is False and res["recipes"] == []
    assert res["reason"].startswith("llm_error:")
    assert res["expiring_soon"]
    bad = lambda u, p, t: {"choices": [{"message": {"content": "no-json"}}]}
    res2 = svc.suggest_recipes(conn, on="2026-12-17", base_url="http://mock/v1",
                               transport=bad)
    assert res2["ok"] is False and res2["recipes"] == []
    assert res2["reason"].startswith("llm_error:")
    with pytest.raises(ValueError, match="max"):
        svc.suggest_recipes(conn, max_recipes=0, base_url="http://mock/v1")


# --- missing ---------------------------------------------------------------

def test_missing_saved_recipe_and_add_to_cart_confirmation(conn):
    _seed_inv(conn)
    svc.add_recipe(conn, "Tortilla T58",
                   "tomate:5 kg,queso:1 ud,aceite:2 l")
    res = svc.missing_for_meal(conn, "tortilla t58")
    assert res["ok"] is True and res["meal"] == "Tortilla T58"
    assert res["meal_source"] == "saved"
    assert res["uses"] == [
        {"product": "tomate", "qty": 5.0, "unit": "kg"},
        {"product": "queso", "qty": 1.0, "unit": "ud"},
        {"product": "aceite", "qty": 2.0, "unit": "l"},
    ]
    # tomate 6 kg >=5 → no falta; queso ausente 1 ud; aceite 0.5 <2 → 1.5 l
    assert res["missing"] == [
        {"product": "queso", "qty": 1.0, "unit": "ud"},
        {"product": "aceite", "qty": 1.5, "unit": "l"},
    ]
    assert res["missing_count"] == 2
    assert res["added_to_cart"] is False and res["added_count"] == 0
    assert res["cart_count"] == 0
    # --add-to-cart (confirmación explícita) añade solo los faltantes
    res2 = svc.missing_for_meal(conn, "Tortilla T58", add_to_cart=True)
    assert res2["added_to_cart"] is True and res2["added_count"] == 2
    assert res2["cart_count"] == 2
    cart = {i["product"]: i for i in cart_svc.list_items(conn)}
    assert cart["queso"]["quantity"] == 1.0 and cart["queso"]["unit"] == "ud"
    assert cart["queso"]["purpose"] == "receta: Tortilla T58"
    assert cart["aceite"]["quantity"] == 1.5 and cart["aceite"]["unit"] == "l"
    assert "tomate" not in cart


def test_missing_inline_partial_unit_mismatch_and_errors(conn):
    _seed_inv(conn)
    res = svc.missing_for_meal(conn, "tomate:10 kg,queso:1 ud")
    assert res["meal_source"] == "inline"
    assert res["missing"] == [
        {"product": "tomate", "qty": 4.0, "unit": "kg"},
        {"product": "queso", "qty": 1.0, "unit": "ud"},
    ]
    # unidad incompatible (receta pide l, inventario leche en ud) → falta completa
    res2 = svc.missing_for_meal(conn, "leche:2 l")
    assert res2["missing"] == [{"product": "leche", "qty": 2.0, "unit": "l"}]
    # todo disponible → missing vacío
    res3 = svc.missing_for_meal(conn, "tomate:1 kg,leche:2 ud")
    assert res3["missing"] == [] and res3["missing_count"] == 0
    with pytest.raises(ValueError, match="no encontrada"):
        svc.missing_for_meal(conn, "Receta inexistente")
    with pytest.raises(ValueError, match="meal"):
        svc.missing_for_meal(conn, "   ")


# --- digest recipes --------------------------------------------------------

def test_digest_recipes_section_only_with_llm(conn, monkeypatch):
    _seed_inv(conn)
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_MODEL", raising=False)
    dg0 = digest_svc.morning(conn, on="2026-12-17")
    assert "recipes" not in dg0["sections"] and "recipes" not in dg0
    # plan no se toca por recetas
    plan0 = suggest_svc.smart_plan(conn, on="2026-12-17")
    assert "recipes" not in plan0
    # con LLM mock: sección recipes con top 1 + missing_count
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "mock-chef")
    data = [
        {"name": "Receta A", "uses": [{"product": "tomate", "qty": 2, "unit": "kg"}],
         "missing": [{"product": "queso", "qty": 1, "unit": "ud"}],
         "servings": 2, "note": "primera"},
        {"name": "Receta B", "uses": [{"product": "leche", "qty": 1, "unit": "ud"}],
         "missing": [], "servings": 1, "note": "segunda"},
    ]
    monkeypatch.setattr(llm_svc, "_post_json",
                        lambda url, p, t: {"choices": [{"message": {
                            "content": json.dumps({"recipes": data})}}]})
    dg = digest_svc.morning(conn, on="2026-12-17")
    assert "recipes" in dg["sections"]
    rec = dg["recipes"]
    assert rec["count"] == 1 and rec["missing_count"] == 1
    assert rec["recipe"]["name"] == "Receta A"
    assert rec["recipe"]["uses"] == [
        {"product": "tomate", "qty": 2.0, "unit": "kg"}]
    line = next(l for l in dg["text"].splitlines()
                if l.startswith("🍽️ Receta sugerida"))
    assert "Receta A" in line and "faltan 1" in line and "queso" in line
    assert all(len(l) < 300 for l in dg["text"].splitlines())
    # suggest plan sigue sin cambios
    plan1 = suggest_svc.smart_plan(conn, on="2026-12-17")
    assert "recipes" not in plan1
    # LLM devuelve solo recetas no ancladas al inventario → sin sección
    monkeypatch.setattr(llm_svc, "_post_json",
                        lambda url, p, t: {"choices": [{"message": {
                            "content": json.dumps({"recipes": [
                                {"name": "Fantasma",
                                 "uses": [{"product": "detergente",
                                           "qty": 1, "unit": "ud"}],
                                 "missing": [], "servings": 1, "note": ""}]})}}]})
    dg2 = digest_svc.morning(conn, on="2026-12-17")
    assert "recipes" not in dg2["sections"]


# --- CLI -------------------------------------------------------------------

def test_cli_recipe_add_list_missing_cart_and_suggest(cli, conn, monkeypatch):
    _seed_inv(conn)
    code, out = cli("recipe", "add", "--name", "Tortilla",
                    "--uses", "tomate:5 kg,queso:1 ud,aceite:2 l")
    assert code == 0 and out["recipe"]["name"] == "Tortilla"
    assert out["recipe"]["uses_count"] == 3
    code, out = cli("recipe", "list")
    assert code == 0 and out["count"] == 1
    assert out["recipes"][0]["name"] == "Tortilla"
    code, out = cli("recipes", "missing", "--meal", "Tortilla")
    assert code == 0 and out["missing_count"] == 2
    assert out["added_count"] == 0 and out["cart_count"] == 0
    code, out = cli("recipes", "missing", "--meal", "Tortilla", "--add-to-cart")
    assert code == 0 and out["added_count"] == 2 and out["cart_count"] == 2
    code, cart = cli("cart", "list")
    assert cart["count"] == 2
    # suggest sin LLM
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_MODEL", raising=False)
    code, out = cli("recipes", "suggest", "--json")
    assert code == 0 and out["ok"] is False and out["reason"] == "no_llm"
    assert out["recipes"] == [] and out["expiring_soon"]
    # suggest con LLM mock
    monkeypatch.setattr(llm_svc, "_post_json",
                        lambda url, p, t: {"choices": [{"message": {
                            "content": json.dumps({"recipes": [
                                {"name": "Receta CLI",
                                 "uses": [{"product": "tomate", "qty": 2,
                                           "unit": "kg"}],
                                 "missing": [{"product": "sal",
                                              "qty": 1, "unit": "ud"}],
                                 "servings": 2, "note": "ok"}]})}}]})
    code, out = cli("recipes", "suggest", "--max", "1", "--json",
                    "--base-url", "http://mock/v1")
    assert code == 0 and out["ok"] is True and out["count"] == 1
    assert out["recipes"][0]["name"] == "Receta CLI"
    assert out["recipes"][0]["missing"] == [
        {"product": "sal", "qty": 1.0, "unit": "ud"}]


def test_skill_recipes_and_assets():
    skill_dir = ROOT / "skills" / "recipes"
    txt = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert "recipes suggest" in txt and "recipes missing" in txt
    assert "--add-to-cart" in txt and "confirm" in txt.lower()
    assert "uses" in txt and "no_llm" in txt
    asset = skill_dir / "assets" / "recipes_examples.json"
    assert asset.is_file()
    data = json.loads(asset.read_text(encoding="utf-8"))
    assert "suggest_response_example" in data and "missing_example" in data
    ex = data["suggest_response_example"]["recipes"][0]
    assert {"name", "uses", "missing", "servings", "note"} <= set(ex)
