"""Reportes en lenguaje natural (`report ask`, T52): LLM → SQL SOLO-LECTURA.

El LLM recibe SOLO el schema de las tablas permitidas (names + columns +
types vía PRAGMA; NUNCA datos), la pregunta y el contrato `<sql>…</sql>` +
`<answer>…</answer>`. Las guardas son **duras y en código** (sin confiar en
el LLM):

1. Solo una sentencia SELECT/WITH (sin `;` interior, sin comentarios ni
   keywords de escritura/PRAGMA/ATTACH…).
2. White-list explícita de tablas (`ALLOWED_TABLES`); nada de `sqlite_*`.
3. `LIMIT` obligatorio (se inyecta `LIMIT 200` si falta; se limita a 200).
4. Ejecución en conexión SQLite **read-only** con `set_authorizer` (solo
   SELECT/READ/FUNCTION sobre tablas de la white-list), timeout 10 s
   (progress handler) y row cap 200.

Si cualquier guarda falla → `ok=false, reason="sql_guard:<motivo>"` y la
sentencia NUNCA se ejecuta (la DB queda intacta).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import llm_cost as llm_cost_svc
from . import llm_extract as llm_svc
from .prompting import LANGUAGE_DIRECTIVE, detect_language, lang_name
from .core import money

# White-list explícita de tablas (T52). `categories`/`actions` se mantienen
# en la lista literal de la tarea aunque el esquema actual no tenga esas
# tablas (solo se incluyen las existentes en el prompt vía PRAGMA).
ALLOWED_TABLES = (
    "expenses", "inventory", "stores", "prices", "price_history",
    "goals", "categories", "receipts", "actions",
)
ALLOWED_TABLE_SET = frozenset(t.lower() for t in ALLOWED_TABLES)
ROW_CAP = 200
SAMPLE_SIZE = 20
QUERY_TIMEOUT = 10.0
LLM_TIMEOUT_DEFAULT = 120

FORBIDDEN_KEYWORDS = frozenset({
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "ATTACH", "DETACH",
    "PRAGMA", "VACUUM", "CREATE", "TRUNCATE", "REINDEX", "ANALYZE",
    "BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE", "TRANSACTION",
    "GRANT", "REVOKE", "LOAD_EXTENSION", "WRITEFILE", "READFILE",
    "FTS3_TOKENIZER", "INTO", "OUTFILE", "DUMPFILE", "EXPLAIN",
})
# `REPLACE()` es función SQL legítima; `REPLACE INTO` está prohibido.
FORBIDDEN_KEYWORDS_ALWAYS = FORBIDDEN_KEYWORDS - {"REPLACE"}
FORBIDDEN_FUNCTIONS = frozenset({
    "load_extension", "writefile", "readfile", "fts3_tokenizer", "edit",
    "eval",
})


class SqlGuardError(Exception):
    """Fallo de guarda SQL (nunca se ejecuta la sentencia)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Token:
    kind: str       # ident | string | number | punct
    value: str
    raw: str
    start: int
    end: int

    @property
    def upper(self) -> str:
        return self.value.upper()


def _tokenize(sql: str) -> list[Token]:
    """Tokenizador SQL conservador (strings, identificadores, números, signos).

    Rechaza comentarios (`--`, `/*`), placeholders y strings sin cerrar.
    """
    tokens: list[Token] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if sql.startswith("--", i) or sql.startswith("/*", i):
            raise SqlGuardError("comments_not_allowed")
        if ch == "'":
            j = i + 1
            buf: list[str] = []
            closed = False
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    j += 1
                    closed = True
                    break
                buf.append(sql[j])
                j += 1
            if not closed:
                raise SqlGuardError("unterminated_string")
            tokens.append(Token("string", "".join(buf), sql[i:j], i, j))
            i = j
            continue
        if ch in ('"', '`'):
            quote = ch
            j = i + 1
            buf = []
            closed = False
            while j < n:
                if sql[j] == quote:
                    if j + 1 < n and sql[j + 1] == quote:
                        buf.append(quote)
                        j += 2
                        continue
                    j += 1
                    closed = True
                    break
                buf.append(sql[j])
                j += 1
            if not closed:
                raise SqlGuardError("unterminated_identifier")
            tokens.append(Token("ident", "".join(buf), sql[i:j], i, j))
            i = j
            continue
        if ch == "[":
            j = sql.find("]", i + 1)
            if j < 0:
                raise SqlGuardError("unterminated_identifier")
            tokens.append(Token("ident", sql[i + 1:j], sql[i:j + 1], i, j + 1))
            i = j + 1
            continue
        if ch in ("?", "@", "$"):
            raise SqlGuardError("parameters_not_allowed")
        if ch == ":" and i + 1 < n and (sql[i + 1].isalpha() or sql[i + 1] == "_"):
            # placeholder :name; los literales de hora van entre comillas
            raise SqlGuardError("parameters_not_allowed")
        if ch.isdigit() or (ch == "." and i + 1 < n and sql[i + 1].isdigit()):
            j = i
            while j < n and (sql[j].isdigit() or sql[j] in ".eE+-"):
                # + / - solo tras e/E
                if sql[j] in "+-" and j > i and sql[j - 1] not in "eE":
                    break
                j += 1
            tokens.append(Token("number", sql[i:j], sql[i:j], i, j))
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            tokens.append(Token("ident", sql[i:j], sql[i:j], i, j))
            i = j
            continue
        tokens.append(Token("punct", ch, ch, i, i + 1))
        i += 1
    return tokens


def _skip_group(tokens: list[Token], open_idx: int) -> int:
    """Devuelve el índice justo después del ')' que cierra tokens[open_idx]='('."""
    if open_idx >= len(tokens) or tokens[open_idx].value != "(":
        raise SqlGuardError("malformed_parentheses")
    depth = 0
    i = open_idx
    while i < len(tokens):
        if tokens[i].value == "(":
            depth += 1
        elif tokens[i].value == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise SqlGuardError("malformed_parentheses")


def _parse_cte_names(tokens: list[Token]) -> tuple[set[str], int]:
    """Parsea `WITH [RECURSIVE] cte [(cols)] AS [NOT] [MATERIALIZED] (...)`,
    devuelve (nombres_cte, índice_del_SELECT_principal)."""
    ctes: set[str] = set()
    i = 1  # tras WITH
    if i < len(tokens) and tokens[i].upper == "RECURSIVE":
        i += 1
    if i >= len(tokens):
        raise SqlGuardError("invalid_cte")
    while i < len(tokens):
        if tokens[i].kind != "ident":
            raise SqlGuardError("invalid_cte")
        name = tokens[i].value.lower()
        ctes.add(name)
        i += 1
        if i < len(tokens) and tokens[i].value == "(":
            # lista de columnas opcional del CTE
            i = _skip_group(tokens, i)
        if i >= len(tokens) or tokens[i].upper != "AS":
            raise SqlGuardError("invalid_cte")
        i += 1
        if i < len(tokens) and tokens[i].upper == "NOT":
            i += 1
        if i < len(tokens) and tokens[i].upper == "MATERIALIZED":
            i += 1
        if i >= len(tokens) or tokens[i].value != "(":
            raise SqlGuardError("invalid_cte")
        i = _skip_group(tokens, i)
        if i < len(tokens) and tokens[i].value == ",":
            i += 1
            continue
        break
    if i >= len(tokens) or tokens[i].upper != "SELECT":
        raise SqlGuardError("not_select")
    return ctes, i


def _check_table(name: str, ctes: set[str]) -> None:
    low = name.lower()
    if low.startswith("sqlite_"):
        raise SqlGuardError(f"sqlite_internal:{low}")
    if low in ctes or low in ALLOWED_TABLE_SET:
        return
    raise SqlGuardError(f"table_not_allowed:{low}")


def _check_tables(tokens: list[Token], ctes: set[str]) -> None:
    """Comprueba tablas tras FROM/JOIN y en listas `FROM a, b` (depth-aware)."""
    depth = 0
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok.value == "(":
            depth += 1
        elif tok.value == ")":
            depth = max(0, depth - 1)
        if tok.kind == "ident" and tok.upper in ("FROM", "JOIN"):
            j = i + 1
            if j < n and tokens[j].value == "(":
                # subconsulta: sus tablas se revisan al seguir el scan
                i += 1
                continue
            if j < n and tokens[j].kind == "ident":
                if j + 1 < n and tokens[j + 1].value == ".":
                    raise SqlGuardError("schema_qualified_table")
                _check_table(tokens[j].value, ctes)
                if tok.upper == "FROM":
                    # lista de tablas separadas por comas al mismo nivel:
                    # FROM a x, b y [WHERE|GROUP|ORDER|...]
                    base_depth = depth
                    k = j + 1
                    d = depth
                    while k < n:
                        t2 = tokens[k]
                        if t2.value == "(":
                            d += 1
                        elif t2.value == ")":
                            if d == base_depth:
                                break
                            d -= 1
                        if d == base_depth:
                            if t2.kind == "ident" and t2.upper in (
                                    "WHERE", "GROUP", "ORDER", "HAVING",
                                    "LIMIT", "UNION", "INTERSECT", "EXCEPT",
                                    "WINDOW", "ON", "USING"):
                                break
                            if t2.value == ",":
                                k += 1
                                if k < n and tokens[k].value == "(":
                                    break
                                if k < n and tokens[k].kind == "ident":
                                    if k + 1 < n and tokens[k + 1].value == ".":
                                        raise SqlGuardError(
                                            "schema_qualified_table")
                                    _check_table(tokens[k].value, ctes)
                                continue
                        k += 1
        i += 1


def validate_sql(raw_sql: str) -> dict:
    """Guardas duras estáticas sobre el SQL del LLM.

    Devuelve `{sql, limit_injected, limit_clamped, ctes}` o lanza
    `SqlGuardError(reason)`. No toca la DB.
    """
    if raw_sql is None or not str(raw_sql).strip():
        raise SqlGuardError("empty_sql")
    sql = str(raw_sql).strip()
    # quitar fences markdown si el LLM las incluye dentro de <sql>
    if sql.startswith("```"):
        sql = re.sub(r"^```[a-zA-Z0-9_]*\s*\n?", "", sql)
        sql = re.sub(r"\n?```\s*$", "", sql).strip()
    if "\x00" in sql:
        raise SqlGuardError("nul_byte")
    # permitir un único ';' final; cualquier otro ';' es multi-sentencia
    if sql.endswith(";"):
        sql = sql[:-1].rstrip()
    if ";" in sql:
        raise SqlGuardError("multi_statement")
    tokens = _tokenize(sql)
    if not tokens:
        raise SqlGuardError("empty_sql")
    # keywords prohibidos (ignorando strings)
    for idx, tok in enumerate(tokens):
        if tok.kind != "ident":
            continue
        up = tok.upper
        if up == "REPLACE":
            nxt = tokens[idx + 1] if idx + 1 < len(tokens) else None
            if nxt is not None and nxt.value == "(":
                continue  # función replace(...)
            raise SqlGuardError("forbidden_keyword:REPLACE")
        if up in FORBIDDEN_KEYWORDS_ALWAYS:
            raise SqlGuardError(f"forbidden_keyword:{up}")
        if up.startswith("SQLITE_") or up.startswith("PRAGMA_"):
            raise SqlGuardError(f"sqlite_internal:{tok.value.lower()}")
    first = tokens[0].upper
    if first == "WITH":
        ctes, main_idx = _parse_cte_names(tokens)
        if main_idx >= len(tokens) or tokens[main_idx].upper != "SELECT":
            raise SqlGuardError("not_select")
    elif first == "SELECT":
        ctes = set()
    else:
        raise SqlGuardError("not_select")
    _check_tables(tokens, ctes)
    # LIMIT obligatorio (top-level) e inyección/cap 200
    depth = 0
    limit_idx = None
    for idx, tok in enumerate(tokens):
        if tok.value == "(":
            depth += 1
        elif tok.value == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and tok.kind == "ident" and tok.upper == "LIMIT":
            limit_idx = idx
    limit_injected = False
    limit_clamped = False
    if limit_idx is None:
        sql = sql + " LIMIT 200"
        limit_injected = True
    else:
        nxt = tokens[limit_idx + 1] if limit_idx + 1 < len(tokens) else None
        if nxt is not None and nxt.kind == "number" and re.fullmatch(r"\d+", nxt.value):
            val = int(nxt.value)
            if val > ROW_CAP or val < 0:
                sql = sql[:nxt.start] + str(ROW_CAP) + sql[nxt.end:]
                limit_clamped = True
    return {"sql": sql, "limit_injected": limit_injected,
            "limit_clamped": limit_clamped, "ctes": sorted(ctes)}


def schema_prompt(conn: sqlite3.Connection) -> str:
    """Schema de tablas permitidas (names + columns + types) vía PRAGMA.

    NUNCA lee datos: solo `sqlite_master` (existencia) y `PRAGMA table_info`.
    """
    lines: list[str] = []
    for table in ALLOWED_TABLES:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        if not row:
            continue
        cols = []
        for r in conn.execute(f'PRAGMA table_info("{table}")'):
            cname = r[1]
            ctype = r[2] or "ANY"
            cols.append(f"{cname} {ctype}")
        lines.append(f"{table}({', '.join(cols)})")
    return "\n".join(lines)


def build_prompt(question: str, schema: str) -> list[dict]:
    """OpenAI-compatible messages: schema (no data) + question + contract."""
    allowed_now = [t for t in ALLOWED_TABLES if f"{t}(" in schema]
    user_lang = detect_language(question)
    system = (
        "You are a household spending data analyst for GrocerClaw on SQLite. "
        "You receive ONLY the schema of the allowed tables (names, columns "
        "and types; NEVER data).\n\n"
        "SCHEMA (existing allowed tables):\n"
        + schema + "\n\n"
        "GOLDEN RULES:\n"
        "- Return a SINGLE SELECT (or WITH ... SELECT) in SQLite; no interior "
        "';'; no INSERT/UPDATE/DELETE/DROP/ALTER/ATTACH/PRAGMA/VACUUM/"
        "CREATE/REPLACE and no comments.\n"
        "- Use ONLY these tables: " + ", ".join(allowed_now) + ". "
        "NEVER sqlite_master or sqlite_* tables.\n"
        "- Include LIMIT (maximum 200) in the main query.\n"
        "- Real spend: expenses.status = 'active'. For monthly spend by "
        "category questions use strftime('%Y-%m', expenses.created_at) "
        "(consistent with goal status) and sum expenses.amount; for weeks / "
        "'this week' questions use the effective purchase date "
        "date(COALESCE((SELECT r.date FROM receipts r WHERE r.id = "
        "expenses.receipt_id), expenses.created_at)).\n"
        "- stores joins via expenses.store_id = stores.id; prices via "
        "prices.store_id = stores.id; price_history has store_id, product, "
        "price, unit, unit_price, at.\n"
        "- Answer EXACTLY in this format and nothing else:\n"
        "<sql>SELECT ... LIMIT 200</sql>\n"
        "<answer>One sentence in the user's language with the real figure "
        "(or 'no data')</answer>\n"
        + LANGUAGE_DIRECTIVE + " The incoming question is in "
        + lang_name(user_lang) + "."
    )
    user = (f"QUESTION: {question}\n\nRespond with <sql>...</sql> and "
            "<answer>...</answer>.")
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def build_payload(question: str, schema: str, model: str) -> dict:
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 900,
        "messages": build_prompt(question, schema),
    }
    if "qwen" in str(model).lower():
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    return payload


def _extract_content(resp: Any) -> str:
    if isinstance(resp, str):
        return resp
    if not isinstance(resp, dict):
        raise ValueError("respuesta LLM no es objeto/str")
    if resp.get("error"):
        raise RuntimeError(f"API error: {str(resp.get('error'))[:200]}")
    if "content" in resp and isinstance(resp["content"], str):
        return resp["content"]
    choices = resp.get("choices") or []
    if not choices:
        raise ValueError("respuesta sin choices")
    choice = choices[0]
    if choice.get("finish_reason") == "length":
        raise ValueError("finish_reason=length (respuesta truncada)")
    msg = choice.get("message") or {}
    content = msg.get("content")
    if not content or not str(content).strip():
        raise ValueError("respuesta sin content")
    return str(content)


def _extract_usage(resp: Any) -> dict | None:
    if isinstance(resp, dict) and isinstance(resp.get("usage"), dict):
        return resp["usage"]
    return None


def parse_llm_response(content: str) -> tuple[str, str]:
    """Extrae `<sql>…</sql>` y `<answer>…</answer>` del texto del LLM."""
    m_sql = re.search(r"<sql>\s*(.*?)\s*</sql>", content or "",
                      re.IGNORECASE | re.DOTALL)
    if not m_sql:
        raise SqlGuardError("missing_sql_tag")
    m_ans = re.search(r"<answer>\s*(.*?)\s*</answer>", content or "",
                      re.IGNORECASE | re.DOTALL)
    sql = m_sql.group(1).strip()
    answer = " ".join(m_ans.group(1).split()).strip() if m_ans else ""
    return sql, answer


def _jsonable(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, float):
        return float(value)
    return value


def _readonly_connection(conn: sqlite3.Connection) -> tuple[sqlite3.Connection, bool]:
    """Conexión SQLite read-only al mismo fichero (o fallback conn existente)."""
    path = None
    try:
        for r in conn.execute("PRAGMA database_list").fetchall():
            name = r[1] if not isinstance(r, sqlite3.Row) else r["name"]
            file_part = r[2] if not isinstance(r, sqlite3.Row) else r["file"]
            if name == "main" and file_part:
                path = file_part
    except sqlite3.Error:
        path = None
    if path:
        uri = "file:" + urllib.parse.quote(str(path)) + "?mode=ro"
        rconn = sqlite3.connect(uri, uri=True, timeout=2.0)
        rconn.row_factory = sqlite3.Row
        rconn.execute("PRAGMA query_only = ON")
        return rconn, True
    return conn, False


def _execute_guarded(conn: sqlite3.Connection, sql: str, ctes: list[str],
                     timeout: float = QUERY_TIMEOUT,
                     row_cap: int = ROW_CAP) -> dict:
    """Ejecuta SQL ya validado en conexión read-only + authorizer + timeout."""
    rconn, owned = _readonly_connection(conn)
    denied: dict[str, str | None] = {"table": None, "action": None}
    allowed_actions = {
        sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
        getattr(sqlite3, "SQLITE_RECURSIVE", 33),
    }
    cte_set = {c.lower() for c in ctes}

    def authorizer(action, arg1, arg2, dbname, source):
        if action == sqlite3.SQLITE_READ:
            table = str(arg1 or "").lower()
            if table in ALLOWED_TABLE_SET or table in cte_set:
                return sqlite3.SQLITE_OK
            denied["table"] = table
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            fname = str(arg2 or arg1 or "").lower()
            if fname.startswith("sqlite_") or fname in FORBIDDEN_FUNCTIONS:
                denied["action"] = f"function:{fname}"
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action in allowed_actions:
            return sqlite3.SQLITE_OK
        denied["action"] = f"action:{action}"
        return sqlite3.SQLITE_DENY

    started = time.monotonic()
    deadline = started + float(timeout)
    timed_out = {"v": False}

    def progress():
        if time.monotonic() > deadline:
            timed_out["v"] = True
            return 1
        return 0

    try:
        rconn.set_authorizer(authorizer)
        rconn.set_progress_handler(progress, 1000)
        try:
            cur = rconn.execute(sql)
            fetched = cur.fetchmany(int(row_cap) + 1)
        except sqlite3.DatabaseError as exc:
            msg = str(exc)
            if timed_out["v"] or "interrupted" in msg.lower():
                raise SqlGuardError("timeout") from None
            if denied["table"] is not None:
                raise SqlGuardError(
                    f"table_not_allowed:{denied['table']}") from None
            if denied["action"] is not None:
                raise SqlGuardError(
                    f"forbidden_{denied['action']}") from None
            raise RuntimeError(f"sql_error:{msg[:220]}") from None
        truncated = len(fetched) > int(row_cap)
        rows = fetched[:int(row_cap)]
        cols = ([d[0] for d in (cur.description or [])])
        out_rows = []
        for r in rows:
            if isinstance(r, sqlite3.Row):
                out_rows.append({k: _jsonable(r[k]) for k in r.keys()})
            else:
                out_rows.append({cols[i]: _jsonable(v)
                                 for i, v in enumerate(r)})
        return {"rows": out_rows, "truncated": truncated,
                "columns": cols, "query_ms": round((time.monotonic() - started) * 1000)}
    finally:
        try:
            rconn.set_progress_handler(None, 0)
        except Exception:
            pass
        if owned:
            rconn.close()


def _fmt_answer_value(value: Any, lang: str = "es") -> str:
    if isinstance(value, bool):
        if lang == "en":
            return "yes" if value else "no"
        return "sí" if value else "no"
    if isinstance(value, float):
        txt = f"{value:.2f}".rstrip("0").rstrip(".")
        if value != int(value) and len(txt.split(".")[-1]) == 1:
            txt = f"{value:.2f}"
        return txt.replace(".", ".") if lang == "en" else txt.replace(".", ",")
    if isinstance(value, int):
        return str(value)
    if value is None:
        return "null"
    return str(value)


def _answer_from_rows(rows: list[dict], lang: str = "es") -> str:
    """Deterministic factual answer built from the real rows (ES or EN)."""
    if not rows:
        return ("No results for the query." if lang == "en"
                else "Sin resultados para la consulta.")
    if len(rows) == 1:
        r = rows[0]
        parts = [f"{k}: {_fmt_answer_value(v, lang)}" for k, v in r.items()]
        lead = "Result: " if lang == "en" else "Resultado: "
        return lead + " · ".join(parts)
    parts = []
    for r in rows[:3]:
        vals = list(r.items())
        if len(vals) == 2:
            parts.append(f"{vals[0][1]} = {_fmt_answer_value(vals[1][1], lang)}")
        else:
            parts.append(", ".join(f"{k}={_fmt_answer_value(v, lang)}"
                                   for k, v in vals))
    if lang == "en":
        extra = f" (+{len(rows) - 3} more)" if len(rows) > 3 else ""
        return f"{len(rows)} results: " + "; ".join(parts) + extra + "."
    extra = f" (+{len(rows) - 3} más)" if len(rows) > 3 else ""
    return f"{len(rows)} resultados: " + "; ".join(parts) + extra + "."


_NUM_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


def _nums_in(text: str) -> set[float]:
    out: set[float] = set()
    for m in _NUM_RE.findall(str(text or "")):
        try:
            out.add(float(m.replace(",", ".")))
        except ValueError:
            pass
    return out


def _row_numbers(rows: list[dict]) -> set[float]:
    nums: set[float] = set()
    for r in rows:
        for v in r.values():
            if isinstance(v, bool) or v is None:
                continue
            if isinstance(v, (int, float)):
                nums.add(float(v))
            else:
                nums |= _nums_in(str(v))
    return nums


def _answer_is_consistent(answer: str, rows: list[dict], question: str) -> bool:
    """Heurística para detectar respuestas del LLM que contradicen las filas."""
    ans = (answer or "").strip()
    if not ans:
        return False
    low = ans.casefold()
    row_nums = _row_numbers(rows)
    if rows and any(abs(n) > 1e-9 for n in row_nums):
        if any(p in low for p in ("sin datos", "no hay datos", "no se encontr",
                                  "sin resultados", "no existe", "no data",
                                  "no results", "no rows", "no records",
                                  "nothing found", "none found")):
            return False
    if rows and row_nums:
        ans_nums = _nums_in(ans) - _nums_in(question)
        if ans_nums:
            matched = any(abs(a - r) <= 0.05 for a in ans_nums for r in row_nums)
            if not matched:
                return False
    return True


def report_ask(conn: sqlite3.Connection, question: str, *,
               base_url: str | None = None, model: str | None = None,
               timeout: int | None = None, api_key: str | None = None,
               transport=None, query_timeout: float = QUERY_TIMEOUT,
               row_cap: int = ROW_CAP, sample_size: int = SAMPLE_SIZE) -> dict:
    """Pregunta en lenguaje natural → SQL solo lectura con guardas duras.

    Salida: `{question, sql, rows: {n, sample, truncated}, n, sample,
    answer, generated_by, model, latency_ms, ok}` (+ `reason`, `action`,
    `env` en error). La API key nunca se imprime ni se incluye.
    """
    started = time.time()
    q = " ".join(str(question or "").split())
    if not q:
        raise ValueError("La pregunta no puede estar vacía")
    base = (base_url if base_url is not None
            else os.environ.get("GROCERCLAW_LLM_URL") or "").strip()
    mdl = (model or os.environ.get("GROCERCLAW_LLM_MODEL")
           or llm_svc.DEFAULT_MODEL).strip()
    llm_timeout = int(timeout or os.environ.get("GROCERCLAW_LLM_TIMEOUT",
                                                LLM_TIMEOUT_DEFAULT))
    key = llm_svc.resolve_api_key(api_key)
    out: dict[str, Any] = {
        "question": q,
        "sql": None,
        "rows": {"n": 0, "sample": [], "truncated": False},
        "n": 0,
        "sample": [],
        "answer": None,
        "generated_by": None,
        "model": mdl,
        "latency_ms": 0,
        "ok": False,
        "reason": None,
        "executed": False,
    }
    if not base:
        out["reason"] = "no_llm"
        out["action"] = (
            f"export GROCERCLAW_LLM_URL={llm_svc.DEFAULT_BASE_URL} "
            f"GROCERCLAW_LLM_MODEL={llm_svc.DEFAULT_MODEL}")
        out["env"] = {"GROCERCLAW_LLM_URL": llm_svc.DEFAULT_BASE_URL,
                      "GROCERCLAW_LLM_MODEL": llm_svc.DEFAULT_MODEL}
        out["latency_ms"] = round((time.time() - started) * 1000)
        return out

    schema = schema_prompt(conn)
    payload = build_payload(q, schema, mdl)
    out["generated_by"] = "llm"
    try:
        if transport is None:
            def transport(url, body, t):
                if key:
                    return llm_svc._post_json(url, body, t, api_key=key)
                return llm_svc._post_json(url, body, t)
        resp = transport(base, payload, llm_timeout)
        content = _extract_content(resp)
        usage = _extract_usage(resp)
        if usage is not None:
            try:
                rec = llm_cost_svc.record_usage(
                    conn, llm_cost_svc.REPORT_ASK_KIND,
                    {"question": q[:300], "source": "report_ask"},
                    usage=usage, model=mdl, base_url=base)
                if rec:
                    out["tokens_in"] = rec["tokens_in"]
                    out["tokens_out"] = rec["tokens_out"]
                    out["tokens_total"] = ((rec["tokens_in"] or 0)
                                           + (rec["tokens_out"] or 0))
                    out["cost_usd"] = rec["cost_usd"]
                    out["usage_action_log_id"] = rec["action_log_id"]
            except Exception as exc:  # no romper la consulta por el registro
                out["usage_record_error"] = f"{type(exc).__name__}: {exc}"
        try:
            candidate_sql, answer = parse_llm_response(content)
        except SqlGuardError as exc:
            out["reason"] = f"sql_guard:{exc.reason}"
            out["answer"] = None
            out["latency_ms"] = round((time.time() - started) * 1000)
            return out
        out["sql"] = candidate_sql
        out["answer"] = answer
        try:
            validated = validate_sql(candidate_sql)
        except SqlGuardError as exc:
            out["reason"] = f"sql_guard:{exc.reason}"
            out["latency_ms"] = round((time.time() - started) * 1000)
            return out
        final_sql = validated["sql"]
        out["sql"] = final_sql
        try:
            res = _execute_guarded(conn, final_sql, validated["ctes"],
                                   timeout=query_timeout, row_cap=row_cap)
        except SqlGuardError as exc:
            out["reason"] = f"sql_guard:{exc.reason}"
            out["latency_ms"] = round((time.time() - started) * 1000)
            return out
        rows = res["rows"]
        sample = rows[:max(0, int(sample_size))]
        out["rows"] = {"n": len(rows), "sample": sample,
                       "truncated": res["truncated"]}
        out["n"] = len(rows)
        out["sample"] = sample
        out["llm_answer"] = answer
        if not _answer_is_consistent(answer, rows, q):
            out["answer"] = _answer_from_rows(rows, detect_language(q))
            out["answer_source"] = "rows"
        else:
            out["answer_source"] = "llm"
        out["executed"] = True
        out["ok"] = True
        out["latency_ms"] = round((time.time() - started) * 1000)
        return out
    except SqlGuardError as exc:
        out["reason"] = f"sql_guard:{exc.reason}"
        out["latency_ms"] = round((time.time() - started) * 1000)
        return out
    except Exception as exc:
        out["reason"] = f"llm_error:{type(exc).__name__}:{str(exc)[:180]}"
        out["latency_ms"] = round((time.time() - started) * 1000)
        return out


ask = report_ask
