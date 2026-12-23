# 60-Second Quickstart

Try GrocerClaw on any Linux or macOS machine with **Python 3.10+** — no GPU, no API key, and no external Python packages required for the core CLI.

## One-Command Setup & Demo

```bash
git clone https://github.com/jasonjimnz/grocerclaw-openclaw.git
cd grocerclaw-openclaw
./quickstart.sh
```

What `./quickstart.sh` does (idempotently):

1. Runs `./install.sh` to copy the runtime to `~/.grocerclaw/runtime`, create the CLI wrapper `~/.grocerclaw/runtime/bin/grocerclaw`, copy the 9 OpenClaw skills, and generate an OpenClaw provider snippet without overwriting existing configs.
2. Seeds a deterministic demo SQLite database via `grocerclaw init --demo` (**skipped if a DB already exists**).
3. Runs `grocerclaw doctor --json` to report environment health (`ok`, `ok_with_warnings`, or `needs_setup`).
4. Runs `grocerclaw suggest plan` and `grocerclaw digest morning` to print a concise summary immediately.

!!! tip "Dry-run preview"
    Preview every step without modifying your machine:
    ```bash
    ./quickstart.sh --dry-run
    ```

Already installed? Run the bundled one-shot demo anytime:

```bash
~/.grocerclaw/runtime/bin/grocerclaw demo
# Re-seed a fresh demo DB explicitly:
~/.grocerclaw/runtime/bin/grocerclaw demo --force
```

---

## Hardware & LLM Modes (Zero-GPU Friendly)

GrocerClaw scales cleanly from a modest laptop to a GPU workstation:

| Mode | Requirements | GPU | RAM | Capabilities |
|---|---|---|---|---|
| **CLI Only** | Python ≥ 3.10 + SQLite (stdlib) | 0 GB | ~MBs | Full DB, smart plans, budgets, forecasts, digests, bank CSV import, iCal, PWA, heuristic receipt fallback |
| **+ Telegram Agent** | Node ≥ 22.19 + OpenClaw | 0 GB | ~300 MB–1 GB | Conversational ES/EN assistant with all 9 skills |
| **+ Local CPU LLM** | Ollama or `llama.cpp` (1–4B model) | 0 GB | 1–4 GB | Structured receipt/flyer/voice extraction, recipes, `report ask` SQL |
| **+ Subscription API** | Any OpenAI-compatible Bearer endpoint | 0 GB | ~MBs | Full LLM features with masked API key & optional monthly cost cap |
| **+ Local GPU vLLM** | NVIDIA GPU + vLLM (or Docker `--profile vllm`) | GPU | Model-dependent | High-throughput local vision + structured JSON-schema extraction |

---

## LLM Provider Presets

Verify any provider with `grocerclaw llm test --sample --json` (API keys are **never** printed — only a masked prefix like `sk-xxxx…`).

=== "Local vLLM (No Auth)"

    ```bash
    export GROCERCLAW_LLM_URL=http://127.0.0.1:8000/v1
    export GROCERCLAW_LLM_MODEL=nvidia/Qwen3.8-27B-NVFP4
    unset GROCERCLAW_LLM_API_KEY
    ~/.grocerclaw/runtime/bin/grocerclaw llm test --sample --json
    ```

=== "CPU Only (Ollama / llama.cpp)"

    ```bash
    # Ollama
    export GROCERCLAW_LLM_URL=http://127.0.0.1:11434/v1
    export GROCERCLAW_LLM_MODEL=qwen2.5:3b
    unset GROCERCLAW_LLM_API_KEY

    # Or llama.cpp server: http://127.0.0.1:8080/v1
    ~/.grocerclaw/runtime/bin/grocerclaw llm test --sample --json
    ```

=== "Subscription API (Bearer Key)"

    ```bash
    # Works with Requesty, OpenRouter, OpenAI, or any OpenAI-compatible endpoint
    export GROCERCLAW_LLM_URL=https://router.requesty.ai/v1
    export GROCERCLAW_LLM_MODEL=<your-model-id>
    export GROCERCLAW_LLM_API_KEY="<your-api-key>"   # never commit to git
    ~/.grocerclaw/runtime/bin/grocerclaw llm test --sample --json
    ```

=== "No LLM (Heuristic Fallback)"

    ```bash
    unset GROCERCLAW_LLM_URL GROCERCLAW_LLM_API_KEY
    # Receipt extraction automatically falls back to deterministic heuristics:
    ~/.grocerclaw/runtime/bin/grocerclaw receipt extract 1 --no-llm
    ```

---

## 10-Second CLI Walkthrough

Once the demo database is seeded, explore core commands immediately:

```bash
GC=~/.grocerclaw/runtime/bin/grocerclaw

# Smart shopping plan (expiries + low stock + purchase frequency + cheapest store)
$GC suggest plan --on 2026-12-19

# Morning digest (budget pace, expiries, weekly delta, low stock)
$GC digest morning --on 2026-12-19

# Monthly spending report with parent/subcategory breakdown
$GC report month --on 2026-12-19

# Unit-normalized price comparison across stores
$GC price compare tomate --best-value --json

# Household non-food items with per-product stock thresholds
$GC category set "papel de cocina" --category hogar
$GC inv adjust "papel de cocina" 2 --unit ud
$GC inv threshold "papel de cocina" 1
```
