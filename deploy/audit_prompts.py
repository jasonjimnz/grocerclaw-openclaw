#!/usr/bin/env python3
"""Ciclo 2 — auditoria de prompts del asistente (F0/F1).

Enumera TODOS los prompts del asistente:
  - persona/workspace: deploy/SOUL.md, deploy/AGENTS.md
  - skills: skills/*/SKILL.md
  - prompts LLM en grocerclaw/**/*.py (SYSTEM_PROMPT, mensajes role system/user,
    build_prompt, _flyer_user_prompt, _text_messages/_vision_messages, prompt=)

Uso:
  python3 deploy/audit_prompts.py            # tabla markdown + cobertura
  python3 deploy/audit_prompts.py --write docs/auditoria_prompts.md
  python3 deploy/audit_prompts.py --check    # falla si algun prompt no esta en ingles
  python3 deploy/audit_prompts.py --json     # inventario en JSON

El gate de cobertura compara el inventario contra los matches de PROMPT_GREP
en grocerclaw/**/*.py: diferencia debe ser 0.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PROMPT_GREP = re.compile(
    r"SYSTEM_PROMPT|TEXT_SYSTEM_PROMPT|AUDIO_SYSTEM_PROMPT|build_prompt"
    r"|_flyer_user_prompt|_text_messages|_vision_messages"
    r'|"role":\s*"(?:system|user)"|"messages":|\bprompt\s*=\s*\(')

ES_WORDS = set("""
de la el en que y los las un una para con no del se al es son por como mas
pero si ya cuando donde este esta estos estas ese esa eso lo le su sus tus mi
mis te tu nosotros usar usa ejecuta devuelve responde muestra pregunta
confirma antes tras solo cada desde hasta entre sobre tambien tampoco nunca
siempre eres hablas tienes puedes debes nunca jamas recuerda indica avisa
datos recibo producto productos precio precios tienda tiendas lista compra
gastos objetivo objetivos alertas inventario caduca caducan proximos reglas
obligatorias devuelve unicamente valido sin markdown texto fuera contrato
exacto importe unidad unidades cantidad cantidades segun cuando usuarios
usuario mensaje entrante idioma espanol ingles traducir nombres marcas
""".split())
EN_WORDS = set("""
the and to of in is are for with you your this that it on be as not or from
by at an a will must do does use using return only when if then than them they
their there here what which who how all any can into has have was were but so
yes no language respond user s message incoming never mix one reply translate
product products names brand brands store stores string strings preserve
exactly written written do not if recipe recipes inventory missing uses
servings note rules mandatory quantity price prices receipt receipt total
contract exact valid json markdown outside text rules schema question answer
database tables table columns types allowed query select limit active
""".split())


def detect_language(text: str) -> str:
    low = " " + re.sub(r"[^a-zA-ZáéíóúüñÁÉÍÓÚÜÑ ]+", " ", str(text or "")).lower() + " "
    low = (low.replace("á", "a").replace("é", "e").replace("í", "i")
              .replace("ó", "o").replace("ú", "u").replace("ü", "u")
              .replace("ñ", "n"))
    toks = low.split()
    es = sum(1 for t in toks if t in ES_WORDS)
    en = sum(1 for t in toks if t in EN_WORDS)
    if es == 0 and en == 0:
        return "neutral"
    if en >= max(3, es * 2) or (es == 0 and en > 0):
        return "en"
    if es >= max(3, en * 2) or (en == 0 and es > 0):
        return "es"
    return "mixed"


def _join_literal(node, consts: dict | None = None) -> str:
    """Texto aproximado de un nodo string/f-string/JoinedStr."""
    if consts and isinstance(node, ast.Name) and node.id in consts:
        return consts[node.id]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        out = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                out.append(v.value)
            elif isinstance(v, ast.FormattedValue):
                out.append(" " + _join_literal(v.value, consts) + " ")
        return "".join(out)
    if isinstance(node, (ast.List, ast.Tuple)):
        return " ".join(_join_literal(e, consts) for e in node.elts)
    if isinstance(node, ast.Dict):
        return " ".join(_join_literal(v, consts) for v in node.values)
    return ""


def _span(node) -> tuple[int, int]:
    return (int(getattr(node, "lineno", 0)),
            int(getattr(node, "end_lineno", getattr(node, "lineno", 0))))


def _prompt_kind(rel: str) -> str:
    name = Path(rel).name
    if name == "SOUL.md":
        return "persona"
    if name == "AGENTS.md":
        return "workspace"
    if "/skills/" in rel or rel.startswith("skills/"):
        return "skill"
    if name == "llm_extract.py":
        return "extraccion-recibo"
    if name == "voice.py":
        return "extraccion-voz"
    if name == "nl_report.py":
        return "reporte-nl"
    if name == "recipes.py":
        return "receta"
    if name == "flyers.py":
        return "extraccion-folleto"
    return "otro"


def _visible(rel: str, kind: str) -> str:
    name = Path(rel).name
    if name in ("SOUL.md", "AGENTS.md", "SKILL.md"):
        return "s (guia respuestas)"
    if name in ("nl_report.py", "recipes.py"):
        return "s (texto LLM)"
    if name == "flyers.py":
        return "s (notas/datos)"
    if name in ("llm_extract.py", "voice.py"):
        return "n (JSON extraccion)"
    return "n"


def _file_entry(rel: str, text: str) -> dict:
    lines = text.splitlines()
    # frontmatter de skills: el cuerpo empieza tras el segundo '---'
    start = 1
    if text.startswith("---\n"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            start = text[: len(parts[0]) + 3 + len(parts[1]) + 3].count("\n") + 1
            # body language = desde start
    body = "\n".join(lines[start - 1:])
    return {
        "file": rel, "line": start, "end_line": len(lines),
        "lang": detect_language(body), "kind": _prompt_kind(rel),
        "visible": _visible(rel, _prompt_kind(rel)),
        "name": Path(rel).stem, "lines_cover": (start, len(lines)),
        "sample": " | ".join(l.strip() for l in lines[start - 1: start + 1])[:140],
    }


def _py_entries(rel: str, source: str) -> list[dict]:
    tree = ast.parse(source)
    out: list[dict] = []
    consts: dict[str, str] = {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and isinstance(n.value, (ast.Constant, ast.JoinedStr)):
            txt = _join_literal(n.value)
            if txt:
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        consts[t.id] = txt

    def add(node, name, lines_text, note=""):
        s, e = _span(node)
        kind = _prompt_kind(rel)
        out.append({
            "file": rel, "line": s, "end_line": e,
            "lang": detect_language(lines_text),
            "kind": kind, "visible": _visible(rel, kind),
            "name": name, "lines_cover": (s, e),
            "sample": " ".join(str(lines_text).split())[:140],
            "note": note,
        })

    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            val = node.value
            for nm in names:
                if "PROMPT" in nm.upper() or nm == "prompt":
                    add(node, nm, _join_literal(val, consts), "asignacion prompt")
        elif isinstance(node, ast.Dict):
            keys = []
            for k in node.keys:
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    keys.append(k.value)
            if "role" in keys and "content" in keys:
                role = None
                content = None
                for k, v in zip(node.keys, node.values):
                    if isinstance(k, ast.Constant) and isinstance(k.value, str):
                        if k.value == "role":
                            role = _join_literal(v)
                        elif k.value == "content":
                            content = v
                add(node, f"role:{role}", _join_literal(content, consts), "mensaje chat")
            elif "messages" in keys:
                text = " ".join(_join_literal(v.value) if isinstance(v, ast.keyword) else "" for v in [])
                add(node, "payload:messages",
                    " ".join(_join_literal(v, consts) for k, v in zip(node.keys, node.values)
                             if isinstance(k, ast.Constant) and k.value == "messages"),
                    "payload messages")
        elif isinstance(node, ast.FunctionDef) and (
                "prompt" in node.name.lower()
                or node.name in ("_vision_messages", "_text_messages")):
            strings = [_join_literal(n, consts) for n in ast.walk(node)
                       if isinstance(n, (ast.Constant, ast.JoinedStr))
                       and (isinstance(n, ast.JoinedStr) or
                            (isinstance(n, ast.Constant) and isinstance(n.value, str)))]
            add(node, node.name, " ".join(strings), "funcion prompt")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and \
                node.func.id in ("_text_messages", "_vision_messages", "build_prompt"):
            strings = [_join_literal(a, consts) for a in node.args] + \
                      [_join_literal(k.value, consts) for k in node.keywords]
            add(node, node.func.id, " ".join(strings), "llamada prompt")
    return out


def build_inventory() -> dict:
    entries: list[dict] = []
    # 1) persona/workspace/skills
    for rel in ("deploy/SOUL.md", "deploy/AGENTS.md"):
        p = ROOT / rel
        if p.is_file():
            entries.append(_file_entry(rel, p.read_text(encoding="utf-8")))
    for p in sorted((ROOT / "skills").glob("*/SKILL.md")):
        rel = str(p.relative_to(ROOT))
        entries.append(_file_entry(rel, p.read_text(encoding="utf-8")))
    # 2) python prompts
    for p in sorted((ROOT / "grocerclaw").rglob("*.py")):
        rel = str(p.relative_to(ROOT))
        entries.extend(_py_entries(rel, p.read_text(encoding="utf-8")))
    # 3) coverage vs grep
    grep_hits: list[dict] = []
    for p in sorted((ROOT / "grocerclaw").rglob("*.py")):
        rel = str(p.relative_to(ROOT))
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if PROMPT_GREP.search(line):
                grep_hits.append({"file": rel, "line": i, "text": line.strip()[:160]})
    covered = []
    uncovered = []
    for h in grep_hits:
        ok = any(e["file"] == h["file"] and e["lines_cover"][0] <= h["line"] <= e["lines_cover"][1]
                 for e in entries)
        (covered if ok else uncovered).append(h)
    return {
        "entries": entries,
        "grep_hits": grep_hits,
        "covered": covered,
        "uncovered": uncovered,
        "diff": len(uncovered),
        "grep_count": len(grep_hits),
        "covered_count": len(covered),
        "non_english": [e for e in entries if e["lang"] != "en" and e["kind"] != "neutral"],
        "by_file": {},
    }


def to_markdown(data: dict) -> str:
    lines = [
        "# Auditoria de prompts del asistente (Ciclo 2 — F0)",
        "",
        "Inventario cerrado de TODOS los prompts del asistente: persona/workspace,",
        "9 skills y cada prompt LLM en `grocerclaw/**/*.py`. Generado por",
        "`deploy/audit_prompts.py` (re-ejecutable; el gate de cobertura compara",
        "contra `PROMPT_GREP` en `grocerclaw/**/*.py`).",
        "",
        "## Cobertura del grep (gate F0)",
        "",
        f"- `PROMPT_GREP`: `SYSTEM_PROMPT|TEXT_SYSTEM_PROMPT|AUDIO_SYSTEM_PROMPT|build_prompt|"
        "_flyer_user_prompt|_text_messages|_vision_messages|\"role\": \"(system|user)\"|"
        "\"messages\":|prompt = (`",
        f"- matches del grep en `grocerclaw/**/*.py`: **{data['grep_count']}**",
        f"- matches cubiertos por el inventario: **{data['covered_count']}**",
        f"- **diferencia (sin cubrir): {data['diff']}**",
        f"- ficheros de prompt (persona/skills): **{len([e for e in data['entries'] if e['line'] == e['lines_cover'][0] and e['kind'] in ('persona','workspace','skill')])}** (2 persona/workspace + 9 skills)",
        f"- entradas totales de prompt en `.py`: **{len([e for e in data['entries'] if e['file'].endswith('.py')])}**",
        "",
        "## Tabla (archivo, linea, idioma actual, tipo, visible-para-usuario)",
        "",
        "| Archivo | Linea(s) | Idioma | Tipo | Visible | Nombre / muestra |",
        "|---|---|---|---|---|---|",
    ]
    for e in data["entries"]:
        span = f"{e['line']}-{e['lines_cover'][1]}" if e["lines_cover"][1] != e["line"] else str(e["line"])
        sample = str(e.get("sample") or "").replace("|", "\\|").replace("\n", " ")[:110]
        lines.append(
            f"| `{e['file']}` | {span} | {e['lang']} | {e['kind']} | {e['visible']} | "
            f"`{e['name']}` {sample} |")
    lines += [
        "",
        "## Matches del grep (trazabilidad 1:1)",
        "",
        "| # | Archivo:linea | Linea |",
        "|---|---|---|",
    ]
    for i, h in enumerate(data["grep_hits"], 1):
        lines.append(f"| {i} | `{h['file']}:{h['line']}` | `{h['text'].replace('|', '\\|')}` |")
    lines += [
        "",
        "## Notas",
        "",
        "- `doctor.py` fue escaneado: **0 prompts LLM** (solo diagnosticos/avisos de texto).",
        "- `deploy/AGENTS.md` es contexto de workspace (instrucciones para el agente),",
        "  se incluye como prompt de tipo `workspace`.",
        "- Los mensajes de error/accion y salidas de datos deterministas (p. ej.",
        "  `FLYER_NOTE`, nombres de categoria, `digest.text`) NO son prompts LLM: el",
        "  contrato de idioma es una capa de prompt (DESIGN §8), no de datos.",
        "- Preguntas de usuario de los evals (`evals/golden/*.json`) son entradas de",
        "  prueba (no prompts del asistente) y se auditan en F3 (bilingues EN/ES).",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Auditoria de prompts GrocerClaw (Ciclo 2)")
    parser.add_argument("--write", default=None, help="Escribir el markdown en este fichero")
    parser.add_argument("--json", action="store_true", help="Imprimir inventario JSON")
    parser.add_argument("--check", action="store_true",
                        help="Gate F1: falla si hay prompts no-ingleses o cobertura != 0")
    parser.add_argument("--report-language", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    data = build_inventory()
    md = to_markdown(data)
    if args.write:
        p = ROOT / args.write if not Path(args.write).is_absolute() else Path(args.write)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, encoding="utf-8")
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif not args.write:
        print(md if not args.check else "")
    if args.check:
        bad = [e for e in data["entries"] if e["lang"] in ("es", "mixed")]
        ok = data["diff"] == 0 and not bad
        print(f"coverage: grep={data['grep_count']} covered={data['covered_count']} diff={data['diff']}")
        for e in bad:
            print(f"NON-EN {e['file']}:{e['line']} ({e['lang']}) {e['name']}: {e['sample'][:90]}")
        print(f"non-english prompts: {len(bad)}; gate: {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    if not args.write:
        print(f"coverage: grep={data['grep_count']} covered={data['covered_count']} diff={data['diff']}")
        return 0 if data["diff"] == 0 else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
