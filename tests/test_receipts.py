"""Recibos: parse_items, apply_receipt, OCR (mock + tesseract real si existe)."""
from __future__ import annotations

import shutil

import pytest

from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import receipts as svc


def _new_receipt(conn, text="MERCADONA\nTOMATE 2 kg 1.60\nARROZ 1 kg 1.15\n"):
    with conn:
        cur = conn.execute(
            "INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)", ("/tmp/mock.jpg", text))
        rid = int(cur.lastrowid)
    return rid


# --- parse_items -----------------------------------------------------------

def test_parse_items_valid_json_string():
    items = svc.parse_items('[{"product":"Tomate","qty":2,"unit":"kg","price":1.6},'
                            '{"product":"arroz","qty":1,"price":1.15}]')
    assert items[0] == {"product": "Tomate", "qty": 2.0, "unit": "kg",
                        "price": 1.6, "size": 1.0, "line_total": 3.2}
    assert items[1]["unit"] == "ud"
    assert items[1]["line_total"] == 1.15


def test_parse_items_aliases_and_wrapper():
    items = svc.parse_items({"items": [{"name": "Leche", "quantity": 2, "price": 0.95}]})
    assert items == [{"product": "Leche", "qty": 2.0, "unit": "ud",
                      "price": 0.95, "size": 1.0, "line_total": 1.9}]


@pytest.mark.parametrize("raw", [
    "no-json", "{}", "[]", '[{"qty": 1}]', '[{"product": "x", "qty": 0}]',
    '[{"product": "x", "qty": -1}]', '[{"product": "x", "price": -2}]', '[1]',
])
def test_parse_items_invalid(raw):
    with pytest.raises(ValueError):
        svc.parse_items(raw)


# --- apply_receipt ---------------------------------------------------------

def test_apply_receipt_updates_inventory_and_expense(conn):
    rid = _new_receipt(conn)
    res = svc.apply_receipt(conn, rid,
                            '[{"product":"tomate","qty":2,"unit":"kg","price":1.6},'
                            '{"product":"arroz","qty":1,"unit":"kg","price":1.15}]',
                            store="Mercadona")
    assert res["items_count"] == 2
    assert res["total"] == 4.35
    assert res["expense"]["amount"] == 4.35
    assert res["expense"]["source"] == "receipt"
    assert res["expense"]["store"] == "Mercadona"
    assert res["expense"]["receipt_id"] == rid
    assert res["receipt"]["applied"] is True
    inv = {i["product"]: i for i in inv_svc.list_inventory(conn)}
    assert inv["tomate"]["quantity"] == 2.0 and inv["tomate"]["unit"] == "kg"
    assert inv["arroz"]["quantity"] == 1.0
    # el gasto queda persistido y enlazado
    stored = exp_svc.get_expense(conn, res["expense"]["id"])
    assert stored["receipt_id"] == rid
    assert stored["source"] == "receipt"


def test_apply_receipt_total_override_with_promotion(conn):
    """Recibo real con promo: el gasto es el importe pagado, no la suma de líneas."""
    rid = _new_receipt(conn)
    res = svc.apply_receipt(conn, rid,
                            '[{"product":"tomate","qty":2,"unit":"kg","price":1.6},'
                            '{"product":"pringles","qty":1,"unit":"ud","price":1.99}]',
                            store="Dia", total=4.19)  # 5.19 líneas − 1.00 promo
    assert res["items_count"] == 2
    assert res["expense"]["amount"] == 4.19
    # el inventario sigue sumando las líneas reales
    inv = {i["product"]: i for i in inv_svc.list_inventory(conn)}
    assert inv["tomate"]["quantity"] == 2.0
    assert inv["pringles"]["quantity"] == 1.0


def test_apply_receipt_accumulates_inventory(conn):
    inv_svc.adjust(conn, "arroz", 0.5, unit="kg")
    rid = _new_receipt(conn)
    svc.apply_receipt(conn, rid, '[{"product":"arroz","qty":1,"unit":"kg","price":1.15}]')
    assert inv_svc.get_item(conn, "arroz")["quantity"] == 1.5


def test_apply_receipt_cannot_reapply(conn):
    rid = _new_receipt(conn)
    svc.apply_receipt(conn, rid, '[{"product":"arroz","qty":1,"price":1.15}]')
    with pytest.raises(ValueError, match="ya fue aplicado"):
        svc.apply_receipt(conn, rid, '[{"product":"arroz","qty":1,"price":1.15}]')
    assert len(exp_svc.list_expenses(conn)) == 1


def test_apply_receipt_unknown_or_invalid(conn):
    with pytest.raises(ValueError, match="no encontrado"):
        svc.apply_receipt(conn, 999, '[{"product":"x","qty":1,"price":1}]')
    rid = _new_receipt(conn)
    with pytest.raises(ValueError):
        svc.apply_receipt(conn, rid, "[]")
    assert svc.get_receipt(conn, rid)["applied"] is False
    assert exp_svc.list_expenses(conn) == []


# --- OCR -------------------------------------------------------------------

def test_ocr_image_missing_file(conn, tmp_path):
    with pytest.raises(ValueError, match="no encontrada"):
        svc.ocr_receipt(conn, tmp_path / "no-existe.png")


def test_ocr_receipt_uses_tesseract(conn, tmp_path, monkeypatch):
    image = tmp_path / "ticket.png"
    image.write_bytes(b"fake")
    calls = {}

    def fake_ocr_image(path, lang="spa+eng", timeout=120):
        calls["path"] = path
        calls["lang"] = lang
        return "MERCADONA\nTOMATE 2 kg 1.60\n"

    monkeypatch.setattr(svc, "ocr_image", fake_ocr_image)
    rec = svc.ocr_receipt(conn, image)
    assert rec["ocr_text"].startswith("MERCADONA")
    assert rec["applied"] is False
    assert rec["parsed_json"] is None
    assert calls["path"] == str(image)
    assert svc.get_receipt(conn, rec["id"])["image_path"] == str(image)
    assert len(svc.list_receipts(conn)) == 1


def test_ocr_image_requires_tesseract(monkeypatch, tmp_path):
    image = tmp_path / "ticket.png"
    image.write_bytes(b"fake")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="tesseract"):
        svc.ocr_image(image)


@pytest.mark.skipif(shutil.which("tesseract") is None,
                    reason="tesseract no instalado en este host")
def test_ocr_real_tesseract_on_mock_receipt(conn, tmp_path):
    from tests.fixtures.mock_receipts import render_receipt
    image = render_receipt(tmp_path / "mock_mercadona.png", [
        ("MERCADONA", 0),
        ("TOMATE 2 kg 1.60", 0),
        ("ARROZ 1 kg 1.15", 0),
        ("TOTAL 4.35 EUR", 0),
    ])
    rec = svc.ocr_receipt(conn, image)
    text = rec["ocr_text"].upper()
    assert "MERCADONA" in text
    assert "ARROZ" in text
    assert "TOMATE" in text
