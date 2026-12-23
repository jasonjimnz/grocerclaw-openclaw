"""T56 (ola 7): receipt batch — foto → preview/apply lote + undo."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from grocerclaw.services import actions as actions_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import receipts as svc
from grocerclaw.services import stores as store_svc

OCR = ("MERCADONA\n15/12/2026\n"
       "TOMATE 2 kg 1.50 3.00\nPAN 1 ud 0.90 0.90\nLECHE 2 ud 0.95 1.90\n"
       "GEL 1 ud 2.50 2.50\nDETERGENTE 1 ud 4.20 4.20\nTOTAL 11.90 EUR\n")

ITEMS_5 = [
    {"product": "tomate", "qty": 2, "unit": "kg", "price": 1.5, "category": "alimentacion"},
    {"product": "pan", "qty": 1, "unit": "ud", "price": 0.9, "category": "alimentacion"},
    {"product": "leche", "qty": 2, "unit": "ud", "price": 0.95, "category": "alimentacion"},
    {"product": "gel", "qty": 1, "unit": "ud", "price": 2.5, "category": "higiene"},
    {"product": "detergente", "qty": 1, "unit": "ud", "price": 4.2, "category": "higiene"},
]


def _snapshot(conn):
    tabs = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tabs}


def _transport(items=None, total=11.90, store="Mercadona", date="2026-12-15",
               usage=None):
    payload = {
        "store": store, "date": date, "currency": "EUR", "total": total,
        "items": ITEMS_5 if items is None else items,
    }
    resp = {"choices": [{"finish_reason": "stop",
                         "message": {"content": json.dumps(payload)}}]}
    if usage is not None:
        resp["usage"] = usage
    return lambda url, p, t: resp


def _img(tmp_path):
    p = tmp_path / "ticket.jpg"
    p.write_bytes(b"JPG-MOCK")
    return p


# --- preview (sin escritura) ----------------------------------------------

def test_batch_preview_full_no_writes_and_discrepancy(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_IN_PER_1M", "1")
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_OUT_PER_1M", "2")
    img = _img(tmp_path)
    before = _snapshot(conn)
    res = svc.batch_receipt(
        conn, img, ocr_fn=lambda p: OCR,
        transport=_transport(usage={"prompt_tokens": 1000,
                                    "completion_tokens": 500}))
    assert _snapshot(conn) == before, "preview no debe escribir nada"
    assert res["batch"] is True and res["applied"] is False
    assert res["dry_run"] is True and res["requires_confirmation"] is True
    assert res["receipt_id"] is None and res["batch_id"] is None
    assert res["store"] == "Mercadona" and res["date"] == "2026-12-15"
    assert res["ocr_text"] == OCR
    assert res["items_count"] == 5 and len(res["items"]) == 5
    items = res["items"]
    assert [i["product"] for i in items] == [
        "tomate", "pan", "leche", "gel", "detergente"]
    assert items[0]["qty"] == 2.0 and items[0]["unit"] == "kg"
    assert items[0]["price"] == 1.5 and items[0]["unit_price"] == 1.5
    assert items[0]["line_total"] == 3.0 and items[0]["unpriced"] is False
    assert items[3]["category"] == "higiene"
    assert res["lines_total"] == 12.5
    assert res["total"] == 11.9 and res["declared_total"] == 11.9
    assert res["reference_total"] == 11.9
    assert res["difference"] == 0.6
    assert res["difference_pct"] == 5.04
    assert res["threshold_pct"] == 2.0 and res["warning"] is True
    assert len(res["warnings"]) == 1 and "difiere un 5.04%" in res["warnings"][0]
    rec = res["reconciliation"]
    assert rec["lines_total"] == 12.5 and rec["paid_total"] == 11.9
    assert rec["warning"] is True and rec["method"] == "proportional"
    ext = res["extraction"]
    assert ext["source"] == "llm_json_schema" and ext["schema_valid"] is True
    assert ext["model"] and ext["tokens_in"] == 1000 and ext["tokens_out"] == 500
    assert ext["cost_usd"] == 0.002
    assert res["unpriced_count"] == 0 and res["unpriced_items"] == []


def test_batch_preview_threshold_and_store_override_detection(conn, tmp_path):
    store_svc.create_store(conn, "Lidl")
    img = _img(tmp_path)
    # extracción sin tienda/fecha → detecta Lidl del OCR y fecha del OCR
    res = svc.batch_receipt(
        conn, img, ocr_fn=lambda p: "LIDL\n15/12/2026\nPAN 1 ud 0.90 0.90\n"
                                    "TOTAL 0.90 EUR\n",
        transport=_transport(items=[ITEMS_5[1]], total=0.90, store=None,
                             date=None))
    assert res["store"] == "Lidl" and res["date"] == "2026-12-15"
    assert res["difference_pct"] == 0.0 and res["warning"] is False
    assert res["warnings"] == []
    # --store override gana (OCR sin TOTAL → referencia = total extraído)
    ocr_no_total = OCR.replace("TOTAL 11.90 EUR\n", "")
    res2 = svc.batch_receipt(
        conn, img, store="Alcampo", ocr_fn=lambda p: ocr_no_total,
        transport=_transport(total=12.25))  # 0.25/12.25 = 2.04 % → warning
    assert res2["store"] == "Alcampo"
    assert res2["difference_pct"] == 2.04 and res2["warning"] is True
    # 12.26 → 0.24/12.26 = 1.96 % → sin warning
    res3 = svc.batch_receipt(conn, img, ocr_fn=lambda p: ocr_no_total,
                             transport=_transport(total=12.26))
    assert res3["difference_pct"] == 1.96 and res3["warning"] is False
    with pytest.raises(ValueError, match="Imagen no encontrada"):
        svc.batch_receipt(conn, tmp_path / "no.jpg", ocr_fn=lambda p: OCR,
                          transport=_transport())


def test_batch_preview_fallback_heuristic_no_llm(conn, tmp_path):
    img = _img(tmp_path)
    before = _snapshot(conn)

    def boom(url, payload, timeout):
        raise RuntimeError("sin red")

    res = svc.batch_receipt(conn, img, ocr_fn=lambda p: OCR, transport=boom)
    assert _snapshot(conn) == before
    assert res["extraction"]["source"] == "fallback_heuristic"
    assert res["extraction"]["schema_valid"] is True
    assert res["items_count"] >= 4
    assert res["warning"] is True  # suma heurística vs TOTAL 11.90


# --- unpriced --------------------------------------------------------------

def test_batch_unpriced_marked_and_no_invented_price(conn, tmp_path):
    img = _img(tmp_path)
    items = [
        {"product": "pan", "qty": 1, "unit": "ud", "price": 0.90,
         "category": "alimentacion"},
        {"product": "tomate", "qty": 1, "unit": "kg", "price": 0,
         "category": "alimentacion"},
    ]
    preview = svc.batch_receipt(
        conn, img, ocr_fn=lambda p: OCR,
        transport=_transport(items=items, total=0.90))
    by = {i["product"]: i for i in preview["items"]}
    assert by["pan"]["unpriced"] is False and by["pan"]["price"] == 0.9
    assert by["tomate"]["unpriced"] is True
    assert by["tomate"]["price"] is None and by["tomate"]["unit_price"] is None
    assert by["tomate"]["line_total"] == 0.0
    assert preview["unpriced_count"] == 1 and preview["unpriced_items"] == ["tomate"]
    assert any("unpriced" in w for w in preview["warnings"])
    assert preview["lines_total"] == 0.9
    # apply: no inventa precio (price=0.0/unpriced en parsed_json), no actualiza price
    store_svc.create_store(conn, "Mercadona")
    applied = svc.batch_receipt(
        conn, img, ocr_fn=lambda p: OCR,
        transport=_transport(items=items, total=0.90), apply=True)
    assert applied["applied"] is True
    ai = {i["product"]: i for i in applied["items"]}
    assert ai["tomate"]["unpriced"] is True and ai["tomate"]["price"] is None
    assert ai["pan"]["price"] == 0.9
    parsed = json.loads(applied["receipt"]["parsed_json"])
    pt = next(p for p in parsed if p["product"] == "tomate")
    assert pt["unpriced"] is True and pt["price"] == 0.0
    # auto-precio: solo pan, NO tomate
    priced = {p["product"] for p in store_svc.list_prices(conn)}
    assert "pan" in priced and "tomate" not in priced
    # inventario sí recibe ambos (sin precio no significa sin cantidad)
    inv = {i["product"]: i["quantity"] for i in inv_svc.list_inventory(conn)}
    assert inv["pan"] == 1.0 and inv["tomate"] == 1.0


# --- apply batch -----------------------------------------------------------

def test_batch_apply_one_receipt_action_log_batch_and_tokens(conn, tmp_path,
                                                            monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_IN_PER_1M", "1")
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_OUT_PER_1M", "2")
    store_svc.create_store(conn, "Mercadona")
    img = _img(tmp_path)
    res = svc.batch_receipt(
        conn, img, ocr_fn=lambda p: OCR,
        transport=_transport(usage={"prompt_tokens": 1000,
                                    "completion_tokens": 500}),
        apply=True)
    assert res["applied"] is True and res["dry_run"] is False
    assert res["requires_confirmation"] is False
    assert res["receipt_id"] and res["batch_id"] == res["receipt_id"]
    assert res["action_log_kind"] == "receipt_apply_batch"
    assert res["action_log_id"] and res["extraction"]["tokens_in"] == 1000
    # una sola fila receipts + applied
    assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1
    rec = svc.get_receipt(conn, res["receipt_id"])
    assert rec["applied"] is True and rec["date"] == "2026-12-15"
    assert rec["ocr_text"] == OCR
    parsed = json.loads(rec["parsed_json"])
    assert len(parsed) == 5
    assert [p["category"] for p in parsed] == [
        "alimentacion", "alimentacion", "alimentacion", "higiene", "higiene"]
    assert round(sum(p["expense_amount"] for p in parsed), 2) == 11.9
    # expenses itemizados (5) con suma = total pagado 11.90
    assert res["expenses_count"] == 5 and res["expense_total"] == 11.9
    assert res["total"] == 11.9 and res["lines_total"] == 12.5
    assert res["reconciliation"]["warning"] is True
    assert res["reconciliation"]["method"] == "proportional"
    assert round(sum(e["amount"] for e in exp_svc.list_expenses(conn)), 2) == 11.9
    active = exp_svc.list_expenses(conn)
    assert all(e["source"] == "receipt" and e["receipt_id"] == res["receipt_id"]
               for e in active)
    # inventario y precios
    inv = {i["product"]: i["quantity"] for i in inv_svc.list_inventory(conn)}
    assert inv == {"tomate": 2.0, "pan": 1.0, "leche": 2.0, "gel": 1.0,
                   "detergente": 1.0}
    assert res["prices_updated_count"] == 5
    assert store_svc.get_price(conn, "Mercadona", "tomate")["price"] == 1.5
    # action_log: SOLO receipt_apply_batch (no receipt_apply) + tokens/coste
    assert actions_svc.list_log(conn, kind="receipt_apply") == []
    log = actions_svc.latest(conn, "receipt_apply_batch")
    assert log["id"] == res["action_log_id"]
    assert log["payload"]["receipt_id"] == res["receipt_id"]
    assert log["payload"]["batch"]["batch"] is True
    assert log["payload"]["batch"]["extraction"]["source"] == "llm_json_schema"
    assert log["tokens_in"] == 1000 and log["tokens_out"] == 500
    assert log["cost_usd"] == 0.002
    # apply individual sigue usando receipt_apply (comportamiento intacto)
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
                           ("/tmp/one.jpg", "PAN 1 ud 0.90\nTOTAL 0.90 EUR\n"))
        rid2 = int(cur.lastrowid)
    one = svc.apply_receipt(conn, rid2, [ITEMS_5[1]], store="Mercadona",
                            categories=["alimentacion"])
    assert one["action_log_kind"] == "receipt_apply"
    assert actions_svc.latest(conn, "receipt_apply")["id"] == one["action_log_id"]


# --- undo batch ------------------------------------------------------------

def test_batch_undo_works_like_receipt_undo(conn, tmp_path):
    inv_svc.set_quantity(conn, "leche", 1, unit="ud")
    inv_svc.set_quantity(conn, "tomate", 0.5, unit="kg")
    exp_svc.add_expense(conn, 50.0, category="alimentacion",
                        created_at="2026-12-10 10:00:00")
    before_inv = {i["product"]: i["quantity"] for i in inv_svc.list_inventory(conn)}
    img = _img(tmp_path)
    res = svc.batch_receipt(conn, img, ocr_fn=lambda p: OCR,
                            transport=_transport(), apply=True)
    bid = res["batch_id"]
    assert len(exp_svc.list_expenses(conn)) == 6  # 5 batch + 1 previo
    assert inv_svc.get_item(conn, "leche")["quantity"] == 3.0
    undone = svc.undo_receipt(conn, bid)
    assert undone["undone"] is True
    assert undone["expenses_marked_undone"] == 5
    assert undone["expense_total_reverted"] == 11.9
    assert undone["apply_log_id"] == res["action_log_id"]
    assert svc.get_receipt(conn, bid)["applied"] is False
    # inventario revertido exactamente
    inv_now = {i["product"]: i["quantity"] for i in inv_svc.list_inventory(conn)}
    assert {k: inv_now[k] for k in before_inv} == before_inv
    # gasto activo solo el previo
    active = exp_svc.list_expenses(conn)
    assert len(active) == 1 and active[0]["amount"] == 50.0
    # action_log: batch marcado undone + receipt_undo
    log = actions_svc.list_log(conn)
    assert log[0]["kind"] == "receipt_undo" and log[0]["undone"] is False
    batch_after = next(l for l in log if l["id"] == res["action_log_id"])
    assert batch_after["kind"] == "receipt_apply_batch"
    assert batch_after["undone"] is True
    with pytest.raises(ValueError, match="no está aplicado"):
        svc.undo_receipt(conn, bid)


# --- CLI -------------------------------------------------------------------

def test_cli_receipt_batch_preview_apply_undo(cli, conn, tmp_path, monkeypatch):
    img = _img(tmp_path)
    monkeypatch.setattr(svc, "ocr_image", lambda path, lang="spa+eng": OCR)
    from grocerclaw.services import llm_extract as llm_svc

    payload = {"store": "Mercadona", "date": "2026-12-15",
               "currency": "EUR", "total": 11.90, "items": ITEMS_5}

    def fake_post(url, p, timeout):
        return {"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps(payload)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50}}

    monkeypatch.setattr(llm_svc, "_post_json", fake_post)
    before = _snapshot(conn)
    code, prev = cli("receipt", "batch", str(img), "--json")
    assert code == 0 and prev["applied"] is False and prev["dry_run"] is True
    assert prev["requires_confirmation"] is True
    assert prev["items_count"] == 5 and prev["warning"] is True
    assert prev["difference_pct"] == 5.04
    assert prev["receipt_id"] is None and prev["batch_id"] is None
    assert _snapshot(conn) == before
    code, applied = cli("receipt", "batch", str(img), "--apply")
    assert code == 0 and applied["applied"] is True
    assert applied["receipt_id"] == applied["batch_id"]
    assert applied["action_log_kind"] == "receipt_apply_batch"
    assert applied["expenses_count"] == 5
    assert conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1
    code, undone = cli("receipt", "undo", str(applied["batch_id"]))
    assert code == 0 and undone["undone"] is True
    assert undone["expenses_marked_undone"] == 5
    assert svc.get_receipt(conn, applied["receipt_id"])["applied"] is False
    assert exp_svc.list_expenses(conn) == []
    code, err = cli("receipt", "batch", str(tmp_path / "no.png"))
    assert code == 1 and "no encontrada" in err["error"]


def test_cli_receipt_batch_help_and_skill():
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[1]
    p = subprocess.run([sys.executable, "-m", "grocerclaw.cli",
                        "receipt", "batch", "--help"], capture_output=True,
                       text=True, cwd=str(root))
    assert p.returncode == 0 and "preview" in p.stdout.lower()
    txt = (root / "skills" / "receipts" / "SKILL.md").read_text(encoding="utf-8")
    assert "receipt batch" in txt and "--apply" in txt
    assert "confirm" in txt.lower() and "unpriced" in txt
    assert "receipt_apply_batch" in txt


# --- F6 (2026-12-23): routing vision-first ----------------------------------

def test_batch_vision_path_when_supported(conn, tmp_path):
    """vision_check=True → extrae directo de la imagen, sin tocar OCR."""
    img = _img(tmp_path)
    seen = {"ocr": False}
    def ocr_never_called(p):
        seen["ocr"] = True
        return OCR
    def transport(url, payload, timeout):
        # payload visión: content[1] es image_url
        assert payload["messages"][1]["content"][1]["type"] == "image_url"
        return _transport()(url, payload, timeout)
    res = svc.batch_receipt(conn, img, ocr_fn=ocr_never_called,
                            transport=transport, vision_check=True)
    assert res["extraction_path"] == "vision_llm"
    assert seen["ocr"] is False, "el camino visión no debe llamar a OCR"
    assert res["items_count"] == 5


def test_batch_ocr_path_when_no_vision(conn, tmp_path):
    """vision_check=False → OCR tesseract + LLM de texto."""
    img = _img(tmp_path)
    ocr_calls = []
    def ocr(p):
        ocr_calls.append(p)
        return OCR
    def transport(url, payload, timeout):
        # camino de texto: content es string (no lista)
        assert isinstance(payload["messages"][1]["content"], str)
        return _transport()(url, payload, timeout)
    res = svc.batch_receipt(conn, img, ocr_fn=ocr,
                            transport=transport, vision_check=False)
    assert res["extraction_path"] == "ocr_llm"
    assert len(ocr_calls) == 1
    assert res["items_count"] == 5


def test_batch_vision_failure_falls_back_to_ocr(conn, tmp_path):
    """si el LLM de visión falla, se cae al camino OCR (recuperación)."""
    img = _img(tmp_path)
    ocr_calls = []
    def ocr(p):
        ocr_calls.append(p)
        return OCR
    def transport(url, payload, timeout):
        if payload["messages"][1]["content"][1]["type"] == "image_url":
            raise RuntimeError("API visión caída")
        return _transport()(url, payload, timeout)
    res = svc.batch_receipt(conn, img, ocr_fn=ocr,
                            transport=transport, vision_check=True)
    assert res["extraction_path"] == "ocr_llm"
    assert len(ocr_calls) == 1, "el fallback debe usar OCR"
    assert res["items_count"] == 5


def test_batch_vision_check_callable(conn, tmp_path):
    """vision_check=callable custom (contrato flyers: dict con supported)."""
    img = _img(tmp_path)
    calls = []
    def vision_probe(base, model):
        calls.append((base, model))
        return {"supported": False, "model": model, "reason": "custom"}
    def transport(url, payload, timeout):
        return _transport()(url, payload, timeout)
    res = svc.batch_receipt(conn, img, ocr_fn=lambda p: OCR,
                            transport=transport, vision_check=vision_probe)
    assert len(calls) == 1
    assert res["extraction_path"] == "ocr_llm"
