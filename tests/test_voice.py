"""T59 (ola 8): nota de voz → transcripción → compra (ASR pluggable)."""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import pytest

from grocerclaw.services import actions as actions_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import inventory as inv_svc
from grocerclaw.services import receipts as rec_svc
from grocerclaw.services import stores as store_svc
from grocerclaw.services import voice as svc

PHRASE = ("he comprado dos kilos de tomate en Alcampo por cuatro euros y la "
          "leche, doce euros con cincuenta en total")

EXTRACTION = {
    "store": "Alcampo",
    "date": "2026-12-15",
    "total": 12.50,
    "items": [
        {"product": "tomate", "qty": 2, "unit": "kg", "price": 2.0},
        {"product": "leche", "qty": 1, "unit": "l", "price": None},
    ],
}


def _snapshot(conn):
    tabs = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tabs}


def _text_transport(extraction=None, usage=None, captured=None):
    data = EXTRACTION if extraction is None else extraction

    def transport(url, payload, timeout):
        if captured is not None:
            captured.append({"url": url, "payload": payload})
        resp = {"choices": [{"finish_reason": "stop",
                             "message": {"content": json.dumps(data)}}]}
        if usage is not None:
            resp["usage"] = usage
        return resp
    return transport


def _audio_transport(data=None, usage=None, captured=None):
    data = {
        "transcription": PHRASE,
        "store": "Alcampo",
        "date": "2026-12-15",
        "total": 12.50,
        "items": EXTRACTION["items"],
    } if data is None else data

    def transport(url, payload, timeout):
        if captured is not None:
            captured.append({"url": url, "payload": payload})
        resp = {"choices": [{"finish_reason": "stop",
                             "message": {"content": json.dumps(data)}}]}
        if usage is not None:
            resp["usage"] = usage
        return resp
    return transport


def _asr_script(tmp_path, content: str, name="asr.sh"):
    p = tmp_path / name
    p.write_text("#!/bin/sh\n" + content + "\n")
    p.chmod(0o755)
    return p


def _audio(tmp_path, name="nota.ogg", data=b"OggS-dummy-voz"):
    p = tmp_path / name
    p.write_bytes(data)
    return p


# --- extracción de texto / preview (confirm-before-write) -----------------

def test_voice_apply_text_preview_full_no_writes(conn, monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_IN_PER_1M", "1")
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_OUT_PER_1M", "2")
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "mock-model")
    store_svc.create_store(conn, "Alcampo")
    store_svc.create_store(conn, "Mercadona")
    captured = []
    before = _snapshot(conn)
    res = svc.voice_apply_text(
        conn, PHRASE,
        transport=_text_transport(usage={"prompt_tokens": 1000,
                                         "completion_tokens": 500},
                                  captured=captured))
    assert _snapshot(conn) == before, "preview no debe escribir nada"
    assert captured and captured[0]["url"].endswith("/v1")
    msgs = captured[0]["payload"]["messages"]
    assert "total" in msgs[0]["content"] and "items" in msgs[0]["content"]
    assert PHRASE in msgs[1]["content"]
    assert res["ok"] is True and res["voice"] is True
    assert res["route"] == "text" and res["transcription"] == PHRASE
    assert res["applied"] is False and res["dry_run"] is True
    assert res["requires_confirmation"] is True
    assert res["receipt_id"] is None and res["batch_id"] is None
    assert res["store"] == "Alcampo" and res["date"] == "2026-12-15"
    assert res["items_count"] == 2
    items = {i["product"]: i for i in res["items"]}
    assert items["tomate"]["qty"] == 2.0 and items["tomate"]["unit"] == "kg"
    assert items["tomate"]["price"] == 2.0
    assert items["tomate"]["line_total"] == 4.0
    assert items["tomate"]["category"] == "huerto"
    assert items["leche"]["price"] is None
    assert items["leche"]["unit_price"] is None
    assert items["leche"]["unpriced"] is True
    assert items["leche"]["line_total"] == 0.0
    assert res["lines_total"] == 4.0
    assert res["total"] == 12.5 and res["declared_total"] == 12.5
    assert res["reference_total"] == 12.5
    assert res["difference"] == -8.5
    assert res["difference_pct"] == 68.0
    assert res["threshold_pct"] == 2.0 and res["warning"] is True
    assert res["reconciliation"]["method"] == "proportional"
    assert any("difiere un 68.0%" in w for w in res["warnings"])
    assert res["unpriced_count"] == 1 and res["unpriced_items"] == ["leche"]
    assert any("unpriced" in w for w in res["warnings"])
    ext = res["extraction"]
    assert ext["source"] == "llm_text" and ext["model"] == "mock-model"
    assert ext["tokens_in"] == 1000 and ext["tokens_out"] == 500
    assert ext["cost_usd"] == 0.002


def test_voice_apply_text_no_llm_keeps_transcription_and_no_writes(conn, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    before = _snapshot(conn)
    res = svc.voice_apply_text(conn, PHRASE, transport=_text_transport())
    assert _snapshot(conn) == before
    assert res["ok"] is False and res["reason"] == "no_llm"
    assert res["transcription"] == PHRASE
    assert res["items"] == [] and res["applied"] is False
    assert "GROCERCLAW_LLM_URL" in res["action"]
    assert res["env"]["GROCERCLAW_LLM_URL"].startswith("http")
    assert "GROCERCLAW_LLM_MODEL" in res["env"]


def test_voice_apply_text_empty_raises(conn):
    with pytest.raises(ValueError, match="vacía"):
        svc.voice_apply_text(conn, "   ", transport=_text_transport())


def test_voice_apply_text_llm_error_no_invent(conn, monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "mock-model")
    before = _snapshot(conn)

    def boom(url, payload, timeout):
        raise RuntimeError("conexión rechazada")

    res = svc.voice_apply_text(conn, PHRASE, transport=boom)
    assert _snapshot(conn) == before
    assert res["ok"] is False and res["reason"].startswith("llm_error:")
    assert res["transcription"] == PHRASE
    assert res["items"] == [] and res["applied"] is False


# --- ASR punteable: GROCERCLAW_ASR_CMD ------------------------------------

def test_voice_note_asr_cmd_ok_text_route_consistent(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "mock-model")
    store_svc.create_store(conn, "Alcampo")
    script = _asr_script(
        tmp_path,
        'test -f "$1" || { echo "audio no encontrado" >&2; exit 3; }\n'
        'printf "%s\\n" "he comprado dos kilos de tomate en Alcampo por cuatro euros y la leche, doce euros con cincuenta en total"')
    monkeypatch.setenv("GROCERCLAW_ASR_CMD", str(script))
    audio = _audio(tmp_path)
    before = _snapshot(conn)
    note = svc.voice_note(conn, audio, transport=_text_transport())
    text = svc.voice_apply_text(conn, PHRASE, transport=_text_transport())
    assert _snapshot(conn) == before
    assert note["ok"] is True and note["route"] == "asr_cmd"
    assert note["transcription"] == PHRASE
    assert note["asr"]["ok"] is True and note["asr"]["exit_code"] == 0
    assert note["asr_error"] is None
    assert note["store"] == "Alcampo"
    assert note["items_count"] == 2
    # misma frase por ambas rutas → mismo lote (items/total/discrepancia)
    assert note["items"] == text["items"]
    assert note["total"] == text["total"] == 12.5
    assert note["lines_total"] == text["lines_total"] == 4.0
    assert note["difference_pct"] == text["difference_pct"] == 68.0
    assert note["warning"] is True and text["warning"] is True
    assert note["unpriced_items"] == text["unpriced_items"] == ["leche"]
    assert note["applied"] is False and text["applied"] is False


def test_voice_note_asr_cmd_fail_stderr_asr_error(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "mock-model")
    script = _asr_script(tmp_path, 'echo "modelo ASR no encontrado" >&2; exit 7')
    monkeypatch.setenv("GROCERCLAW_ASR_CMD", str(script))
    audio = _audio(tmp_path)
    called = []
    before = _snapshot(conn)
    res = svc.voice_note(
        conn, audio,
        transport=lambda *a: called.append(a) or (_ for _ in ()).throw(
            AssertionError("no debe llamar al LLM si falla ASR")))
    assert _snapshot(conn) == before
    assert called == []
    assert res["ok"] is False and res["reason"] == "asr_error"
    assert res["route"] == "asr_cmd" and res["transcription"] is None
    assert "modelo ASR no encontrado" in res["asr_error"]
    assert res["asr"]["exit_code"] == 7
    assert res["items"] == [] and res["applied"] is False


def test_voice_note_asr_cmd_empty_stdout_and_timeout(conn, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    script = _asr_script(tmp_path, 'true')
    monkeypatch.setenv("GROCERCLAW_ASR_CMD", str(script))
    audio = _audio(tmp_path)
    res = svc.voice_note(conn, audio, transport=_text_transport())
    assert res["ok"] is False and res["reason"] == "asr_error"
    assert res["transcription"] is None
    assert "stdout" in res["asr_error"]
    # timeout
    slow = _asr_script(tmp_path, 'sleep 2; echo "tarde"', name="slow.sh")
    monkeypatch.setenv("GROCERCLAW_ASR_CMD", str(slow))
    res2 = svc.voice_note(conn, audio, transport=_text_transport(),
                          asr_timeout=0.05)
    assert res2["ok"] is False and res2["reason"] == "asr_error"
    assert "timeout" in res2["asr_error"].lower()
    assert res2["transcription"] is None


def test_voice_note_asr_cmd_ok_but_no_llm(conn, tmp_path, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    script = _asr_script(tmp_path, 'printf "%s\\n" "dos kilos de patata"')
    monkeypatch.setenv("GROCERCLAW_ASR_CMD", str(script))
    audio = _audio(tmp_path)
    res = svc.voice_note(conn, audio)
    assert res["ok"] is False and res["reason"] == "no_llm"
    assert res["transcription"] == "dos kilos de patata"
    assert res["route"] == "asr_cmd" and res["asr"]["ok"] is True
    assert res["items"] == [] and res["applied"] is False


# --- no_asr (sin ASR ni modelo audio-capable) -----------------------------

def test_voice_note_no_asr_without_route(conn, tmp_path, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_ASR_CMD", raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    audio = _audio(tmp_path)
    before = _snapshot(conn)
    res = svc.voice_note(conn, audio, transport=_text_transport())
    assert _snapshot(conn) == before
    assert res["ok"] is False and res["reason"] == "no_asr"
    assert res["transcription"] is None
    assert res["items"] == [] and res["applied"] is False
    assert "whisper.cpp" in res["action"]
    assert "faster-whisper" in res["action"]
    assert "GROCERCLAW_ASR_CMD" in res["action"]
    assert any("GROCERCLAW_ASR_CMD" in x for x in res["instructions"])


def test_voice_note_no_asr_model_not_audio_capable(conn, tmp_path, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_ASR_CMD", raising=False)
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "mock-model")
    audio = _audio(tmp_path)
    res = svc.voice_note(
        conn, audio, transport=_text_transport(),
        audio_check=lambda base, model: {
            "supported": False, "model_found": True, "supports_audio": False,
            "error": None})
    assert res["ok"] is False and res["reason"] == "no_asr"
    assert res["route"] == "none"
    assert res["audio_check"]["supports_audio"] is False
    assert res["transcription"] is None
    assert "whisper.cpp" in res["action"] and "faster-whisper" in res["action"]


def test_voice_note_no_asr_audio_info_http(conn, monkeypatch):
    import urllib.request

    class FakeResp:
        def __init__(self, body):
            self.body = body.encode()

        def read(self):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=5: FakeResp(
                            json.dumps({"data": [{"id": "m1"}]})))
    info = svc.model_audio_info("http://mock/v1", "m1")
    assert info["supported"] is False and info["supports_audio"] is None
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=5: FakeResp(
                            json.dumps({"data": [{"id": "m1",
                                                  "supports_audio": True}]})))
    info2 = svc.model_audio_info("http://mock/v1", "m1")
    assert info2["supported"] is True and info2["supports_audio"] is True
    # capabilities lista
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=5: FakeResp(
                            json.dumps({"data": [{"id": "m1",
                                                  "capabilities": ["audio"]}]})))
    info3 = svc.model_audio_info("http://mock/v1", "m1")
    assert info3["supported"] is True


# --- ruta 3: modelo audio-capable (audio base64) --------------------------

def test_voice_note_llm_audio_capable_preview(conn, tmp_path, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_ASR_CMD", raising=False)
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "audio-model")
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_IN_PER_1M", "1")
    monkeypatch.setenv("GROCERCLAW_LLM_PRICE_OUT_PER_1M", "2")
    audio = _audio(tmp_path, "nota.wav", b"RIFF-WAV-MOCK-DATA")
    captured = []
    before = _snapshot(conn)
    res = svc.voice_note(
        conn, audio, transport=_audio_transport(
            usage={"prompt_tokens": 200, "completion_tokens": 100},
            captured=captured),
        audio_check=lambda base, model: {"supported": True,
                                         "model_found": True,
                                         "supports_audio": True,
                                         "error": None})
    assert _snapshot(conn) == before
    assert res["ok"] is True and res["route"] == "llm_audio"
    assert res["transcription"] == PHRASE
    assert res["items_count"] == 2
    assert res["total"] == 12.5 and res["lines_total"] == 4.0
    assert res["difference_pct"] == 68.0 and res["warning"] is True
    assert res["unpriced_items"] == ["leche"]
    assert res["extraction"]["source"] == "llm_audio"
    assert res["extraction"]["tokens_in"] == 200
    assert res["extraction"]["tokens_out"] == 100
    assert res["extraction"]["cost_usd"] == 0.0004
    assert res["audio_check"]["supported"] is True
    assert captured
    payload = captured[0]["payload"]
    user = payload["messages"][1]["content"]
    assert isinstance(user, list) and user[0]["type"] == "text"
    audio_part = user[1]
    assert audio_part["type"] == "input_audio"
    assert audio_part["input_audio"]["format"] == "wav"
    assert base64.b64decode(audio_part["input_audio"]["data"]) == b"RIFF-WAV-MOCK-DATA"


def test_voice_note_llm_audio_priority_after_asr_cmd(conn, tmp_path, monkeypatch):
    script = _asr_script(tmp_path, 'echo "texto desde ASR_CMD"')
    monkeypatch.setenv("GROCERCLAW_ASR_CMD", str(script))
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "audio-model")
    audio = _audio(tmp_path)
    called = []
    res = svc.voice_note(
        conn, audio,
        transport=_text_transport(captured=called),
        audio_check=lambda base, model: {"supported": True})
    assert res["ok"] is True and res["route"] == "asr_cmd"
    assert res["transcription"] == "texto desde ASR_CMD"
    # usó extracción de texto, no audio input
    assert called and isinstance(called[0]["payload"]["messages"][1]["content"], str)


# --- apply / undo (solo con --apply) --------------------------------------

def test_voice_apply_text_apply_and_receipt_undo(conn, monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "mock-model")
    store_svc.create_store(conn, "Alcampo")
    transport = _text_transport(usage={"prompt_tokens": 100,
                                        "completion_tokens": 50})
    preview = svc.voice_apply_text(conn, PHRASE, transport=transport)
    assert preview["applied"] is False
    n_exp = conn.execute("SELECT COUNT(*) FROM expenses").fetchone()[0]
    n_rec = conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
    n_inv = inv_svc.list_inventory(conn)
    assert n_exp == 0 and n_rec == 0 and n_inv == []
    applied = svc.voice_apply_text(conn, PHRASE, apply=True, transport=transport)
    assert applied["ok"] is True and applied["applied"] is True
    assert applied["dry_run"] is False and applied["requires_confirmation"] is False
    assert applied["receipt_id"] == applied["batch_id"] and applied["receipt_id"] > 0
    assert applied["action_log_kind"] == "receipt_apply_batch"
    assert applied["action_log_id"] > 0
    assert applied["expenses_count"] == 1
    assert applied["expense_total"] == 12.5
    assert applied["inventory"]
    assert "leche" in [i["product"] for i in applied["items"]]
    li = {i["product"]: i for i in applied["items"]}["leche"]
    assert li["unpriced"] is True and li["price"] is None
    # no inventa precio para leche; sí para tomate
    priced = {p["product"] for p in store_svc.list_prices(conn)}
    assert "tomate" in priced and "leche" not in priced
    rec = rec_svc.get_receipt(conn, applied["receipt_id"])
    assert rec["applied"] == 1
    assert rec["image_path"] == "voice:text"
    assert rec["ocr_text"] == PHRASE
    log = actions_svc.latest(conn, "receipt_apply_batch")
    assert log is not None
    assert log["payload"]["batch"]["voice"] is True
    assert log["payload"]["batch"]["route"] == "text"
    # undo con receipt undo
    undone = rec_svc.undo_receipt(conn, applied["batch_id"])
    assert undone["undone"] is True
    rec_after = rec_svc.get_receipt(conn, applied["receipt_id"])
    assert rec_after["applied"] == 0
    active = conn.execute(
        "SELECT COUNT(*) FROM expenses WHERE status='active'").fetchone()[0]
    assert active == 0


def test_voice_note_audio_apply_and_undo(conn, tmp_path, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_ASR_CMD", raising=False)
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "audio-model")
    store_svc.create_store(conn, "Alcampo")
    audio = _audio(tmp_path, "nota.ogg")
    res = svc.voice_note(
        conn, audio, apply=True,
        transport=_audio_transport(usage={"prompt_tokens": 10,
                                          "completion_tokens": 5}),
        audio_check=lambda b, m: {"supported": True})
    assert res["ok"] is True and res["applied"] is True
    assert res["route"] == "llm_audio"
    assert res["receipt"]["image_path"] == "voice:nota.ogg"
    log = actions_svc.latest(conn, "receipt_apply_batch")
    assert log["payload"]["batch"]["route"] == "llm_audio"
    assert log["tokens_in"] == 10 and log["tokens_out"] == 5
    undone = rec_svc.undo_receipt(conn, res["batch_id"])
    assert undone["undone"] is True


def test_voice_note_validation_errors(conn, tmp_path, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_ASR_CMD", raising=False)
    with pytest.raises(ValueError, match="no encontrado"):
        svc.voice_note(conn, tmp_path / "missing.ogg")
    bad = tmp_path / "audio.txt"
    bad.write_bytes(b"x")
    with pytest.raises(ValueError, match="no soportado"):
        svc.voice_note(conn, bad)
    empty = tmp_path / "empty.wav"
    empty.write_bytes(b"")
    with pytest.raises(ValueError, match="vacío"):
        svc.voice_note(conn, empty)


# --- normalización y CLI ---------------------------------------------------

def test_normalize_voice_extraction_rules():
    data = {
        "store": " Alcampo ", "date": "15/12/2026", "total": "12,50",
        "items": [
            {"product": " tomate ", "qty": "dos", "unit": "kilos"},
            {"product": "leche", "qty": 2, "unit": "litros", "price": "1,10"},
            {"product": "pan", "qty": 1, "unit": "ud", "price": 0},
            {"product": "", "qty": 1},
            {"product": "foo", "qty": 0},
            "bad",
        ],
    }
    norm = svc.normalize_voice_extraction(data)
    assert norm["store"] == "Alcampo" and norm["date"] == "2026-12-15"
    assert norm["total"] == 12.5
    assert norm["items"][0]["product"] == "tomate"
    assert norm["items"][0]["qty"] == 2.0  # "dos" en palabras → 2
    assert norm["items"][0]["unpriced"] is True
    assert norm["items"][1]["unit"] == "l" and norm["items"][1]["price"] == 1.1
    assert norm["items"][2]["unpriced"] is True
    assert len(norm["items"]) == 3 and norm["rejected_count"] == 3


def test_voice_cli_text_preview_and_apply_and_note(cli, tmp_path, monkeypatch):
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "mock-model")
    import grocerclaw.services.llm_extract as llm_svc

    payload = {"choices": [{"finish_reason": "stop",
                            "message": {"content": json.dumps(EXTRACTION)}}]}
    monkeypatch.setattr(llm_svc, "_post_json",
                        lambda base, p, timeout, api_key=None: payload)
    code, res = cli("voice", "apply", "--text", PHRASE, "--json")
    assert code == 0 and res["ok"] is True and res["applied"] is False
    assert res["items_count"] == 2 and res["warning"] is True
    code, applied = cli("voice", "apply", "--text", PHRASE, "--apply")
    assert code == 0 and applied["applied"] is True
    assert applied["receipt_id"] == applied["batch_id"]
    code, undone = cli("receipt", "undo", str(applied["batch_id"]))
    assert code == 0 and undone["undone"] is True
    # note con ASR mock en /tmp
    script = _asr_script(tmp_path, 'printf "%s\\n" "' + PHRASE + '"')
    monkeypatch.setenv("GROCERCLAW_ASR_CMD", str(script))
    audio = _audio(tmp_path)
    code, note = cli("voice", "note", str(audio), "--json")
    assert code == 0 and note["ok"] is True and note["route"] == "asr_cmd"
    assert note["transcription"] == PHRASE and note["applied"] is False
    # error de fichero no existe
    code2, err = cli("voice", "note", str(tmp_path / "nope.ogg"))
    assert code2 == 1 and "error" in err


def test_voice_cli_no_asr(cli, tmp_path, monkeypatch):
    monkeypatch.delenv("GROCERCLAW_ASR_CMD", raising=False)
    monkeypatch.delenv("GROCERCLAW_LLM_URL", raising=False)
    audio = _audio(tmp_path)
    code, res = cli("voice", "note", str(audio), "--json")
    assert code == 0 and res["ok"] is False and res["reason"] == "no_asr"
    assert "whisper.cpp" in res["action"]
    code2, err = cli("voice", "apply", "--text", "")
    assert code2 == 1 and "error" in err


def test_voice_skill_doc_exists_and_confirm_before_write():
    root = Path(__file__).resolve().parents[1]
    skill = root / "skills" / "voice" / "SKILL.md"
    assert skill.is_file()
    txt = skill.read_text()
    assert txt.startswith("---\nname: voice\n")
    for needle in ("voice apply --text", "voice note", "GROCERCLAW_ASR_CMD",
                   "GROCERCLAW_ASR_LANG", "no_asr", "requires_confirmation",
                   "--apply", "receipt undo", "confirmation", "difference_pct",
                   "unpriced"):
        assert needle in txt, f"falta {needle!r} en skill voice"
