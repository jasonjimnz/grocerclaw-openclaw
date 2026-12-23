# System Architecture & Data Model

GrocerClaw separates **conversational orchestration** (OpenClaw + Markdown skills + LLM) from **business logic and persistence** (a deterministic, pure-stdlib Python JSON CLI over a single SQLite WAL database).

## High-Level Architecture

```mermaid
flowchart LR
    U["User (Telegram / CLI / Phone)"] --> TG["Telegram Bot<br/>(Allowlist)"]
    U --> PWA["Mobile PWA<br/>(Read-only + Cart only)"]

    subgraph Sandbox["NVIDIA OpenShell Sandbox (Landlock + OPA L7)"]
        TG --> OC["OpenClaw Gateway<br/>SOUL.md + AGENTS.md"]
        OC --> SK["9 Modular Skills<br/>skills/*/SKILL.md"]
        SK -->|exec JSON| CLI["GrocerClaw CLI<br/>Python 3.10+ stdlib"]
        CLI --> OCR["Vision-First /<br/>Tesseract OCR + PIL"]
        CLI --> SQLG["SQL Guard<br/>(Read-Only Authorizer)"]
        CLI --> DB[("Local SQLite WAL<br/>grocerclaw.db")]
    end

    PWA -->|"GET /api/* (RO)<br/>POST /api/cart/*"| DB
    OC -.->|"OPA Allowed Only"| LLM["OpenAI-Compatible LLM<br/>(Local vLLM / Ollama /<br/>llama.cpp / Optional API)"]
    CLI -.->|"json_schema / vision"| LLM
```

---

## Architectural Invariants

1. **Deterministic CLI, zero LLM math:** All totals, unit-price normalizations (`g→kg`, `ml→l`), budget paces, projections, anomaly thresholds, and category tree rollups are computed deterministically in Python/SQLite. The agent reads the JSON output and explains real numbers — never guessing database state.
2. **Confirm-Before-Write:** Destructive or state-mutating flows (`receipt apply`, `receipt batch --apply`, `voice apply --apply`, `import csv`, `cart clear`, `stores remove`, `goal remove`, `flyer use --add-to-cart`, `recipes missing --add-to-cart`, `inv ical --out`) present a read-only preview first and wait for explicit user confirmation.
3. **Audited & Reversible Writes:** Every major write records a snapshot in `action_log`. Receipts (`receipt undo`), bank CSV batches (`import undo --batch`), cleared carts (`cart clear --undo`), removed stores/goals (`--undo`), and flyers (`flyer remove --undo`) can be reverted cleanly without destroying audit history (`expenses.status = 'undone'`).
4. **Zero Cloud by Default:** Core domain modules depend exclusively on Python's standard library (`sqlite3`, `urllib`, `http.server`, `json`, `csv`). Optional extras (`Pillow` for receipt preprocessing & weekly charts, `tesseract-ocr` for OCR, `pdftotext` for PDF flyers, `whisper-cli` for local ASR) degrade gracefully with actionable diagnostics in `grocerclaw doctor`.

---

## SQLite Data Model

The database runs in `WAL` mode with idempotent migrations (`grocerclaw/db.py`).

```mermaid
erDiagram
    stores ||--o{ prices : offers
    stores ||--o{ price_history : logs
    stores ||--o{ trips : visited_in
    trips ||--o{ trip_items : contains
    receipts ||--o{ expenses : generates
    flyers ||--o{ flyer_products : advertises

    stores {
        int id PK
        text name UK
        text notes
    }
    prices {
        int id PK
        int store_id FK
        text product
        real price
        text unit
        real size
        real unit_price
    }
    inventory {
        int id PK
        text product UK
        real quantity
        text unit
        text expires_on
        real threshold
    }
    cart {
        int id PK
        text product
        real quantity
        text unit
        real price
        text store
    }
    expenses {
        int id PK
        real amount
        text category
        text store
        text source
        text status
        text member
        int receipt_id FK
    }
    goals {
        int id PK
        text name UK
        real target_amount
        text period
        text category
    }
    action_log {
        int id PK
        text kind
        text payload_json
        int tokens_in
        int tokens_out
        real cost_usd
        int undone
    }
```

Key tables also include `price_watches`, `recipes`, `settings` (JSON key-value store for thresholds, category tree, family allowlist, and LLM cost settings), and `profiles`.

---

## Bilingual ES/EN Prompt Architecture

Language is strictly a **prompt layer**, never a schema fork:

- **All prompts in English:** `deploy/SOUL.md`, `deploy/AGENTS.md`, all 9 `skills/*/SKILL.md`, and every LLM prompt in `grocerclaw/services/` (`llm_extract.py`, `nl_report.py`, `recipes.py`, `flyers.py`, `voice.py`) are written in English and verified continuously by `python3 deploy/audit_prompts.py --check`.
- **Automatic language matching:** Visible prompts embed `LANGUAGE_DIRECTIVE` (*"Respond in the user's language (Spanish or English), matching the incoming message. Never mix languages in one reply."*).
- **Language-invariant data extraction:** Extraction prompts embed `PRESERVE_NAMES_DIRECTIVE` (*"Preserve product names exactly as written (do not translate)."*). Extracting the same receipt under `es` and `en` produces byte-identical JSON.
- **Voice & prose commands:** `GROCERCLAW_LANG=es|en` guides prose outputs (`report ask`, `recipes suggest`, `flyer add`, `digest morning`), while `GROCERCLAW_ASR_LANG=es|en|auto` is exported to `GROCERCLAW_ASR_CMD`.

---

## Vision-First Receipt Pipeline

```mermaid
flowchart TD
    IMG["Receipt Photo (.jpg / .png)"] --> PROBE{"GET /models<br/>supports_vision?"}
    PROBE -->|Yes| VIS["Send Image to Vision LLM<br/>(extraction_path: vision_llm)"]
    VIS -->|Success & Schema Valid| PREVIEW["Read-Only Preview<br/>(items, categories, total vs lines)"]
    VIS -->|Error / Fallback| OCR["PIL Preprocess +<br/>Tesseract OCR (spa+eng)"]
    PROBE -->|No| OCR
    OCR --> LLM{"LLM Configured?"}
    LLM -->|Yes| JSONS["LLM json_schema Extraction<br/>(extraction_path: ocr_llm)"]
    JSONS -->|Valid| PREVIEW
    JSONS -->|Invalid / Error| HEUR["Deterministic Heuristic Parser<br/>(source: fallback_heuristic)"]
    LLM -->|No| HEUR
    HEUR --> PREVIEW
    PREVIEW --> CONFIRM{"User Confirms?"}
    CONFIRM -->|Yes| APPLY["Atomic Apply<br/>(receipt + itemized expenses +<br/>inventory + unit prices + action_log)"]
    CONFIRM -->|No| CANCEL["No DB Writes"]
```
