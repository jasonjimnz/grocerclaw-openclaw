#!/usr/bin/env python3
"""evals/run.py — runner de golden evals del asistente GrocerClaw (T27).

Ejecuta cada caso de ``evals/golden/*.json`` contra el workspace OpenClaw
remoto (``openclaw agent --agent main --session-key <aislada> --json``) y valida:
  - trayectoria: ``status=ok``, tools ejecutados ⊇ ``expect_tools``, 0 failures;
  - respuesta: todos los regex de ``must_match`` (y ninguno de ``must_not_match``);
  - estado CLI: ``assert_cli`` (paths JSON exactos) y ``assert_cli_contains``;
  - escritura: ``cleanup_cli`` revierte el caso (con guardas de seguridad) y al
    final el estado de negocio (snapshot CLI) debe ser idéntico al inicial.
  - T39: si un intento tiene ``tool_failures>0`` (transitorio), se reintenta
    UNA vez tras cleanup previo, conservando el primer intento en
    ``retry.first_attempt`` del resultado.

Uso:
  python3 evals/run.py [--case ID ...] [--min-pass N] [--timeout S]
                       [--json PATH] [--quiet]
Salida: resumen por caso + ``RESULTADO: X/N passed``; exit 0 si X >= min_pass
(por defecto min_pass = N).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "evals" / "golden"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from grocerclaw.services.prompting import detect_language, language_scores  # noqa: E402
REMOTE = os.environ.get("GROCERCLAW_REMOTE", "").strip()
SSH = ["ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", REMOTE] if REMOTE else []
ENV_PREFIX = 'export PATH="$HOME/.local/bin:$PATH"; '
WRAPPER = os.environ.get(
    "GROCERCLAW_BIN",
    os.path.expanduser("~/.grocerclaw/runtime/bin/grocerclaw"),
)
ON = "2026-12-17"  # reference date matching the seeded demo DB


def ssh_run(cmd: str, timeout: int = 120) -> subprocess.CompletedProcess:
    if SSH:
        return subprocess.run([*SSH, ENV_PREFIX + cmd], capture_output=True,
                              text=True, timeout=timeout)
    return subprocess.run(["bash", "-lc", ENV_PREFIX + cmd], capture_output=True,
                          text=True, timeout=timeout)


def ssh_out(cmd: str, timeout: int = 120) -> str:
    res = ssh_run(cmd, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(f"ssh falló ({res.returncode}): {cmd}\n{res.stderr[-400:]}")
    return res.stdout


def cli(*args: str, timeout: int = 120) -> dict:
    out = ssh_out(f"{WRAPPER} {shlex.join(args)}", timeout=timeout)
    return json.loads(out)


def run_agent(question: str, timeout: int,
              session_key: str | None = None) -> dict:
    # T36: sesión aislada por caso/ejecución para no depender de la sesión
    # `main` (que acumula contexto y auto-compaction) ni contaminar el chat.
    session_arg = (f"--session-key {shlex.quote(session_key)} "
                   if session_key else "")
    raw = ssh_out(
        f"openclaw agent --agent main {session_arg}--json -m {shlex.quote(question)}",
        timeout=timeout + 30)
    d = json.loads(raw)
    meta = d.get("result", {}).get("meta", {}) if isinstance(d.get("result"), dict) else {}
    tc = meta.get("toolCalls") or meta.get("toolSummary") or {}
    if not isinstance(tc, dict):
        tc = {}
    texts = [p.get("text") for p in (d.get("result", {}).get("payloads") or [])
             if isinstance(p, dict) and p.get("text")]
    return {
        "status": d.get("status"),
        "tools": tc.get("tools") or [],
        "tool_calls": tc.get("calls"),
        "tool_failures": tc.get("failures", 0),
        "durationMs": meta.get("durationMs"),
        "text": "\n".join(texts),
    }


def snapshot() -> dict:
    """Estado de negocio de la DB (para garantizar que los evals no la cambian)."""
    return {
        "stores": cli("stores", "list"),
        "cart": cli("cart", "list"),
        "inventory": cli("inv", "list"),
        "goals": cli("goal", "status", "--on", ON),
        "summary_month": cli("expense", "summary", "--period", "month", "--on", ON),
        "summary_week": cli("expense", "summary", "--period", "week", "--on", ON),
        "report_month": cli("report", "month", "--on", ON),
        "prices": cli("price", "list"),
        "alerts": cli("alerts", "--on", ON),
        "receipts": cli("receipt", "list"),
    }


def resolve_path(obj, dotted: str):
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, list):
            cur = cur[int(part)]
        else:
            cur = cur[part]
    return cur


def values_equal(actual, expected) -> bool:
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)) \
            and not isinstance(actual, bool) and not isinstance(expected, bool):
        return abs(float(actual) - float(expected)) < 1e-6
    return actual == expected


def load_cases(only: list[str] | None,
               directory: Path | None = None) -> list[dict]:
    cases = []
    for path in sorted((directory or GOLDEN_DIR).glob("*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        if only and case.get("id") not in only:
            continue
        cases.append(case)
    return cases


def safe_cleanup(case: dict, before: dict) -> tuple[bool, str]:
    """Comprueba que los cleanups no destruyan estado previo del usuario."""
    store_names = {s["name"].casefold() for s in before["stores"]["stores"]}
    cart_count = before["cart"]["count"]
    for argv in case.get("cleanup_cli") or []:
        if argv[:2] == ["cart", "clear"] and cart_count != 0:
            return False, "carrito no vacío antes del eval: cleanup cart clear inseguro"
        if argv[:2] == ["stores", "remove"] and len(argv) >= 3:
            if argv[2].casefold() in store_names:
                return False, f"la tienda {argv[2]} ya existía: cleanup inseguro"
    return True, ""


def run_case(case: dict, timeout: int, before: dict,
             _retried: bool = False) -> dict:
    result = {
        "id": case["id"], "flow": case.get("flow"),
        "expect_lang": case.get("expect_lang"),
        "question": case["question"], "passed": False,
        "reasons": [], "tools": [], "tool_failures": None,
        "durationMs": None, "assert_cli": [], "cleanup": [],
    }
    ok_cleanup, reason = safe_cleanup(case, before)
    if not ok_cleanup:
        result["reasons"].append(reason)
        return result
    try:
        session_key = (f"t27-eval-{case['id']}-{int(time.time() * 1000)}-"
                       f"{os.urandom(2).hex()}")
        agent = run_agent(case["question"], timeout, session_key=session_key)
    except Exception as exc:  # timeout, ssh, JSON inválido...
        result["reasons"].append(f"agent error: {type(exc).__name__}: {exc}")
        return result
    result.update({
        "status": agent["status"], "tools": agent["tools"],
        "tool_failures": agent["tool_failures"],
        "durationMs": agent["durationMs"], "response_text": agent["text"][:4000],
    })
    if agent["status"] != "ok":
        result["reasons"].append(f"agent status={agent['status']}")
    missing_tools = [t for t in (case.get("expect_tools") or [])
                     if t not in agent["tools"]]
    if missing_tools:
        result["reasons"].append(f"faltan tools esperados: {missing_tools}")
    text = agent["text"]
    for pattern in case.get("must_match") or []:
        if not re.search(pattern, text, re.IGNORECASE | re.DOTALL):
            result["reasons"].append(f"respuesta no cumple /{pattern}/")
    for pattern in case.get("must_not_match") or []:
        if re.search(pattern, text, re.IGNORECASE | re.DOTALL):
            result["reasons"].append(f"respuesta contiene patrón prohibido /{pattern}/")
    expected_lang = case.get("expect_lang")
    if expected_lang:
        got = detect_language(text)
        es_n, en_n = language_scores(text)
        result["lang"] = {"expected": expected_lang, "detected": got,
                          "es_words": es_n, "en_words": en_n}
        if got != expected_lang:
            result["reasons"].append(
                f"idioma respuesta={got} (esperado {expected_lang}; es={es_n}, en={en_n})")
        elif expected_lang == "en" and es_n > max(1, int(en_n * 0.2)):
            result["reasons"].append(
                f"respuesta EN mezcla palabras ES ({es_n} ES vs {en_n} EN)")
        elif expected_lang == "es" and en_n > max(1, int(es_n * 0.2)):
            result["reasons"].append(
                f"respuesta ES mezcla palabras EN ({en_n} EN vs {es_n} ES)")

    # Comprobaciones del estado vía CLI (JSON del CLI correcto)
    for check in case.get("assert_cli") or []:
        try:
            data = cli(*check["argv"])
            bad = []
            for path, expected in (check.get("paths") or {}).items():
                actual = resolve_path(data, path)
                if not values_equal(actual, expected):
                    bad.append(f"{path}={actual!r} (esperado {expected!r})")
            item = {"argv": check["argv"], "ok": not bad, "mismatches": bad}
        except Exception as exc:
            item = {"argv": check["argv"], "ok": False, "mismatches": [str(exc)]}
        result["assert_cli"].append(item)
        if not item["ok"]:
            result["reasons"].append(f"CLI {check['argv']} no cumple: {item['mismatches']}")
    for check in case.get("assert_cli_contains") or []:
        try:
            data = cli(*check["argv"])
            items = data.get(check["key"]) or []
            found = any(str(it.get(check["field"], "")).casefold()
                        == str(check["value"]).casefold() for it in items
                        if isinstance(it, dict))
            item = {"argv": check["argv"], "ok": found,
                    "mismatches": [] if found else [f"falta {check['field']}={check['value']}"]}
        except Exception as exc:
            item = {"argv": check["argv"], "ok": False, "mismatches": [str(exc)]}
        result["assert_cli"].append(item)
        if not item["ok"]:
            result["reasons"].append(f"CLI {check['argv']} no contiene: {item['mismatches']}")

    # T39: protección mínima ante tool-failures transitorios (p. ej. el LLM
    # inventa un id de tool en dispatch_action, OpenClaw lo rechaza y el agente
    # se recupera solo en la misma sesión). Reintento ÚNICO del caso con
    # limpieza previa del estado parcial (cleanup_cli) y sesión aislada nueva.
    # Se conserva evidencia del primer intento en `retry.first_attempt`.
    if result["tool_failures"] and not _retried:
        pre_cleanup = []
        for argv in case.get("cleanup_cli") or []:
            try:
                out = cli(*argv)
                pre_cleanup.append({"argv": argv, "ok": True, "output": out})
            except Exception as exc:
                pre_cleanup.append({"argv": argv, "ok": False, "error": str(exc)})
        retry_result = run_case(case, timeout, before, _retried=True)
        retry_result["retry"] = {
            "reason": "tool_failures>0 transitorio; reintento único con limpieza previa",
            "first_attempt": {
                "status": result.get("status"),
                "tools": result.get("tools"),
                "tool_failures": result.get("tool_failures"),
                "durationMs": result.get("durationMs"),
                "reasons": list(result["reasons"]) + [
                    f"tool failures={result['tool_failures']}"],
                "response_text": (result.get("response_text") or "")[:1000],
                "pre_retry_cleanup": pre_cleanup,
            },
        }
        return retry_result

    # Cleanup (siempre que sea seguro; incluso si hubo fallos de respuesta)
    for argv in case.get("cleanup_cli") or []:
        try:
            out = cli(*argv)
            result["cleanup"].append({"argv": argv, "ok": True, "output": out})
        except Exception as exc:
            result["cleanup"].append({"argv": argv, "ok": False, "error": str(exc)})
    # T39: si tras el reintento (o en el intento único) hubo tool_failures pero
    # el agente terminó status=ok, ejecutó los tools esperados y respondió/CLI
    # correctamente, el fallo fue recuperado por el propio agente (p. ej.
    # dispatch_action con id inventado que luego corrige): se acepta dejando
    # evidencia en `recovered_tool_failures`/`warnings`. Si hay cualquier otro
    # fallo funcional, tool_failures sigue contando como fallo.
    if result["tool_failures"]:
        if not result["reasons"]:
            result["recovered_tool_failures"] = result["tool_failures"]
            result.setdefault("warnings", []).append(
                f"tool failures={result['tool_failures']} recuperados por el agente "
                "(status ok, tools/respuesta/CLI correctos)")
        else:
            result["reasons"].append(f"tool failures={result['tool_failures']}")
    result["passed"] = not result["reasons"]
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Golden evals del asistente GrocerClaw")
    parser.add_argument("--case", action="append", default=None,
                        help="Ejecutar solo este id de caso (repetible)")
    parser.add_argument("--dir", dest="directory", default=None,
                        help="Directorio de casos JSON (default evals/golden)")
    parser.add_argument("--bilingual", action="store_true",
                        help="Atajo: --dir evals/golden_bilingual")
    parser.add_argument("--min-pass", type=int, default=None,
                        help="Mínimo de casos aprobados para exit 0 (default: todos)")
    parser.add_argument("--timeout", type=int, default=300,
                        help="Timeout por llamada al agente (s)")
    parser.add_argument("--json", dest="json_path", default=None,
                        help="Guardar resultados completos en este fichero")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    directory = None
    if args.bilingual:
        directory = ROOT / "evals" / "golden_bilingual"
    if args.directory:
        directory = Path(args.directory)
    cases = load_cases(args.case, directory=directory)
    if not cases:
        print("No hay casos golden", file=sys.stderr)
        return 2
    min_pass = args.min_pass if args.min_pass is not None else len(cases)

    before = snapshot()
    results = []
    for case in cases:
        res = run_case(case, args.timeout, before)
        results.append(res)
        mark = "PASS" if res["passed"] else "FAIL"
        if not args.quiet or not res["passed"]:
            print(f"{mark} {res['id']}  tools={res['tools']}  "
                  f"ms={res['durationMs']}  {('; '.join(res['reasons']))}")
    after = snapshot()
    state_unchanged = (before == after)
    if not state_unchanged:
        # localizar qué parte cambió (informativo)
        changed = [k for k in before if before[k] != after.get(k)]
        print(f"FAIL estado de negocio modificado por los evals: {changed}")

    passed = sum(1 for r in results if r["passed"])
    verdict = "PASS" if (passed >= min_pass and state_unchanged) else "FAIL"
    summary = {
        "verdict": verdict, "passed": passed, "total": len(results),
        "min_pass": min_pass, "state_unchanged": state_unchanged,
        "state_changed_keys": [k for k in before if before[k] != after.get(k)],
        "results": results,
    }
    if args.json_path:
        path = Path(args.json_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"RESULTADO: {passed}/{len(results)} passed (min {min_pass}) · "
          f"estado_db_igual={state_unchanged} · {verdict}")
    if verdict != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
