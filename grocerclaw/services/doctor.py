"""Diagnóstico de instalación de GrocerClaw (`grocerclaw doctor`, T44).

Comprueba python, tesseract (versión/idiomas), endpoint LLM (GET /models,
timeout corto), DB (existencia, integrity_check, counts), skills (candidatas
~/.openclaw/workspace/skills y --skills-dir; resolución del wrapper del CLI) y
OpenClaw (binario, versión y gateway systemd user). Devuelve JSON con
`verdict` (`ok` / `ok_with_warnings` / `needs_setup`) y listas accionables
`failures` / `warnings`. No escribe en la DB ni en el sistema.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import llm_cost as llm_cost_svc
from .llm_extract import get_models, mask_api_key, resolve_api_key

EXPECTED_SKILLS = ("stores", "inventory", "shopping", "receipts", "expenses",
                   "reports", "flyers", "recipes", "voice")
DEFAULT_LLM_MODEL = "nvidia/Qwen3.8-27B-NVFP4"
MIN_PYTHON = (3, 10)
_WRAPPER_RE = re.compile(r"(/[^\s`\"'()]+/bin/grocerclaw)")


def _run(cmd: list[str], timeout: int = 5) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as exc:  # FileNotFoundError, timeout...
        return 127, "", f"{type(exc).__name__}: {exc}"


def check_python() -> dict:
    version = platform.python_version()
    ok = sys.version_info >= MIN_PYTHON
    return {"version": version, "ok": ok, "min": "%d.%d" % MIN_PYTHON}


def check_tesseract() -> dict:
    path = shutil.which("tesseract")
    if not path:
        return {"present": False, "path": None, "version": None, "langs": [],
                "has_spa": False, "ok": False, "error": None}
    rc, out, err = _run([path, "--version"])
    text = (out or err or "").strip()
    m = re.search(r"tesseract\s+([0-9][\w.\-]*)", text, re.IGNORECASE)
    version = m.group(1) if m else (text.splitlines()[0][:80] if text else None)
    rc2, out2, err2 = _run([path, "--list-langs"])
    langs: list[str] = []
    for line in (out2 or err2 or "").splitlines():
        tok = line.strip()
        if not tok or ":" in tok or tok.lower().startswith("list of"):
            continue
        langs.append(tok)
    langs = sorted(set(langs))
    return {"present": True, "path": path, "version": version, "langs": langs,
            "has_spa": "spa" in langs, "ok": True, "error": None}


def check_llm(url: str | None = None, timeout: int = 5,
              api_key: str | None = None) -> dict:
    raw = (url if url is not None else os.environ.get("GROCERCLAW_LLM_URL") or "").strip()
    model = os.environ.get("GROCERCLAW_LLM_MODEL", DEFAULT_LLM_MODEL)
    key = resolve_api_key(api_key)
    auth = {"mode": "bearer" if key else "none",
            "api_key_masked": mask_api_key(key)}
    if not raw:
        return {"configured": False, "url": None, "model": model, "ok": False,
                "status_code": None, "models": [], "models_count": 0,
                "error": None, "auth": auth}
    base = raw.rstrip("/")
    res = get_models(base, timeout=timeout, api_key=key)
    return {"configured": True, "url": base, "model": model,
            "ok": bool(res.get("ok")),
            "status_code": res.get("status_code"),
            "models": res.get("models") or [],
            "models_count": len(res.get("models") or []),
            "error": res.get("error"), "auth": auth}


def check_db(db_path: str | os.PathLike) -> dict:
    path = Path(db_path)
    result = {"path": str(path), "exists": path.is_file(), "integrity": None,
              "tables": 0, "counts": {}, "ok": False, "error": None}
    if not result["exists"]:
        return result
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            check = conn.execute("PRAGMA integrity_check").fetchone()
            integrity = str(check[0]) if check else "unknown"
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            counts = {t: int(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
                      for t in tables}
        finally:
            conn.close()
        result.update({"integrity": integrity, "tables": len(tables),
                       "counts": counts, "ok": integrity == "ok"})
    except Exception as exc:
        result["integrity"] = "error"
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def _candidate_dirs(skills_dir: str | None = None) -> list[Path]:
    raw: list[str] = [str(Path.home() / ".openclaw" / "workspace" / "skills")]
    for extra in (skills_dir, os.environ.get("GROCERCLAW_SKILLS_DIR")):
        if extra:
            raw.append(str(extra))
    out: list[Path] = []
    seen: set[str] = set()
    for r in raw:
        p = Path(r).expanduser()
        key = str(p.resolve(strict=False))
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def _check_skill_file(path: Path) -> dict:
    text = ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass
    m = _WRAPPER_RE.search(text)
    wrapper = m.group(1) if m else None
    resolves = bool(wrapper) and Path(wrapper).is_file() and os.access(wrapper, os.X_OK)
    return {"name": path.parent.name, "path": str(path),
            "wrapper": wrapper, "wrapper_resolves": resolves}


def check_skills(skills_dir: str | None = None) -> dict:
    candidates: list[dict] = []
    found_names: set[str] = set()
    for d in _candidate_dirs(skills_dir):
        entry = {"dir": str(d), "exists": d.is_dir(), "count": 0,
                 "skills": [], "resolves_all": False}
        if entry["exists"]:
            files = sorted(p for p in d.glob("*/SKILL.md") if p.is_file())
            skills = [_check_skill_file(p) for p in files]
            entry["skills"] = skills
            entry["count"] = len(skills)
            entry["resolves_all"] = bool(skills) and all(
                s["wrapper_resolves"] for s in skills)
            found_names.update(s["name"] for s in skills)
        candidates.append(entry)
    missing = [n for n in EXPECTED_SKILLS if n not in found_names]
    total_skills = max((c["count"] for c in candidates), default=0)
    return {"candidates": candidates, "count": total_skills,
            "found": sorted(found_names), "missing_expected": missing,
            "any_resolves": any(c["resolves_all"] for c in candidates)}


def check_chart() -> dict:
    """PIL/Pillow para `digest morning --chart` (opcional; warning si falta)."""
    out = {"available": False, "present": False, "version": None, "error": None}
    try:
        import PIL  # type: ignore
        from PIL import Image, ImageDraw, ImageFont  # noqa: F401
        out.update({"available": True, "present": True,
                    "version": getattr(PIL, "__version__", None)})
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    return out


def check_llm_cost(db_path: str | os.PathLike) -> dict:
    """Cap de coste LLM mensual (T53): solo lectura; cap informativo."""
    out = {"checked": False, "month": None, "calls": 0, "tokens_in": 0,
           "tokens_out": 0, "cost_usd": None, "cap": None,
           "exceeded": False, "informative": True, "error": None}
    path = Path(db_path)
    if not path.is_file():
        return out
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        res = llm_cost_svc.report_cost(conn)
        out.update({
            "checked": True,
            "month": res["month"],
            "calls": res["calls"],
            "tokens_in": res["tokens_in"],
            "tokens_out": res["tokens_out"],
            "cost_usd": res["cost_usd"],
            "cap": res["cap"],
            "exceeded": bool(res["cap"]["exceeded"]),
            "informative": True,
        })
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if conn is not None:
            conn.close()
    return out


def check_openclaw() -> dict:
    path = shutil.which("openclaw")
    result = {"path": path, "present": bool(path), "version": None,
              "gateway": {"unit": "openclaw-gateway", "exists": False,
                          "active": False, "state": "unknown"}}
    if path:
        rc, out, err = _run([path, "--version"])
        text = (out or err or "").strip()
        m = re.search(r"(\d{4}\.\d+\.\d+)", text)
        result["version"] = m.group(1) if m else (text.splitlines()[0][:80] if text else None)
    rc_l, out_l, _ = _run(["systemctl", "--user", "show", "openclaw-gateway",
                           "-p", "LoadState", "--value"])
    load_state = (out_l or "").strip().splitlines()[0] if (out_l or "").strip() else ""
    exists = rc_l == 0 and load_state in ("loaded", "masked")
    rc_a, out_a, _ = _run(["systemctl", "--user", "is-active", "openclaw-gateway"])
    state = (out_a or "").strip().splitlines()[0] if (out_a or "").strip() else "unknown"
    result["gateway"] = {"unit": "openclaw-gateway", "exists": exists,
                         "active": state == "active", "state": state or "unknown"}
    return result


def doctor(db_path: str | os.PathLike, skills_dir: str | None = None,
           llm_url: str | None = None, llm_timeout: int = 5,
           api_key: str | None = None) -> dict:
    """Ejecuta todas las comprobaciones y devuelve el informe + verdict."""
    py = check_python()
    tess = check_tesseract()
    llm = check_llm(llm_url, timeout=llm_timeout, api_key=api_key)
    db = check_db(db_path)
    skills = check_skills(skills_dir)
    oc = check_openclaw()
    lc = check_llm_cost(db_path)
    chart = check_chart()

    failures: list[str] = []
    warnings: list[str] = []

    if not py["ok"]:
        failures.append(
            f"python3 {py['version']} < {py['min']}: instala Python 3.10+")
    if not db["exists"]:
        failures.append(
            f"DB no existe en {db['path']}; ejecuta `grocerclaw init --demo` o "
            "`grocerclaw init --demo --force`")
    elif not db["ok"]:
        failures.append(
            f"DB inválida en {db['path']} (integrity={db['integrity']}): "
            "restaura un backup o recrea con `grocerclaw init --demo --force`")
    if not llm["configured"]:
        failures.append(
            "LLM no configurado: exporta GROCERCLAW_LLM_URL "
            "(p. ej. http://127.0.0.1:8000/v1) o usa `./install.sh`")
    elif not llm["ok"]:
        failures.append(
            f"LLM no responde en {llm['url']}/models: {llm['error']}")

    if not tess["present"]:
        warnings.append(
            "tesseract no instalado: OCR deshabilitado (el resto funciona); "
            "instálalo con `./install.sh --with-ocr`")
    elif not tess["has_spa"]:
        warnings.append(
            "tesseract sin idioma español (spa): instala tesseract-ocr-spa")
    if not oc["present"]:
        warnings.append(
            "openclaw no encontrado en PATH: instálalo con "
            "`npm install -g openclaw` (la CLI de GrocerClaw funciona igual)")
    elif not oc["gateway"]["exists"]:
        warnings.append(
            "gateway openclaw no instalado como servicio user "
            "(`openclaw onboard` / `openclaw gateway install`)")
    elif not oc["gateway"]["active"]:
        warnings.append(
            f"gateway openclaw inactivo (state={oc['gateway']['state']}): "
            "`systemctl --user start openclaw-gateway`")
    if skills["count"] == 0:
        warnings.append(
            "no se encontraron skills de GrocerClaw en "
            "~/.openclaw/workspace/skills ni en --skills-dir; ejecuta `./install.sh`")
    else:
        if skills["missing_expected"]:
            warnings.append(
                "faltan skills esperadas: " + ", ".join(skills["missing_expected"]))
        for cand in skills["candidates"]:
            for sk in cand["skills"]:
                if not sk["wrapper_resolves"]:
                    warnings.append(
                        f"skill {sk['name']}: el wrapper {sk['wrapper'] or '(no referenciado)'} "
                        "no es ejecutable; re-ejecuta `./install.sh`")
        if not skills["any_resolves"]:
            warnings.append(
                "ninguna candidata de skills resuelve el wrapper del CLI")

    if lc.get("exceeded"):
        cap = lc.get("cap") or {}
        spent = lc.get("cost_usd")
        cap_val = cap.get("max_cost_monthly")
        warnings.append(
            f"Cap mensual de coste LLM superado en {lc.get('month')}: "
            f"{spent:.6g} $ > {cap_val:.6g} $ (informativo: el sistema "
            "sigue funcionando; no corta las llamadas LLM)")

    if not chart.get("available"):
        warnings.append(
            "Pillow (PIL) no instalado: `digest morning --chart` devolverá "
            "chart_unavailable (el resto funciona); instálalo con "
            "`pip install Pillow`")

    if failures:
        verdict = "needs_setup"
    elif warnings:
        verdict = "ok_with_warnings"
    else:
        verdict = "ok"
    return {"python": py, "tesseract": tess, "llm_endpoint": llm, "db": db,
            "llm_cost": lc, "chart": chart, "skills": skills,
            "openclaw": oc, "failures": failures, "warnings": warnings,
            "verdict": verdict}
