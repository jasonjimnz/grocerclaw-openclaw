# Auditoria de prompts del asistente (Ciclo 2 — F0)

Inventario cerrado de TODOS los prompts del asistente: persona/workspace,
9 skills y cada prompt LLM en `grocerclaw/**/*.py`. Generado por
`deploy/audit_prompts.py` (re-ejecutable; el gate de cobertura compara
contra `PROMPT_GREP` en `grocerclaw/**/*.py`).

## Cobertura del grep (gate F0)

- `PROMPT_GREP`: `SYSTEM_PROMPT|TEXT_SYSTEM_PROMPT|AUDIO_SYSTEM_PROMPT|build_prompt|_flyer_user_prompt|_text_messages|_vision_messages|"role": "(system|user)"|"messages":|prompt = (`
- matches del grep en `grocerclaw/**/*.py`: **44**
- matches cubiertos por el inventario: **44**
- **diferencia (sin cubrir): 0**
- ficheros de prompt (persona/skills): **11** (2 persona/workspace + 9 skills)
- entradas totales de prompt en `.py`: **44**

## Tabla (archivo, linea, idioma actual, tipo, visible-para-usuario)

| Archivo | Linea(s) | Idioma | Tipo | Visible | Nombre / muestra |
|---|---|---|---|---|---|
| `deploy/SOUL.md` | 1-57 | en | persona | s (guia respuestas) | `SOUL` # SOUL.md — GrocerClaw 🦞🛒 \|  |
| `deploy/AGENTS.md` | 1-34 | en | workspace | s (guia respuestas) | `AGENTS` # AGENTS.md — GrocerClaw Workspace \|  |
| `skills/expenses/SKILL.md` | 12-298 | en | skill | s (guia respuestas) | `SKILL` --- \|  |
| `skills/flyers/SKILL.md` | 12-101 | en | skill | s (guia respuestas) | `SKILL` --- \|  |
| `skills/inventory/SKILL.md` | 12-89 | en | skill | s (guia respuestas) | `SKILL` --- \|  |
| `skills/receipts/SKILL.md` | 12-240 | en | skill | s (guia respuestas) | `SKILL` --- \|  |
| `skills/recipes/SKILL.md` | 17-87 | en | skill | s (guia respuestas) | `SKILL` --- \|  |
| `skills/reports/SKILL.md` | 25-224 | en | skill | s (guia respuestas) | `SKILL` --- \|  |
| `skills/shopping/SKILL.md` | 12-203 | en | skill | s (guia respuestas) | `SKILL` --- \|  |
| `skills/stores/SKILL.md` | 12-145 | en | skill | s (guia respuestas) | `SKILL` --- \|  |
| `skills/voice/SKILL.md` | 19-95 | en | skill | s (guia respuestas) | `SKILL` --- \|  |
| `grocerclaw/services/flyers.py` | 42-56 | neutral | extraccion-folleto | s (notas/datos) | `SYSTEM_PROMPT`  |
| `grocerclaw/services/flyers.py` | 341-347 | en | extraccion-folleto | s (notas/datos) | `_flyer_user_prompt` Today's date: . Extract the flyer from and reply ONLY with the contract JSON. Today's date: . Extract the flye |
| `grocerclaw/services/flyers.py` | 350-363 | en | extraccion-folleto | s (notas/datos) | `_vision_messages` data: ;base64, image/jpeg image/png ascii data: ;base64, role content system role content user .jpg .jpeg type |
| `grocerclaw/services/flyers.py` | 366-373 | en | extraccion-folleto | s (notas/datos) | `_text_messages` role content system role content user FLYER TEXT: this text ( ) this text ( ) |
| `grocerclaw/services/flyers.py` | 322-327 | neutral | extraccion-folleto | s (notas/datos) | `payload:messages`  |
| `grocerclaw/services/flyers.py` | 357 | neutral | extraccion-folleto | s (notas/datos) | `role:system`  |
| `grocerclaw/services/flyers.py` | 358-362 | en | extraccion-folleto | s (notas/datos) | `role:user` text image_url |
| `grocerclaw/services/flyers.py` | 369 | neutral | extraccion-folleto | s (notas/datos) | `role:system`  |
| `grocerclaw/services/flyers.py` | 370-372 | neutral | extraccion-folleto | s (notas/datos) | `role:user`  |
| `grocerclaw/services/flyers.py` | 586 | en | extraccion-folleto | s (notas/datos) | `_text_messages` the flyer PDF |
| `grocerclaw/services/flyers.py` | 601 | neutral | extraccion-folleto | s (notas/datos) | `_vision_messages`  |
| `grocerclaw/services/flyers.py` | 611 | en | extraccion-folleto | s (notas/datos) | `_text_messages` the photo OCR |
| `grocerclaw/services/llm_extract.py` | 106-116 | neutral | extraccion-recibo | n (JSON extraccion) | `SYSTEM_PROMPT`  |
| `grocerclaw/services/llm_extract.py` | 352-362 | en | extraccion-recibo | n (JSON extraccion) | `payload:messages` system user |
| `grocerclaw/services/llm_extract.py` | 375-386 | en | extraccion-recibo | n (JSON extraccion) | `payload:messages` system user |
| `grocerclaw/services/llm_extract.py` | 416-429 | en | extraccion-recibo | n (JSON extraccion) | `payload:messages` system user text Receipt photo: extract the store, date, currency, paid total and every line item with product |
| `grocerclaw/services/llm_extract.py` | 439-453 | en | extraccion-recibo | n (JSON extraccion) | `payload:messages` system user text image_url |
| `grocerclaw/services/llm_extract.py` | 357 | neutral | extraccion-recibo | n (JSON extraccion) | `role:system`  |
| `grocerclaw/services/llm_extract.py` | 358-359 | neutral | extraccion-recibo | n (JSON extraccion) | `role:user`  |
| `grocerclaw/services/llm_extract.py` | 380 | neutral | extraccion-recibo | n (JSON extraccion) | `role:system`  |
| `grocerclaw/services/llm_extract.py` | 381-384 | neutral | extraccion-recibo | n (JSON extraccion) | `role:user`  |
| `grocerclaw/services/llm_extract.py` | 421 | neutral | extraccion-recibo | n (JSON extraccion) | `role:system`  |
| `grocerclaw/services/llm_extract.py` | 422-426 | en | extraccion-recibo | n (JSON extraccion) | `role:user` text Receipt photo: extract the store, date, currency, paid total and every line item with product, qty, unit, |
| `grocerclaw/services/llm_extract.py` | 444 | neutral | extraccion-recibo | n (JSON extraccion) | `role:system`  |
| `grocerclaw/services/llm_extract.py` | 445-451 | en | extraccion-recibo | n (JSON extraccion) | `role:user` text image_url |
| `grocerclaw/services/nl_report.py` | 365-383 | en | reporte-nl | s (texto LLM) | `schema_prompt` Schema de tablas permitidas (names + columns + types) vía PRAGMA. NUNCA lee datos: solo `sqlite_master` (exist |
| `grocerclaw/services/nl_report.py` | 386-424 | en | reporte-nl | s (texto LLM) | `build_prompt` OpenAI-compatible messages: schema (no data) + question + contract. QUESTION: Respond with <sql>...</sql> and  |
| `grocerclaw/services/nl_report.py` | 428-433 | neutral | reporte-nl | s (texto LLM) | `payload:messages`  |
| `grocerclaw/services/nl_report.py` | 422 | neutral | reporte-nl | s (texto LLM) | `role:system`  |
| `grocerclaw/services/nl_report.py` | 423 | neutral | reporte-nl | s (texto LLM) | `role:user`  |
| `grocerclaw/services/nl_report.py` | 432 | neutral | reporte-nl | s (texto LLM) | `build_prompt`  |
| `grocerclaw/services/recipes.py` | 42-64 | neutral | receta | s (texto LLM) | `SYSTEM_PROMPT`  |
| `grocerclaw/services/recipes.py` | 255-268 | en | receta | s (texto LLM) | `payload:messages` system user |
| `grocerclaw/services/recipes.py` | 260 | neutral | receta | s (texto LLM) | `role:system`  |
| `grocerclaw/services/recipes.py` | 261-266 | neutral | receta | s (texto LLM) | `role:user`  |
| `grocerclaw/services/voice.py` | 51-69 | neutral | extraccion-voz | n (JSON extraccion) | `TEXT_SYSTEM_PROMPT`  |
| `grocerclaw/services/voice.py` | 71-88 | neutral | extraccion-voz | n (JSON extraccion) | `AUDIO_SYSTEM_PROMPT`  |
| `grocerclaw/services/voice.py` | 334-337 | neutral | extraccion-voz | n (JSON extraccion) | `prompt`  |
| `grocerclaw/services/voice.py` | 305-312 | en | extraccion-voz | n (JSON extraccion) | `payload:messages` system user |
| `grocerclaw/services/voice.py` | 338-348 | en | extraccion-voz | n (JSON extraccion) | `payload:messages` system user text input_audio |
| `grocerclaw/services/voice.py` | 308 | neutral | extraccion-voz | n (JSON extraccion) | `role:system`  |
| `grocerclaw/services/voice.py` | 309-310 | neutral | extraccion-voz | n (JSON extraccion) | `role:user`  |
| `grocerclaw/services/voice.py` | 341 | neutral | extraccion-voz | n (JSON extraccion) | `role:system`  |
| `grocerclaw/services/voice.py` | 342-346 | en | extraccion-voz | n (JSON extraccion) | `role:user` text input_audio |

## Matches del grep (trazabilidad 1:1)

| # | Archivo:linea | Linea |
|---|---|---|
| 1 | `grocerclaw/services/flyers.py:42` | `SYSTEM_PROMPT = (` |
| 2 | `grocerclaw/services/flyers.py:326` | `"messages": messages,` |
| 3 | `grocerclaw/services/flyers.py:341` | `def _flyer_user_prompt(context_note: str, today_iso: str,` |
| 4 | `grocerclaw/services/flyers.py:350` | `def _vision_messages(image_path: Path, today_iso: str,` |
| 5 | `grocerclaw/services/flyers.py:357` | `{"role": "system", "content": SYSTEM_PROMPT},` |
| 6 | `grocerclaw/services/flyers.py:358` | `{"role": "user", "content": [` |
| 7 | `grocerclaw/services/flyers.py:359` | `{"type": "text", "text": _flyer_user_prompt(` |
| 8 | `grocerclaw/services/flyers.py:366` | `def _text_messages(text: str, context_note: str, today_iso: str,` |
| 9 | `grocerclaw/services/flyers.py:369` | `{"role": "system", "content": SYSTEM_PROMPT},` |
| 10 | `grocerclaw/services/flyers.py:370` | `{"role": "user", "content": (` |
| 11 | `grocerclaw/services/flyers.py:371` | `_flyer_user_prompt(f"this text ({context_note})", today_iso, lang)` |
| 12 | `grocerclaw/services/flyers.py:586` | `messages = _text_messages(source_text, "the flyer PDF", today_iso, lang)` |
| 13 | `grocerclaw/services/flyers.py:601` | `messages = _vision_messages(path, today_iso, lang)` |
| 14 | `grocerclaw/services/flyers.py:611` | `messages = _text_messages(source_text, "the photo OCR", today_iso, lang)` |
| 15 | `grocerclaw/services/llm_extract.py:106` | `SYSTEM_PROMPT = (` |
| 16 | `grocerclaw/services/llm_extract.py:356` | `"messages": [` |
| 17 | `grocerclaw/services/llm_extract.py:357` | `{"role": "system", "content": SYSTEM_PROMPT},` |
| 18 | `grocerclaw/services/llm_extract.py:358` | `{"role": "user", "content": _extract_user_text(` |
| 19 | `grocerclaw/services/llm_extract.py:379` | `"messages": [` |
| 20 | `grocerclaw/services/llm_extract.py:380` | `{"role": "system", "content": SYSTEM_PROMPT},` |
| 21 | `grocerclaw/services/llm_extract.py:381` | `{"role": "user", "content": _extract_user_text(` |
| 22 | `grocerclaw/services/llm_extract.py:420` | `"messages": [` |
| 23 | `grocerclaw/services/llm_extract.py:421` | `{"role": "system", "content": SYSTEM_PROMPT},` |
| 24 | `grocerclaw/services/llm_extract.py:422` | `{"role": "user", "content": [` |
| 25 | `grocerclaw/services/llm_extract.py:443` | `"messages": [` |
| 26 | `grocerclaw/services/llm_extract.py:444` | `{"role": "system", "content": SYSTEM_PROMPT},` |
| 27 | `grocerclaw/services/llm_extract.py:445` | `{"role": "user", "content": [` |
| 28 | `grocerclaw/services/nl_report.py:386` | `def build_prompt(question: str, schema: str) -> list[dict]:` |
| 29 | `grocerclaw/services/nl_report.py:422` | `{"role": "system", "content": system},` |
| 30 | `grocerclaw/services/nl_report.py:423` | `{"role": "user", "content": user},` |
| 31 | `grocerclaw/services/nl_report.py:432` | `"messages": build_prompt(question, schema),` |
| 32 | `grocerclaw/services/recipes.py:42` | `SYSTEM_PROMPT = (` |
| 33 | `grocerclaw/services/recipes.py:259` | `"messages": [` |
| 34 | `grocerclaw/services/recipes.py:260` | `{"role": "system", "content": SYSTEM_PROMPT},` |
| 35 | `grocerclaw/services/recipes.py:261` | `{"role": "user", "content": (` |
| 36 | `grocerclaw/services/voice.py:51` | `TEXT_SYSTEM_PROMPT = (` |
| 37 | `grocerclaw/services/voice.py:71` | `AUDIO_SYSTEM_PROMPT = (` |
| 38 | `grocerclaw/services/voice.py:307` | `"messages": [` |
| 39 | `grocerclaw/services/voice.py:308` | `{"role": "system", "content": TEXT_SYSTEM_PROMPT},` |
| 40 | `grocerclaw/services/voice.py:309` | `{"role": "user", "content": (` |
| 41 | `grocerclaw/services/voice.py:334` | `prompt = (` |
| 42 | `grocerclaw/services/voice.py:340` | `"messages": [` |
| 43 | `grocerclaw/services/voice.py:341` | `{"role": "system", "content": AUDIO_SYSTEM_PROMPT},` |
| 44 | `grocerclaw/services/voice.py:342` | `{"role": "user", "content": [` |

## Notas

- `doctor.py` fue escaneado: **0 prompts LLM** (solo diagnosticos/avisos de texto).
- `deploy/AGENTS.md` es contexto de workspace (instrucciones para el agente),
  se incluye como prompt de tipo `workspace`.
- Los mensajes de error/accion y salidas de datos deterministas (p. ej.
  `FLYER_NOTE`, nombres de categoria, `digest.text`) NO son prompts LLM: el
  contrato de idioma es una capa de prompt (DESIGN §8), no de datos.
- Preguntas de usuario de los evals (`evals/golden/*.json`) son entradas de
  prueba (no prompts del asistente) y se auditan en F3 (bilingues EN/ES).
