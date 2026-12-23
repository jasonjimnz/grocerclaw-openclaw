"""T23: extracción de recibos con structured output (json_schema) + fallback."""
from __future__ import annotations

import json
import urllib.error

import pytest

from grocerclaw.services import llm_extract as svc
from grocerclaw.services import receipts as rec_svc

OCR = ("MERCADONA\n15/12/2026\n"
       "TOMATE 2 kg 1.50 3.00\nPAN 1 ud 0.90 0.90\nTOTAL 3.90 EUR\n")

VALID = {
    "store": "MERCADONA",
    "date": "2026-12-15",
    "currency": "EUR",
    "total": 3.90,
    "items": [
        {"product": "tomate", "qty": 2, "unit": "kg", "price": 1.50, "category": "alimentacion"},
        {"product": "pan", "qty": 1, "unit": "ud", "price": 0.90, "category": "alimentacion"},
    ],
}


def _resp(content, finish="stop"):
    return {
        "id": "chatcmpl-test", "model": "nvidia/Qwen3.8-27B-NVFP4",
        "choices": [{"index": 0, "finish_reason": finish,
                     "message": {"role": "assistant",
                                 "content": content if isinstance(content, str) else json.dumps(content)}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20},
    }


def _transport_returning(resp, calls):
    def transport(url, payload, timeout):
        calls.append({"url": url, "payload": payload, "timeout": timeout})
        return resp
    return transport


# --- schema y validador ----------------------------------------------------

def test_schema_has_required_contract():
    props = svc.RECEIPT_SCHEMA["properties"]
    assert set(svc.RECEIPT_SCHEMA["required"]) == {"store", "date", "currency", "total", "items"}
    assert svc.RECEIPT_SCHEMA["additionalProperties"] is False
    item = props["items"]["items"]
    assert set(item["required"]) == {"product", "qty", "unit", "price", "category"}
    assert "size" in item["properties"]  # T34: size opcional (default 1)
    assert item["additionalProperties"] is False


def test_normalize_valid_and_dates():
    norm, errors = svc.normalize_extraction(VALID)
    assert errors == []
    assert norm["store"] == "MERCADONA" and norm["date"] == "2026-12-15"
    assert norm["currency"] == "EUR" and norm["total"] == 3.9
    assert norm["items"][0] == {"product": "tomate", "qty": 2.0, "unit": "kg",
                                "price": 1.5, "size": 1.0, "category": "alimentacion"}
    # fecha dd/mm/yyyy se normaliza a ISO; category vacía → alimentacion
    alt = dict(VALID, date="15/12/2026",
               items=[{"product": "x", "qty": 1, "unit": "ud", "price": 1, "category": ""}])
    norm2, errors2 = svc.normalize_extraction(alt)
    assert errors2 == [] and norm2["date"] == "2026-12-15"
    # T28: categoría vacía → None (receipt apply la autocompleta con categorize)
    assert norm2["items"][0]["category"] is None


@pytest.mark.parametrize("bad", [
    [],
    {"store": "X"},
    dict(VALID, extra="no"),
    dict(VALID, total="caro"),
    dict(VALID, total=-1),
    dict(VALID, currency=123),
    dict(VALID, date="no-es-fecha"),
    dict(VALID, items="no"),
    dict(VALID, items=[{"product": "x", "qty": 1, "unit": "ud", "price": 1}]),
    dict(VALID, items=[{"product": "x", "qty": 1, "unit": "ud", "price": 1,
                         "category": "a", "extra": 1}]),
    dict(VALID, items=[{"product": "", "qty": 1, "unit": "ud", "price": 1, "category": "a"}]),
    dict(VALID, items=[{"product": "x", "qty": 0, "unit": "ud", "price": 1, "category": "a"}]),
    dict(VALID, items=[{"product": "x", "qty": 1, "unit": "ud", "price": -2, "category": "a"}]),
])
def test_validate_rejects_invalid(bad):
    assert svc.validate_extraction(bad) != []


def test_validate_accepts_valid():
    assert svc.validate_extraction(VALID) == []


# --- payload ---------------------------------------------------------------

def test_build_payload_structured_output():
    payload = svc.build_request_payload(OCR, "nvidia/Qwen3.8-27B-NVFP4")
    assert payload["model"] == "nvidia/Qwen3.8-27B-NVFP4"
    assert payload["temperature"] == 0
    rf = payload["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["name"] == "receipt_extract"
    assert rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["schema"] == svc.RECEIPT_SCHEMA
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert "TOMATE 2 kg" in payload["messages"][1]["content"]


# --- extracción LLM --------------------------------------------------------

def test_extract_llm_happy_path(monkeypatch):
    calls = []
    transport = _transport_returning(_resp(VALID), calls)
    res = svc.extract_receipt_text(OCR, transport=transport)
    assert res["source"] == "llm_json_schema" and res["schema_valid"] is True
    assert res["errors"] == [] and res["fallback_reason"] is None
    assert res["model"] == svc.DEFAULT_MODEL
    assert res["extraction"]["total"] == 3.9
    assert len(res["extraction"]["items"]) == 2
    assert svc.validate_extraction(res["extraction"]) == []
    assert len(calls) == 1
    assert calls[0]["url"] == svc.DEFAULT_BASE_URL
    assert calls[0]["payload"]["response_format"]["type"] == "json_schema"
    assert isinstance(calls[0]["timeout"], int)


def test_extract_uses_env_overrides(monkeypatch):
    calls = []
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://127.0.0.1:9999/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "otro-modelo")
    res = svc.extract_receipt_text(OCR, transport=_transport_returning(_resp(VALID), calls))
    assert res["source"] == "llm_json_schema" and res["model"] == "otro-modelo"
    assert calls[0]["url"] == "http://127.0.0.1:9999/v1"
    assert calls[0]["payload"]["model"] == "otro-modelo"


def test_extract_explicit_overrides():
    calls = []
    res = svc.extract_receipt_text(
        OCR, base_url="http://x/v1", model="m1", timeout=5,
        transport=_transport_returning(_resp(VALID), calls))
    assert res["model"] == "m1"
    assert calls[0]["url"] == "http://x/v1" and calls[0]["timeout"] == 5


@pytest.mark.parametrize("resp", [
    _resp("{no-json"),
    _resp({"store": "X"}),                       # schema inválido
    _resp({"error": "boom"}),                    # sin choices
    _resp(None),                                 # sin content
    _resp(VALID, finish="length"),               # truncado
    {"choices": []},
    {"error": {"message": "unsupported response_format"}},
    "no-es-dict",
])
def test_extract_falls_back_on_bad_response(resp):
    calls = []
    res = svc.extract_receipt_text(OCR, transport=_transport_returning(resp, calls))
    assert res["source"] == "fallback_heuristic"
    assert res["schema_valid"] is True and res["errors"] == []
    assert res["fallback_reason"] and res["model"] is None
    ext = res["extraction"]
    assert svc.validate_extraction(ext) == []
    assert [i["product"] for i in ext["items"]] == ["TOMATE", "PAN"]
    assert ext["total"] == 3.9 and ext["date"] == "2026-12-15"
    assert ext["store"] == "MERCADONA" and ext["currency"] == "EUR"


def test_extract_falls_back_on_transport_exception():
    def transport(url, payload, timeout):
        raise urllib.error.URLError("connection refused")
    res = svc.extract_receipt_text(OCR, transport=transport)
    assert res["source"] == "fallback_heuristic"
    assert "URLError" in res["fallback_reason"]
    assert svc.validate_extraction(res["extraction"]) == []


def test_extract_no_llm_skips_transport():
    def transport(*a, **k):
        raise AssertionError("no debería llamarse")
    res = svc.extract_receipt_text(OCR, transport=transport, use_llm=False)
    assert res["source"] == "fallback_heuristic" and res["schema_valid"] is True
    assert len(res["extraction"]["items"]) == 2


def test_extract_env_disables_structured(monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_STRUCTURED", "0")
    def transport(*a, **k):
        raise AssertionError("no debería llamarse")
    res = svc.extract_receipt_text(OCR, transport=transport)
    assert res["source"] == "fallback_heuristic"


def test_extract_empty_ocr_raises():
    with pytest.raises(ValueError):
        svc.extract_receipt_text("   ")


# --- heurístico sobre recibo real-like -------------------------------------

def test_heuristic_thousands_commas_and_skip_totals():
    ocr = ("Compra en CL GONZALO CHACON 87\n29/11/2026 12:02\n"
           "FINGERS POLLO ALPUNT 1ud 3,19 € 3,19€ B\n"
           "COCA COLA 1 ud 4,59 € 459€ C\n"
           "Total sin promociones 8,00 €\nTotal a pagar 8,00 €\n")
    res = svc.extract_receipt_text(ocr, use_llm=False)
    ext = res["extraction"]
    assert svc.validate_extraction(ext) == []
    assert [i["product"] for i in ext["items"]] == ["FINGERS POLLO ALPUNT", "COCA COLA"]
    assert ext["items"][0]["price"] == 3.19 and ext["items"][0]["qty"] == 1.0
    assert ext["items"][0]["unit"] == "ud" and ext["items"][0]["category"] is None
    assert ext["total"] == 8.0 and ext["date"] == "2026-11-29"


# --- integración con T19 (itemización + --total) ---------------------------

def test_extraction_feeds_itemized_apply_with_total(conn):
    ocr = "DIA\n13/12/2026\nTOMATE 2 kg 1.60 3.20\nPRINGLES 1 ud 1.99 1.99\nTOTAL 4.19 EUR\n"
    extraction = {
        "store": "Dia", "date": "2026-12-13", "currency": "EUR", "total": 4.19,
        "items": [
            {"product": "tomate", "qty": 2, "unit": "kg", "price": 1.6, "category": "alimentacion"},
            {"product": "pringles", "qty": 1, "unit": "ud", "price": 1.99, "category": "ocio"},
        ],
    }
    res = svc.extract_receipt_text(
        ocr, transport=_transport_returning(_resp(extraction), []))
    ext = res["extraction"]
    with conn:
        cur = conn.execute("INSERT INTO receipts(image_path, ocr_text) VALUES (?, ?)",
                           ("/tmp/dia.png", ocr))
        rid = int(cur.lastrowid)
    applied = rec_svc.apply_receipt(
        conn, rid, ext["items"], store=ext["store"], total=ext["total"],
        categories=[i["category"] for i in ext["items"]])
    assert res["source"] == "llm_json_schema"
    assert applied["itemized"] is True and applied["expenses_count"] == 2
    assert applied["total"] == 4.19
    assert round(sum(e["amount"] for e in applied["expenses"]), 2) == 4.19
    # T19: reconciliación proporcional + aviso >2 % (líneas 5,19 vs total 4,19)
    assert applied["reconciliation"]["method"] == "proportional"
    assert applied["reconciliation"]["warning"] is True
    assert [e["category"] for e in applied["expenses"]] == ["alimentacion", "ocio"]


# --- F6 (2026-12-23): extracción directo de imagen (vision-first) -----------

def _tiny_png(tmp_path):
    from PIL import Image
    p = tmp_path / "ticket.png"
    Image.new("RGB", (60, 80), "white").save(p)
    return p


def test_vision_payload_is_image_and_json_schema(tmp_path):
    p = _tiny_png(tmp_path)
    payload = svc.build_vision_request_payload(p, "nvidia/Qwen3.8-VL-8B")
    assert payload["model"] == "nvidia/Qwen3.8-VL-8B"
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert payload["response_format"]["type"] == "json_schema"
    content = payload["messages"][1]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "category" in content[0]["text"]  # prompt receta con categorías


def test_vision_text_payload_no_response_format(tmp_path):
    """fallback visión: misma foto + instrucción JSON-en-texto (sin response_format)."""
    p = _tiny_png(tmp_path)
    payload = svc.build_vision_text_request_payload(p, "nvidia/Qwen3.8-VL-8B")
    assert "response_format" not in payload
    content = payload["messages"][1]["content"]
    assert isinstance(content, list) and len(content) == 2
    assert content[1]["type"] == "image_url"
    assert "Return ONLY valid JSON" in content[0]["text"]


def test_extract_receipt_image_vision_path(tmp_path):
    p = _tiny_png(tmp_path)
    calls = []
    res = svc.extract_receipt_image(
        p, base_url="http://127.0.0.1:9999/v1", model="qwen-vl-test",
        transport=_transport_returning(_resp(VALID), calls))
    assert res["source"] == "llm_vision_json_schema"
    assert res["extraction_path"] == "vision_llm"
    assert res["extraction"]["total"] == 3.90 and len(res["extraction"]["items"]) == 2
    # el primer payload debe llevar la imagen
    first = calls[0]["payload"]
    assert first["messages"][1]["content"][1]["type"] == "image_url"


def test_extract_receipt_image_falls_back_to_json_text(tmp_path):
    p = _tiny_png(tmp_path)
    calls = []

    def transport(url, payload, timeout):
        calls.append(payload)
        if payload.get("response_format", {}).get("type") == "json_schema":
            return _resp(json.dumps({"wrong": True}))
        return _resp(VALID)

    res = svc.extract_receipt_image(
        p, base_url="http://127.0.0.1:9999/v1", model="qwen-vl-test",
        transport=transport, text_fallback=True)
    assert res["source"] == "llm_vision_json_text"
    assert res["extraction_path"] == "vision_llm"
    assert len(calls) == 2
    # el segundo intento va por el camino visión-sin-response_format
    assert "response_format" not in calls[1]
    assert "Return ONLY valid JSON" in calls[1]["messages"][1]["content"][0]["text"]


def test_extract_receipt_image_missing_file_raises(tmp_path):
    with pytest.raises(ValueError, match="no existe|no encontrada"):
        svc.extract_receipt_image(tmp_path / "nope.png")


def test_extract_receipt_image_api_failure_raises_no_heuristic(tmp_path):
    """sin OCR no hay heurístico: la API falla → ValueError (el llamador cae a OCR)."""
    p = _tiny_png(tmp_path)
    def transport(url, payload, timeout):
        raise RuntimeError("boom")
    with pytest.raises(ValueError, match="extracción visión falló"):
        svc.extract_receipt_image(
            p, base_url="http://127.0.0.1:9999/v1", model="qwen-vl-test",
            transport=transport)
