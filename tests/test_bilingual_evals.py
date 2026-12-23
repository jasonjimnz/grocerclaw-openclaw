"""Ciclo 2 F3 — contrato de evals bilingües ES/EN (casos + runner + artefactos)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BI = ROOT / "evals" / "golden_bilingual"
REQUIRED_FLOWS = ["cart", "price", "receipt", "goal", "report"]


def _cases():
    out = []
    for p in sorted(BI.glob("*.json")):
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


def test_bilingual_golden_has_en_and_es_for_every_key_flow():
    cases = _cases()
    assert len(cases) == 12
    for flow in REQUIRED_FLOWS:
        langs = {c["expect_lang"] for c in cases if c.get("flow") == flow}
        assert langs == {"es", "en"}, (flow, langs)
    assert any(c.get("flow") == "digest" for c in cases)
    for c in cases:
        assert c["expect_lang"] in ("es", "en"), c["id"]
        assert c["must_match"], c["id"]
        assert c["expect_tools"] == ["exec"], c["id"]
    # el par ES/EN de cada flujo exige los mismos datos (producto/importe/cifras)
    for flow in REQUIRED_FLOWS:
        pair = [c for c in cases if c.get("flow") == flow]
        if flow == "cart":
            # los verbos de confirmacion van en cada idioma; producto y 3,20 iguales
            assert pair[0]["must_match"][:2] == pair[1]["must_match"][:2]
        else:
            assert pair[0]["must_match"] == pair[1]["must_match"], flow
        assert pair[0]["question"] != pair[1]["question"], flow


def test_runner_supports_bilingual_and_language_checks():
    p = subprocess.run([sys.executable, str(ROOT / "evals" / "run.py"), "--help"],
                       capture_output=True, text=True)
    assert p.returncode == 0
    assert "--bilingual" in p.stdout and "--dir" in p.stdout
    src = (ROOT / "evals" / "run.py").read_text(encoding="utf-8")
    assert "expect_lang" in src and "golden_bilingual" in src
    assert "idioma respuesta=" in src and "mezcla palabras" in src
