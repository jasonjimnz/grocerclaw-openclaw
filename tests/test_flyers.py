"""T54 (ola 7): folletos — foto/PDF/manual, promos en plan, no-verificado."""
from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path

import pytest

from grocerclaw.services import cart as cart_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import flyers as svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import llm_extract as llm_svc
from grocerclaw.services import stores as store_svc
from grocerclaw.services import suggest as suggest_svc

NOTE = "promo de folleto — disponibilidad no verificada en tienda"


# --- helper PDF mínimo (sin reportlab) ------------------------------------

def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _make_pdf(pages_lines: list[list[str]]) -> bytes:
    n = len(pages_lines)
    font_id = 3 + 2 * n
    page_ids = [3 + 2 * i for i in range(n)]
    content_ids = [4 + 2 * i for i in range(n)]
    objs: dict[int, bytes] = {}
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs[2] = f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode()
    for i, lines in enumerate(pages_lines):
        pid, cid = page_ids[i], content_ids[i]
        objs[pid] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/Contents {cid} 0 R >>").encode()
        ops = ["BT", "/F1 16 Tf", "50 740 Td", "18 TL"]
        ops += [f"({_pdf_escape(line)}) Tj T*" for line in lines]
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1", errors="replace")
        objs[cid] = f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
    objs[font_id] = (b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                     b"/Encoding /WinAnsiEncoding >>")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for oid in sorted(objs):
        offsets[oid] = len(out)
        out += f"{oid} 0 obj\n".encode() + objs[oid] + b"\nendobj\n"
    xref = len(out)
    size = max(objs) + 1
    out += f"xref\n0 {size}\n".encode() + b"0000000000 65535 f \n"
    for oid in range(1, size):
        out += f"{offsets.get(oid, 0):010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n"
            "%%EOF\n").encode()
    return bytes(out)


def _mock_llm(payload: dict, usage=None):
    resp = {"choices": [{"finish_reason": "stop",
                         "message": {"content": json.dumps(payload)}}]}
    if usage is not None:
        resp["usage"] = usage
    return lambda url, body, timeout: resp


def _manual(conn, *entries, store="Mercadona", valid_until="2026-12-24",
            on="2026-12-17", title="Folleto test"):
    return svc.add_flyer(conn, manual=True, manual_products=list(entries),
                         store=store, title=title, valid_until=valid_until,
                         on=on)


# --- esquema / migración ---------------------------------------------------

def test_schema_flyers_tables_and_idempotent(conn):
    tabs = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"flyers", "flyer_products"} <= tabs
    fcols = [r[1] for r in conn.execute("PRAGMA table_info(flyers)")]
    pcols = [r[1] for r in conn.execute("PRAGMA table_info(flyer_products)")]
    for c in ("id", "store", "source_type", "title", "added_at", "valid_from",
              "valid_until", "status"):
        assert c in fcols
    for c in ("id", "flyer_id", "product", "unit", "promo_price",
              "regular_price", "quantity_limit", "notes",
              "verified_in_store", "used_at"):
        assert c in pcols
    # idempotente: reabrir no rompe ni duplica
    from grocerclaw import db as db_mod
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    db_mod.init_db(db_path=path)
    db_mod.init_db(db_path=path)
    assert conn.execute("SELECT COUNT(*) FROM flyers").fetchone()[0] == 0


# --- manual + list/show + nota --------------------------------------------

def test_manual_add_products_rejected_note_and_action_log(conn):
    res = _manual(conn, "leche 1l:0.89", "pan:0.65", "malo:abc", "cero:0")
    fly = res["flyer"]
    assert fly["store"] == "Mercadona" and fly["title"] == "Folleto test"
    assert fly["source_type"] == "manual" and fly["status"] == "active"
    assert fly["valid_until"] == "2026-12-24" and fly["source_ref"] is None
    assert fly["availability_note"] == NOTE
    assert res["availability_note"] == NOTE
    prods = res["products"]
    assert [p["product"] for p in prods] == ["leche 1l", "pan"]
    assert prods[0]["unit"] == "l" and prods[0]["promo_price"] == 0.89
    assert prods[1]["unit"] == "ud" and prods[1]["promo_price"] == 0.65
    for p in prods:
        assert p["availability_note"] == NOTE and p["verified_in_store"] is False
        assert p["used_at"] is None
    assert res["rejected_count"] == 2 and len(res["rejected"]) == 2
    assert all(r["reason"] == "invalid_price" for r in res["rejected"])
    assert res["extraction"]["route"] == "manual"
    assert res["extraction"]["source"] == "manual" and res["extraction"]["model"] is None
    assert res["extraction"]["action_log_id"]
    # action_log flyer_add con snapshot
    from grocerclaw.services import actions as actions_svc
    log = actions_svc.latest(conn, "flyer_add")
    assert log and log["payload"]["flyer"]["id"] == fly["id"]
    assert len(log["payload"]["products"]) == 2
    # show/list llevan la nota SIEMPRE
    shown = svc.show_flyer(conn, fly["id"], on="2026-12-17")
    assert shown["availability_note"] == NOTE
    assert shown["flyer"]["availability_note"] == NOTE
    assert len(shown["products"]) == 2
    assert all(p["promo_price"] > 0 and p["availability_note"] == NOTE
               for p in shown["products"])
    listed = svc.list_flyers(conn, on="2026-12-17")
    assert listed["count"] == 1 and listed["availability_note"] == NOTE
    entry = listed["flyers"][0]
    assert entry["status"] == "active" and entry["availability_note"] == NOTE
    assert entry["active_promos_count"] == 2
    assert all(p["availability_note"] == NOTE for p in entry["active_promos"])


def test_manual_dates_store_title_defaults(conn):
    res = svc.add_flyer(conn, manual=True, manual_products=["tomate:1.20"],
                        on="2026-12-17")
    fly = res["flyer"]
    assert fly["store"] == "desconocida"
    assert fly["title"] == "Folleto desconocida"
    assert fly["valid_from"] is None and fly["valid_until"] == "2026-12-24"
    assert res["products"][0]["unit"] == "ud"
    res2 = svc.add_flyer(conn, manual=True, manual_products=["tomate:1.20"],
                         store="Lidl", title="Lidl semana",
                         valid_from="2026-12-18", valid_until="2026-12-25",
                         on="2026-12-17")
    assert res2["flyer"]["store"] == "Lidl" and res2["flyer"]["title"] == "Lidl semana"
    assert res2["flyer"]["valid_from"] == "2026-12-18"
    with pytest.raises(ValueError, match="al menos un"):
        svc.add_flyer(conn, manual=True, manual_products=["malo"], on="2026-12-17")
    with pytest.raises(ValueError, match="Fecha inválida"):
        svc.add_flyer(conn, manual=True, manual_products=["pan:0.65"],
                      valid_until="no-fecha")


# --- LLM: visión y OCR -----------------------------------------------------

def test_image_vision_route_sends_data_url(conn, tmp_path):
    img = tmp_path / "foto.png"
    img.write_bytes(b"PNGDATA123")
    captured = {}

    def transport(url, payload, timeout):
        captured["url"] = url
        captured["payload"] = payload
        return _mock_llm({
            "flyer": {"title": "Folleto Mercadona", "store": "Mercadona",
                      "valid_from": "2026-12-18", "valid_until": "2026-12-24"},
            "products": [
                {"product": "Leche 1 Ud", "unit": "ud", "promo_price": 0.79,
                 "regular_price": 0.95, "quantity_limit": "max 2", "notes": "oferta"},
                {"product": "Pan", "promo_price": "0,65"},
                {"product": "Malo", "promo_price": "no-num"},
            ],
        })(url, payload, timeout)

    res = svc.add_flyer(
        conn, source_path=img, transport=transport,
        vision_check=lambda base, model: {"supported": True},
        ocr_fn=lambda p: (_ for _ in ()).throw(AssertionError("no OCR en vision")),
        on="2026-12-17")
    assert res["extraction"]["route"] == "vision"
    assert res["flyer"]["source_type"] == "photo"
    assert res["flyer"]["source_ref"] is None
    assert res["flyer"]["store"] == "Mercadona"
    assert res["flyer"]["title"] == "Folleto Mercadona"
    assert res["flyer"]["valid_from"] == "2026-12-18"
    assert res["flyer"]["valid_until"] == "2026-12-24"
    prods = res["products"]
    assert [p["product"] for p in prods] == ["Leche 1 Ud", "Pan"]
    assert prods[0]["regular_price"] == 0.95 and prods[0]["quantity_limit"] == "max 2"
    assert prods[0]["notes"] == "oferta" and prods[0]["unit"] == "ud"
    assert prods[1]["promo_price"] == 0.65 and prods[1]["unit"] == "ud"
    assert res["rejected_count"] == 1
    # payload visión: content list con text + image_url data URL base64
    msgs = captured["payload"]["messages"]
    user_content = msgs[1]["content"]
    assert isinstance(user_content, list)
    assert user_content[0]["type"] == "text"
    image_part = next(p for p in user_content if p["type"] == "image_url")
    url = image_part["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == b"PNGDATA123"
    assert "<sql>" not in json.dumps(msgs)  # contrato es JSON del folleto
    assert '"products"' in msgs[0]["content"]
    assert res["flyer"]["availability_note"] == NOTE


def test_image_ocr_route_fixed_text_and_store_detection(conn, tmp_path):
    store_svc.create_store(conn, "Mercadona")
    img = tmp_path / "foto.jpg"
    img.write_bytes(b"JPGDATA")
    ocr_text = ("MERCADONA\nFOLLETO 18-24 DIC\n"
                "LECHE 1 UD 0.79\nPAN 1 UD 0.65\nTOMATE 1 KG 1.20\n")
    captured = {}

    def transport(url, payload, timeout):
        captured["payload"] = payload
        return _mock_llm({
            "flyer": {"title": "Ofertas", "store": None,
                      "valid_from": None, "valid_until": None},
            "products": [
                {"product": "LECHE 1 UD", "unit": "ud", "promo_price": 0.79},
                {"product": "PAN", "unit": "ud", "promo_price": 0.65},
                {"product": "TOMATE", "unit": "kg", "promo_price": 1.20},
            ],
        })(url, payload, timeout)

    res = svc.add_flyer(
        conn, source_path=img, transport=transport,
        vision_check=lambda b, m: {"supported": False},
        ocr_fn=lambda p: ocr_text, on="2026-12-17")
    assert res["extraction"]["route"] == "ocr_tesseract"
    assert res["flyer"]["source_type"] == "photo"
    # tienda detectada del texto OCR (LLM no trajo store)
    assert res["flyer"]["store"] == "Mercadona"
    assert res["flyer"]["valid_until"] == "2026-12-24"  # fallback +7 días
    assert res["extraction"]["ocr_chars"] == len(ocr_text)
    msgs = captured["payload"]["messages"]
    user = msgs[1]["content"]
    assert isinstance(user, str) and ocr_text in user
    assert '"products"' in msgs[0]["content"]
    assert res["flyer"]["availability_note"] == NOTE
    assert all(p["availability_note"] == NOTE for p in res["products"])


def test_explicit_store_valid_until_override_llm(conn, tmp_path):
    img = tmp_path / "foto.png"
    img.write_bytes(b"x")
    transport = _mock_llm({
        "flyer": {"title": "X", "store": "Lidl", "valid_from": "2026-12-01",
                  "valid_until": "2026-12-02"},
        "products": [{"product": "pan", "promo_price": 0.5}],
    })
    res = svc.add_flyer(conn, source_path=img, transport=transport,
                        vision_check=False, ocr_fn=lambda p: "texto",
                        store="Alcampo", valid_until="2026-12-31",
                        title="Mi folleto", on="2026-12-17")
    assert res["flyer"]["store"] == "Alcampo"
    assert res["flyer"]["valid_until"] == "2026-12-31"
    assert res["flyer"]["title"] == "Mi folleto"
    assert res["flyer"]["valid_from"] == "2026-12-01"


# --- LLM: PDF --------------------------------------------------------------

@pytest.mark.skipif(not shutil.which("pdftotext"), reason="sin pdftotext")
def test_pdf_extract_text_pages_cap_and_add_pdf(conn, tmp_path):
    pdf = tmp_path / "lidl.pdf"
    pages = [[f"PAGINA {i}", f"PRODUCTO {i} 1 UD {i}.00"] for i in range(1, 8)]
    pdf.write_bytes(_make_pdf(pages))
    extracted = svc.pdf_extract_text(pdf, max_pages=5)
    assert extracted["pages_total"] == 7
    assert extracted["pages_processed"] == 5
    assert "PAGINA 1" in extracted["text"] and "PAGINA 5" in extracted["text"]
    assert "PAGINA 6" not in extracted["text"]
    # add_flyer PDF: ruta pdf_text + LLM texto
    pdf2 = tmp_path / "lidl2.pdf"
    pdf2.write_bytes(_make_pdf([[
        "LIDL", "FOLLETO 18/12/2026 - 24/12/2026",
        "ARROZ 1 UD 1.05", "PASTA 1 UD 0.99", "HUEVOS 6 UDS 1.75",
    ]]))
    captured = {}

    def transport(url, payload, timeout):
        captured["payload"] = payload
        return _mock_llm({
            "flyer": {"title": "Lidl semanal", "store": None,
                      "valid_until": "2026-12-24"},
            "products": [
                {"product": "ARROZ 1 UD", "unit": "ud", "promo_price": 1.05},
                {"product": "PASTA 1 UD", "unit": "ud", "promo_price": 0.99},
            ],
        })(url, payload, timeout)

    res = svc.add_flyer(conn, source_path=pdf2, transport=transport,
                        on="2026-12-17")
    assert res["extraction"]["route"] == "pdf_text"
    assert res["flyer"]["source_type"] == "pdf"
    assert res["flyer"]["valid_until"] == "2026-12-24"
    assert res["extraction"]["pages"]["pages_processed"] == 1
    assert res["extraction"]["pages"]["pages_total"] == 1
    assert [p["product"] for p in res["products"]] == ["ARROZ 1 UD", "PASTA 1 UD"]
    user = captured["payload"]["messages"][1]["content"]
    assert "ARROZ 1 UD 1.05" in user and '"products"' in captured["payload"]["messages"][0]["content"]
    assert res["flyer"]["availability_note"] == NOTE


def test_pdf_missing_pdftotext_error(conn, tmp_path, monkeypatch):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(_make_pdf([["X"]]))
    real_which = shutil.which
    monkeypatch.setattr(svc.shutil, "which",
                        lambda name: None if name == "pdftotext" else real_which(name))
    with pytest.raises(RuntimeError, match="poppler-utils"):
        svc.pdf_extract_text(pdf)
    with pytest.raises(RuntimeError, match="pdftotext"):
        svc.add_flyer(conn, source_path=pdf, on="2026-12-17")


# --- LLM usage → action_log T53 -------------------------------------------

def test_flyer_add_records_llm_tokens_and_cost(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_IN_PER_1M", "1")
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_OUT_PER_1M", "2")
    img = tmp_path / "f.png"
    img.write_bytes(b"x")
    transport = _mock_llm(
        {"flyer": {"store": "Mercadona"},
         "products": [{"product": "pan", "promo_price": 0.65}]},
        usage={"prompt_tokens": 1000, "completion_tokens": 500})
    res = svc.add_flyer(conn, source_path=img, transport=transport,
                        vision_check=False, ocr_fn=lambda p: "PAN 0.65",
                        on="2026-12-17")
    ext = res["extraction"]
    assert ext["tokens_in"] == 1000 and ext["tokens_out"] == 500
    assert ext["cost_usd"] == 0.002
    row = conn.execute(
        "SELECT kind, tokens_in, tokens_out, cost_usd FROM action_log "
        "WHERE id = ?", (ext["action_log_id"],)).fetchone()
    assert tuple(row) == ("flyer_add", 1000, 500, 0.002)


# --- integración suggest plan + digest ------------------------------------

def _plan_setup(conn):
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-18")
    store_svc.set_price(conn, "Mercadona", "leche", 0.95, unit="ud")


def test_plan_flyer_deal_cheaper_and_note(conn):
    _plan_setup(conn)
    f = _manual(conn, "leche:0.79")
    plan = suggest_svc.smart_plan(conn, on="2026-12-17")
    it = next(i for i in plan["items"] if i["product"] == "leche")
    deal = it["flyer_deal"]
    assert deal["flyer_title"] == "Folleto test"
    assert deal["store"] == "Mercadona"
    assert deal["promo_price"] == 0.79
    assert deal["regular_price"] is None
    assert deal["note"] == NOTE and deal["availability_note"] == NOTE
    assert it["price_source"] == "flyer"
    assert it["est_price"] == 0.79 and it["est_store"] == "Mercadona"
    assert it["total_est"] == 1.58
    assert plan["flyer_deals_count"] == 1 and plan["flyer_note"] == NOTE
    assert plan["availability_note"] == NOTE
    # promo más cara que el mejor precio → NO flyer_deal
    conn.execute("DELETE FROM flyer_products")
    conn.execute("DELETE FROM flyers")
    conn.commit()
    _manual(conn, "leche:1.10")
    plan2 = suggest_svc.smart_plan(conn, on="2026-12-17")
    it2 = plan2["items"][0]
    assert "flyer_deal" not in it2 and "price_source" not in it2
    assert it2["est_price"] == 0.95
    assert "flyer_note" not in plan2


def test_plan_flyer_deal_unpriced_expired_used_and_normalized(conn):
    # sin precio actual → promo válida; producto normalizado ("Leche 1 L" vs leche)
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-18")
    _manual(conn, "leche:0.79", valid_until="2026-12-20")
    plan = suggest_svc.smart_plan(conn, on="2026-12-17")
    it = plan["items"][0]
    assert it["flyer_deal"]["promo_price"] == 0.79
    assert it["price_source"] == "flyer"
    # vencida → no deal y status expired en list
    conn.execute("DELETE FROM flyer_products")
    conn.execute("DELETE FROM flyers")
    conn.commit()
    f_exp = _manual(conn, "leche:0.50", valid_until="2026-12-16", on="2026-12-17")
    plan_exp = suggest_svc.smart_plan(conn, on="2026-12-17")
    assert "flyer_deal" not in plan_exp["items"][0]
    listed = svc.list_flyers(conn, on="2026-12-17")
    assert next(f for f in listed["flyers"] if f["id"] == f_exp["flyer"]["id"])["status"] == "expired"
    # usada → no deal
    conn.execute("DELETE FROM flyer_products")
    conn.execute("DELETE FROM flyers")
    conn.commit()
    f_use = _manual(conn, "leche:0.50", valid_until="2026-12-20")
    svc.use_flyer(conn, f_use["flyer"]["id"], "leche", on="2026-12-17")
    plan_used = suggest_svc.smart_plan(conn, on="2026-12-17")
    assert "flyer_deal" not in plan_used["items"][0]
    # sin precio actual (arroz) → deal con promo
    conn.execute("DELETE FROM flyer_products")
    conn.execute("DELETE FROM flyers")
    conn.commit()
    inv_svc.set_quantity(conn, "arroz", 1, unit="ud", expires_on="2026-12-18")
    _manual(conn, "arroz:1.05", valid_until="2026-12-20")
    plan2 = suggest_svc.smart_plan(conn, on="2026-12-17")
    arid = next(i for i in plan2["items"] if i["product"] == "arroz")
    assert arid["flyer_deal"]["promo_price"] == 1.05
    assert arid["price_source"] == "flyer" and arid["why"] is None
    # nombre con unidad al final y acentos: "Leche 1 L" coincide con "leche"
    conn.execute("DELETE FROM flyer_products")
    conn.execute("DELETE FROM flyers")
    conn.commit()
    _manual(conn, "Leche 1 L:0.70", valid_until="2026-12-20")
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-18")
    plan3 = suggest_svc.smart_plan(conn, on="2026-12-17")
    it3 = next(i for i in plan3["items"] if i["product"] == "leche")
    assert it3["flyer_deal"]["promo_price"] == 0.70


def test_plan_chooses_cheapest_flyer_deal(conn):
    _plan_setup(conn)
    _manual(conn, "leche:0.85", store="Lidl", title="Lidl")
    _manual(conn, "leche:0.75", store="Alcampo", title="Alcampo")
    it = suggest_svc.smart_plan(conn, on="2026-12-17")["items"][0]
    assert it["flyer_deal"]["store"] == "Alcampo"
    assert it["flyer_deal"]["promo_price"] == 0.75


def test_digest_flyer_promos_top3_and_note(conn):
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-18")
    store_svc.set_price(conn, "Mercadona", "leche", 0.95, unit="ud")
    _manual(conn, "leche:0.79", "pan:0.65", "aceite:4.99", "yogur:1.49",
            "gel:1.99", valid_until="2026-12-24")
    dg = digest_svc.morning(conn, on="2026-12-17")
    assert "flyer_promos" in dg["sections"]
    fp = dg["flyer_promos"]
    assert fp["count"] == 5 and fp["top"] == 3 and len(fp["items"]) == 3
    # top 3 por precio ascendente: pan 0.65, leche 0.79, yogur 1.49
    assert [i["product"] for i in fp["items"]] == ["pan", "leche", "yogur"]
    assert fp["note"] == NOTE
    assert all(i["availability_note"] == NOTE and i["note"] == NOTE
               for i in fp["items"])
    line = next(l for l in dg["text"].splitlines() if l.startswith("🏷️ Folleto"))
    assert NOTE in line and len(line) < 300
    assert all(len(l) < 300 for l in dg["text"].splitlines())
    # sin folletos no hay sección
    conn.execute("DELETE FROM flyer_products")
    conn.execute("DELETE FROM flyers")
    conn.commit()
    dg2 = digest_svc.morning(conn, on="2026-12-17")
    assert "flyer_promos" not in dg2["sections"]


def test_digest_smart_plan_line_includes_note_with_deal(conn):
    for name in ("leche", "pan", "arroz"):
        inv_svc.set_quantity(conn, name, 1, unit="ud", expires_on="2026-12-18")
        store_svc.set_price(conn, "Mercadona", name, 1.0, unit="ud")
    _manual(conn, "leche:0.79", store="Mercadona", valid_until="2026-12-20")
    dg = digest_svc.morning(conn, on="2026-12-17")
    assert "smart_plan" in dg["sections"]
    assert dg["smart_plan"]["flyer_deals_count"] == 1
    assert dg["smart_plan"]["flyer_note"] == NOTE
    line = next(l for l in dg["text"].splitlines()
                if l.startswith("🛒 Semana de compra"))
    assert NOTE in line and len(line) < 300


# --- flyer use idempotente / carrito -------------------------------------

def test_flyer_use_idempotent_and_add_to_cart(conn):
    f = _manual(conn, "leche:0.79", "pan:0.65", valid_until="2026-12-24")
    fid = f["flyer"]["id"]
    u1 = svc.use_flyer(conn, fid, "leche", on="2026-12-17")
    assert u1["verified_in_store"] is True and u1["used_at"]
    assert u1["already_used"] is False and u1["added_to_cart"] is False
    assert u1["availability_note"] == NOTE and u1["note"] == NOTE
    used_at = u1["used_at"]
    u2 = svc.use_flyer(conn, fid, "LECHE 1 L", on="2026-12-17")
    assert u2["already_used"] is True and u2["used_at"] == used_at
    assert u2["added_to_cart"] is False
    # --add-to-cart en otro producto: añade a la cesta al precio promo
    u3 = svc.use_flyer(conn, fid, "pan", add_to_cart=True, qty=2, on="2026-12-17")
    assert u3["added_to_cart"] is True and u3["cart_item"]["product"] == "pan"
    assert u3["cart_item"]["quantity"] == 2.0 and u3["cart_item"]["price"] == 0.65
    assert u3["cart_item"]["store"] == "Mercadona"
    assert u3["cart_item"]["purpose"] == "folleto"
    assert u3["flyer"]["status"] == "used"  # todos los productos usados
    # idempotente: segunda llamada con add-to-cart NO duplica carrito
    u4 = svc.use_flyer(conn, fid, "pan", add_to_cart=True, on="2026-12-17")
    assert u4["already_used"] is True and u4["added_to_cart"] is False
    cart = cart_svc.list_items(conn)
    assert len(cart) == 1 and cart[0]["quantity"] == 2.0
    listed = svc.list_flyers(conn, on="2026-12-17")
    assert listed["flyers"][0]["status"] == "used"
    assert listed["flyers"][0]["active_promos_count"] == 0
    assert svc.active_deals(conn, on="2026-12-17") == []
    with pytest.raises(ValueError, match="no encontrado"):
        svc.use_flyer(conn, fid, "huevos")
    with pytest.raises(ValueError, match="Folleto no encontrado"):
        svc.use_flyer(conn, 999, "pan")


# --- remove reversible -----------------------------------------------------

def test_remove_and_restore_reversible(conn):
    f = _manual(conn, "leche:0.79", "pan:0.65", valid_until="2026-12-24")
    fid = f["flyer"]["id"]
    svc.use_flyer(conn, fid, "leche", on="2026-12-17")
    before_flyer = svc.show_flyer(conn, fid, on="2026-12-17")
    rm = svc.remove_flyer(conn, fid)
    assert rm["removed"] is True and rm["action_log_id"]
    assert rm["availability_note"] == NOTE
    assert conn.execute("SELECT COUNT(*) FROM flyers").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM flyer_products").fetchone()[0] == 0
    with pytest.raises(ValueError, match="Folleto no encontrado"):
        svc.show_flyer(conn, fid)
    restored = svc.restore_flyer(conn, fid, on="2026-12-17")
    assert restored["flyer"]["id"] == fid
    assert restored["flyer"]["status"] == before_flyer["flyer"]["status"]
    assert [(p["product"], p["verified_in_store"], p["used_at"])
            for p in restored["products"]] == [
        (p["product"], p["verified_in_store"], p["used_at"])
        for p in before_flyer["products"]]
    assert restored["availability_note"] == NOTE
    from grocerclaw.services import actions as actions_svc
    assert actions_svc.latest(conn, "flyer_restore") is not None
    with pytest.raises(ValueError, match="No hay folleto eliminado"):
        svc.restore_flyer(conn, fid)
    with pytest.raises(ValueError, match="Folleto no encontrado"):
        svc.remove_flyer(conn, 999)


# --- CLI -------------------------------------------------------------------

def test_cli_flyer_manual_list_show_use_remove_undo(cli, conn):
    code, out = cli("flyer", "add", "--manual", "--store", "Mercadona",
                    "--title", "CLI flyer", "--valid-until", "2026-12-24",
                    "--p", "leche:0.79", "--p", "pan:0.65", "--p", "malo:abc")
    assert code == 0
    fid = out["flyer"]["id"]
    assert out["availability_note"] == NOTE
    assert out["rejected_count"] == 1
    assert [p["product"] for p in out["products"]] == ["leche", "pan"]
    code, lst = cli("flyer", "list", "--on", "2026-12-17")
    assert code == 0 and lst["count"] == 1
    assert lst["flyers"][0]["availability_note"] == NOTE
    code, shown = cli("flyer", "show", fid, "--on", "2026-12-17")
    assert code == 0 and len(shown["products"]) == 2
    assert shown["availability_note"] == NOTE
    code, used = cli("flyer", "use", fid, "--product", "leche",
                     "--on", "2026-12-17")
    assert code == 0 and used["verified_in_store"] is True
    assert used["already_used"] is False and used["availability_note"] == NOTE
    code, used2 = cli("flyer", "use", fid, "--product", "leche",
                      "--on", "2026-12-17")
    assert code == 0 and used2["already_used"] is True
    code, rm = cli("flyer", "remove", fid)
    assert code == 0 and rm["removed"] is True
    code, err = cli("flyer", "show", fid)
    assert code == 1 and "no encontrado" in err["error"]
    code, und = cli("flyer", "remove", fid, "--undo")
    assert code == 0 and und["flyer"]["id"] == fid
    code, shown2 = cli("flyer", "show", fid, "--on", "2026-12-17")
    assert code == 0 and shown2["products"][0]["verified_in_store"] is True
    code, bad = cli("flyer", "add", "--manual", "--store", "X", "--p", "malo")
    assert code == 1 and "al menos un" in bad["error"]


def test_cli_flyer_add_image_uses_ocr_and_llm(monkeypatch, cli, conn,
                                             tmp_path):
    img = tmp_path / "f.png"
    img.write_bytes(b"PNG")
    monkeypatch.setattr(svc, "model_vision_info",
                        lambda base, model, timeout=5, api_key=None:
                        {"supported": False, "model_found": True,
                         "supports_vision": False, "error": None})
    monkeypatch.setattr(svc, "_default_ocr_image",
                        lambda path, lang="spa+eng":
                        "MERCADONA\nLECHE 1 UD 0.79\nPAN 1 UD 0.65\n")
    payload = {"flyer": {"title": "Foto", "store": None,
                         "valid_from": None, "valid_until": "2026-12-24"},
               "products": [
                   {"product": "LECHE 1 UD", "unit": "ud", "promo_price": 0.79},
                   {"product": "PAN 1 UD", "unit": "ud", "promo_price": 0.65}]}
    monkeypatch.setattr(
        llm_svc, "_post_json",
        lambda url, p, t: {"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps(payload)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50}})
    code, out = cli("flyer", "add", str(img))
    assert code == 0
    assert out["extraction"]["route"] == "ocr_tesseract"
    assert out["flyer"]["source_type"] == "photo"
    assert [p["product"] for p in out["products"]] == ["LECHE 1 UD", "PAN 1 UD"]
    assert out["extraction"]["tokens_in"] == 100
    assert out["availability_note"] == NOTE


def test_skill_flyers_documentation():
    txt = (Path(__file__).resolve().parents[1] / "skills" / "flyers"
           / "SKILL.md").read_text(encoding="utf-8")
    assert "promo de folleto — disponibilidad no verificada en tienda" in txt
    assert "flyer add" in txt and "flyer use" in txt and "flyer remove" in txt
    assert "--add-to-cart" in txt and "confirm" in txt.lower()
