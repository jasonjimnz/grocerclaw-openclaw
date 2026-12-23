"""Ciclo 2 — runtime bilingüe ES/EN: ASR por idioma y respuestas en idioma."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from grocerclaw.services import llm_extract, nl_report, recipes, flyers, voice
from grocerclaw.services.prompting import detect_language, resolve_lang


# --- ASR language (GROCERCLAW_ASR_LANG) ------------------------------------

def test_asr_lang_resolution_explicit_env_auto_and_invalid(monkeypatch):
    monkeypatch.delenv("GROCERCLAW_ASR_LANG", raising=False)
    assert voice.resolve_asr_lang() == "auto"
    assert voice.resolve_asr_lang("") == "auto"
    assert voice.resolve_asr_lang("auto") == "auto"
    assert voice.resolve_asr_lang("es") == "es"
    assert voice.resolve_asr_lang("EN") == "en"
    assert voice.resolve_asr_lang("en-US") == "en"
    assert voice.resolve_asr_lang("es-ES") == "es"
    monkeypatch.setenv("GROCERCLAW_ASR_LANG", "en")
    assert voice.resolve_asr_lang() == "en"
    assert voice.resolve_asr_lang("es") == "es"  # explicit wins
    with pytest.raises(ValueError, match="GROCERCLAW_ASR_LANG"):
        voice.resolve_asr_lang("fr")


def test_asr_cmd_receives_lang_env(tmp_path):
    script = tmp_path / "asr.sh"
    script.write_text('#!/bin/sh\nprintf "%s" "$GROCERCLAW_ASR_LANG"\n')
    script.chmod(0o755)
    audio = tmp_path / "a.ogg"
    audio.write_bytes(b"OggS-dummy")
    res_en = voice._run_asr_cmd(str(script), audio, 10, lang="en")
    assert res_en["ok"] is True and res_en["transcription"] == "en"
    assert res_en["lang"] == "en"
    res_auto = voice._run_asr_cmd(str(script), audio, 10, lang="auto")
    assert res_auto["transcription"] == "auto" and res_auto["lang"] == "auto"


def test_voice_note_asr_lang_es_and_en_pipeline(conn, tmp_path, monkeypatch):
    from grocerclaw.services import stores as store_svc
    store_svc.create_store(conn, "Alcampo")
    script = tmp_path / "asr_lang.sh"
    script.write_text(
        '#!/bin/sh\n'
        'if [ "$GROCERCLAW_ASR_LANG" = "en" ]; then\n'
        '  printf "%s" "I bought two kilos of tomate at Alcampo for four euros and milk, twelve euros fifty in total"\n'
        'else\n'
        '  printf "%s" "he comprado dos kilos de tomate en Alcampo por cuatro euros y la leche, doce euros con cincuenta en total"\n'
        'fi\n')
    script.chmod(0o755)
    audio = tmp_path / "nota.ogg"
    audio.write_bytes(b"OggS-dummy")
    monkeypatch.setenv("GROCERCLAW_ASR_CMD", str(script))
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "mock-model")
    captured = []

    def transport(url, payload, timeout):
        captured.append(payload)
        data = {"store": "Alcampo", "date": "2026-12-15", "total": 12.5,
                "items": [
                    {"product": "tomate", "qty": 2, "unit": "kg", "price": 2.0},
                    {"product": "leche", "qty": 1, "unit": "ud", "price": None},
                ]}
        return {"choices": [{"finish_reason": "stop",
                             "message": {"content": json.dumps(data)}}]}

    es = voice.voice_note(conn, audio, transport=transport, asr_lang="es")
    en = voice.voice_note(conn, audio, transport=transport, asr_lang="en")
    assert es["ok"] is True and es["asr"]["lang"] == "es"
    assert en["ok"] is True and en["asr"]["lang"] == "en"
    assert es["transcription"].startswith("he comprado")
    assert en["transcription"].startswith("I bought")
    # mismo pipeline de extracción: mismos items/datos (productos no traducidos)
    assert es["items"] == en["items"]
    assert es["items"][0]["product"] == "tomate"
    assert es["total"] == en["total"] == 12.5
    assert es["difference_pct"] == en["difference_pct"] == 68.0
    assert es["unpriced_items"] == en["unpriced_items"] == ["leche"]
    # system prompt de extracción es el mismo (contrato JSON en inglés)
    assert captured[0]["messages"][0]["content"] == captured[1]["messages"][0]["content"]
    assert "Purchase extractor" not in captured[0]["messages"][1]["content"]
    assert captured[0]["messages"][0]["content"].startswith("You are a purchase extractor")


def test_voice_english_number_words_and_audio_prompt_lang(conn, tmp_path, monkeypatch):
    assert voice._parse_number("two") == 2.0
    assert voice._parse_number("three") == 3.0
    assert voice._parse_number("half") == 0.5
    assert voice._parse_number("three and a half") == 3.5
    assert voice._parse_number("half a kilo") == 0.5
    monkeypatch.delenv("GROCERCLAW_ASR_CMD", raising=False)
    monkeypatch.setenv("GROCERCLAW_LLM_URL", "http://mock/v1")
    monkeypatch.setenv("GROCERCLAW_LLM_MODEL", "audio-model")
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF-WAVE")
    captured = []

    def transport(url, payload, timeout):
        captured.append(payload)
        data = {"transcription": "I bought two kilos of tomate at Alcampo",
                "store": "Alcampo", "date": None, "total": None,
                "items": [{"product": "tomate", "qty": 2, "unit": "kg",
                           "price": None}]}
        return {"choices": [{"finish_reason": "stop",
                             "message": {"content": json.dumps(data)}}]}

    res = voice.voice_note(conn, audio, transport=transport, asr_lang="en",
                           audio_check=lambda b, m: {"supported": True})
    assert res["ok"] is True and res["route"] == "llm_audio"
    text_part = captured[0]["messages"][1]["content"][0]["text"]
    assert "The audio language is English." in text_part
    assert "verbatim" in text_part


# --- NL report language-aware rows answer ----------------------------------

def _nl_transport(content):
    def transport(url, payload, timeout):
        return {"choices": [{"message": {"content": content}}]}
    return transport


def test_nl_report_rows_answer_language_es_and_en(conn):
    from grocerclaw.services import expenses as exp_svc
    exp_svc.add_expense(conn, 6.70, category="higiene",
                        created_at="2026-12-17 10:00:00")
    sql = "SELECT SUM(amount) AS total FROM expenses"
    es = nl_report.report_ask(
        conn, "¿Cuánto se gastó?",
        base_url="http://mock/v1",
        transport=_nl_transport(f"<sql>{sql}</sql><answer>sin datos</answer>"))
    en = nl_report.report_ask(
        conn, "How much was spent?",
        base_url="http://mock/v1",
        transport=_nl_transport(f"<sql>{sql}</sql><answer>no data</answer>"))
    assert es["answer_source"] == "rows" and en["answer_source"] == "rows"
    assert "6,7" in es["answer"] and es["answer"].startswith("Resultado:")
    assert "6.7" in en["answer"] and en["answer"].startswith("Result:")
    assert "total" in en["answer"]
    # la pregunta inglesa usa prompt con contexto de idioma ingles
    assert "English" in nl_report.build_prompt("How much?", "")[0]["content"]
    assert "Spanish" in nl_report.build_prompt("¿Cuánto?", "")[0]["content"]


def test_nl_report_consistent_english_llm_answer_kept(conn):
    from grocerclaw.services import expenses as exp_svc
    exp_svc.add_expense(conn, 12.5, category="alimentacion",
                        created_at="2026-12-17 10:00:00")
    r = nl_report.report_ask(
        conn, "How much did I spend on groceries?",
        base_url="http://mock/v1",
        transport=_nl_transport(
            "<sql>SELECT SUM(amount) AS total FROM expenses WHERE category='alimentacion'</sql>"
            "<answer>You spent 12.50 EUR on groceries.</answer>"))
    assert r["ok"] is True
    assert r["answer_source"] == "llm"
    assert r["answer"] == "You spent 12.50 EUR on groceries."
    assert r["rows"]["sample"][0]["total"] == 12.5


def test_detect_language_and_resolve_lang(monkeypatch):
    assert detect_language("How much did I spend this month?") == "en"
    assert detect_language("¿Cuánto he gastado este mes?") == "es"
    assert detect_language("Add 2 milk to the list") == "en"
    assert detect_language("Añade 2 leches a la lista") == "es"
    monkeypatch.delenv("GROCERCLAW_LANG", raising=False)
    assert resolve_lang() == "es"
    assert resolve_lang("en") == "en"
    monkeypatch.setenv("GROCERCLAW_LANG", "en")
    assert resolve_lang() == "en"
    assert resolve_lang("es") == "es"


# --- Extracción: pista de idioma + nombres preservados ----------------------

def test_receipt_extract_prompt_language_independent_and_preserve_directive():
    en = llm_extract.build_request_payload("LECHE 1 L 0,95", "m", lang="en")
    es = llm_extract.build_request_payload("LECHE 1 L 0,95", "m", lang="es")
    # extracción = datos: el prompt es idéntico en ES/EN (mismo JSON byte a byte)
    assert en["messages"] == es["messages"]
    assert en["response_format"] == es["response_format"]
    assert "LECHE 1 L 0,95" in en["messages"][1]["content"]
    assert "Preserve product names exactly as written (do not translate)." in en["messages"][0]["content"]
    assert "Eres " not in en["messages"][0]["content"]
    t = llm_extract.build_text_request_payload("TOMATE 2 kg 1,50", "m", lang="en")
    t2 = llm_extract.build_text_request_payload("TOMATE 2 kg 1,50", "m", lang="es")
    assert t["messages"] == t2["messages"]
    assert "Preserve product names exactly as written (do not translate)." in t["messages"][0]["content"]


def test_recipes_flyers_lang_env_flows_into_prompt(monkeypatch):
    inv = [{"product": "tomate", "qty": 2.0, "unit": "kg", "days_until_expiry": 0}]
    monkeypatch.setenv("GROCERCLAW_LANG", "en")
    p = recipes.build_payload(inv, "2026-12-21", "m", 3)
    assert "English" in p["messages"][1]["content"]
    fp = flyers._flyer_user_prompt("the photo OCR", "2026-12-21")
    assert "English" in fp
    monkeypatch.setenv("GROCERCLAW_LANG", "es")
    p2 = recipes.build_payload(inv, "2026-12-21", "m", 3)
    assert "Spanish" in p2["messages"][1]["content"]
    assert "Spanish" in flyers._flyer_user_prompt("the photo OCR", "2026-12-21")
