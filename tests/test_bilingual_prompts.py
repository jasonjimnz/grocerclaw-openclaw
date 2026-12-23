"""Ciclo 2 — prompts 100 % en inglés + contrato de bilingüismo (DESIGN §8)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from grocerclaw.services import flyers, llm_extract, nl_report, recipes, voice
from grocerclaw.services.prompting import (LANGUAGE_DIRECTIVE,
                                           PRESERVE_NAMES_DIRECTIVE)

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ["expenses", "flyers", "inventory", "receipts", "recipes",
          "reports", "shopping", "stores", "voice"]


def test_audit_script_gate_no_spanish_prompts_and_full_coverage():
    p = subprocess.run([sys.executable, str(ROOT / "deploy" / "audit_prompts.py"),
                        "--check"], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "coverage: grep=" in p.stdout and "diff=0" in p.stdout
    assert "non-english prompts: 0" in p.stdout
    assert "gate: PASS" in p.stdout
    doc = (ROOT / "docs" / "auditoria_prompts.md").read_text(encoding="utf-8")
    assert "diferencia (sin cubrir): 0" in doc
    assert "| `" in doc


def test_soul_and_agents_are_english_with_language_rule():
    soul = (ROOT / "deploy" / "SOUL.md").read_text(encoding="utf-8")
    agents = (ROOT / "deploy" / "AGENTS.md").read_text(encoding="utf-8")
    for txt in (soul, agents):
        assert LANGUAGE_DIRECTIVE in txt
        assert "hablas siempre en español" not in txt.lower()
        assert "GrocerClaw" in txt
    # regla de idioma + personalidad (economato/honestidad/confirmacion)
    assert "Spanish or English" in soul and "Never mix languages" in soul
    assert "confirm" in soul.lower() and "never invent" in soul.lower()
    assert "100% local" in soul or "100 % local" in soul


def test_all_skills_english_with_language_directive_and_no_lab_paths():
    for name in SKILLS:
        txt = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        assert txt.startswith("---\n"), name
        assert LANGUAGE_DIRECTIVE in txt, f"{name}: falta directiva de idioma"
        assert "/home/" not in txt and "192.168." not in txt, name
        # sin texto instructivo en espanol (frases tipicas)
        for es in ("Usa esta skill cuando", "Ejecuta con `exec`",
                   "Devuelve SOLO", "Nunca inventes"):
            assert es not in txt, f"{name}: queda texto ES: {es}"


def test_llm_prompts_english_directives_and_contracts():
    # Prompts de extraccion: ingles + preservar nombres exactos
    for prompt in (llm_extract.SYSTEM_PROMPT, voice.TEXT_SYSTEM_PROMPT,
                   voice.AUDIO_SYSTEM_PROMPT, flyers.SYSTEM_PROMPT):
        assert "Eres " not in prompt and "Devuelve SOLO" not in prompt
        assert "Return ONLY" in prompt or "return ONLY" in prompt
        assert PRESERVE_NAMES_DIRECTIVE in prompt
    # Prompts con texto visible: ingles + directiva de idioma exacta
    msgs = nl_report.build_prompt("How much did I spend?", "expenses(amount REAL)")
    system = msgs[0]["content"]
    assert "Eres " not in system and "PREGUNTA" not in msgs[1]["content"]
    assert LANGUAGE_DIRECTIVE in system
    assert "<sql>" in system and "<answer>" in system and "LIMIT" in system
    assert "QUESTION: How much did I spend?" in msgs[1]["content"]
    assert LANGUAGE_DIRECTIVE in recipes.SYSTEM_PROMPT
    assert LANGUAGE_DIRECTIVE in flyers.SYSTEM_PROMPT
    # el contrato de datos no cambia (claves JSON siguen en el prompt)
    assert '"recipes"' in recipes.SYSTEM_PROMPT
    assert '"promo_price"' in flyers.SYSTEM_PROMPT
    assert '"store"' in voice.TEXT_SYSTEM_PROMPT and '"items"' in voice.TEXT_SYSTEM_PROMPT
    assert "'price'" in llm_extract.SYSTEM_PROMPT


def test_visible_prompts_include_user_language_context():
    en = nl_report.build_prompt("How much did I spend on groceries?", "expenses(amount REAL)")
    es = nl_report.build_prompt("¿Cuánto he gastado en alimentación?", "expenses(amount REAL)")
    assert "English" in en[0]["content"]
    assert "Spanish" in es[0]["content"]
    # recipes acepta lang y lo refleja en el prompt
    inv = [{"product": "tomate", "qty": 2.0, "unit": "kg", "days_until_expiry": 1}]
    p_en = recipes.build_payload(inv, "2026-12-21", "m", 3, lang="en")
    p_es = recipes.build_payload(inv, "2026-12-21", "m", 3, lang="es")
    assert "English" in p_en["messages"][1]["content"]
    assert "Spanish" in p_es["messages"][1]["content"]
    # flyers user prompt refleja el lenguaje y el contrato
    f_en = flyers._flyer_user_prompt("the photo OCR", "2026-12-21", lang="en")
    f_es = flyers._flyer_user_prompt("the photo OCR", "2026-12-21", lang="es")
    assert "English" in f_en and "Spanish" in f_es
    assert "contract JSON" in f_en
