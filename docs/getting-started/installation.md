# Installation & Deployment

GrocerClaw supports four clean deployment paths: **native single-machine install**, **Docker Compose**, **LAN LLM split**, and **NVIDIA OpenShell sandbox**.

## 1. Native Installation (`install.sh`)

```bash
./install.sh --dry-run          # preview with zero side effects
./install.sh                    # install runtime, wrapper, skills, SOUL/AGENTS, provider snippet
./install.sh --with-ocr         # optional: install tesseract-ocr (apt/brew/dnf)
./install.sh --systemd          # optional: install nightly backup user timer (03:15)
```

### What `install.sh` installs

| Target | Purpose | Overwrite Policy |
|---|---|---|
| `~/.grocerclaw/runtime/grocerclaw/` | Python package runtime | Refreshed on re-run |
| `~/.grocerclaw/runtime/bin/grocerclaw` | Deterministic CLI wrapper | Refreshed on re-run |
| `~/.openclaw/workspace/skills/*/SKILL.md` | All 9 OpenClaw skills | Refreshed on re-run |
| `~/.openclaw/workspace/SOUL.md` & `AGENTS.md` | Bilingual persona & workspace rules | **Never overwritten** unless `--force` |
| `~/.openclaw/workspace/grocerclaw-provider.snippet.json` | OpenAI-compatible local provider config | **Never overwritten** unless `--force-provider` |

To connect your OpenClaw gateway to the generated local provider snippet:

```bash
openclaw config patch --file ~/.openclaw/workspace/grocerclaw-provider.snippet.json
```

### Connecting Telegram

Never store bot tokens in git or `.env.example`. Configure Telegram exclusively via OpenClaw's config or a gitignored local `.env`:

```bash
export GROCERCLAW_TELEGRAM_BOT_TOKEN="<token-from-BotFather>"
openclaw config set channels.telegram.botToken "$GROCERCLAW_TELEGRAM_BOT_TOKEN"
openclaw config set channels.telegram.allowFrom '["<your_telegram_chat_id>"]'
```

---

## 2. Docker Compose

A reproducible non-root container (`python:3.12-slim` + `tesseract-ocr` + Node 24 + OpenClaw) is provided via `compose.yaml` and `docker/Dockerfile.agent`.

=== "CLI & External LLM (No GPU)"

    ```bash
    ./docker/prepare-volumes.sh
    docker compose build
    docker compose run --rm agent grocerclaw init --demo
    docker compose run --rm agent grocerclaw doctor --json
    docker compose run --rm agent grocerclaw suggest plan --on 2026-12-19
    ```

=== "Demo Gateway Profile (No GPU)"

    ```bash
    ./docker/prepare-volumes.sh
    docker compose --profile demo up -d
    docker compose --profile demo exec demo grocerclaw digest morning --on 2026-12-19
    docker compose --profile demo down
    ```

=== "Local GPU vLLM Profile"

    ```bash
    docker compose --profile vllm up -d vllm
    GROCERCLAW_LLM_URL=http://vllm:8000/v1 \
      docker compose --profile vllm run --rm agent grocerclaw doctor --json
    ```

See [`docker/README.md`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/docker/README.md) for bind-mount volume permissions and manual Telegram gateway invocation inside Docker.

---

## 3. LAN LLM Endpoint

Run OpenClaw + GrocerClaw on a lightweight machine (Raspberry Pi, mini PC, laptop) while pointing LLM requests to another host on your local network:

```bash
export GROCERCLAW_LLM_URL=http://<llm-host>:8000/v1
export GROCERCLAW_LLM_MODEL=nvidia/Qwen3.8-27B-NVFP4
~/.grocerclaw/runtime/bin/grocerclaw doctor --json
```

---

## 4. Environment Variables Reference

Copy `.env.example` to `.env` (gitignored) or export variables in your shell. **All secrets remain empty in `.env.example`.**

| Variable | Default | Description |
|---|---|---|
| `GROCERCLAW_DB` | `~/.grocerclaw/runtime/data/grocerclaw.db` | Path to the local SQLite database |
| `GROCERCLAW_RUNTIME` | `~/.grocerclaw/runtime` | Installed runtime directory |
| `GROCERCLAW_LLM_URL` | `http://127.0.0.1:8000/v1` | OpenAI-compatible inference base URL |
| `GROCERCLAW_LLM_MODEL` | `nvidia/Qwen3.8-27B-NVFP4` | Model identifier served by the endpoint |
| `GROCERCLAW_LLM_API_KEY` | *(empty)* | Optional Bearer key for subscription APIs (always masked in logs) |
| `GROCERCLAW_LLM_STRUCTURED` | `1` | Enable `response_format=json_schema` (`0` = fallback) |
| `GROCERCLAW_LLM_TIMEOUT` | `120` | HTTP timeout in seconds for LLM calls |
| `GROCERCLAW_LLM_PRICE_IN_PER_1M` | *(empty)* | Optional input token price (USD / 1M tokens) for cost metering |
| `GROCERCLAW_LLM_PRICE_OUT_PER_1M` | *(empty)* | Optional output token price (USD / 1M tokens) |
| `GROCERCLAW_LLM_MAX_COST_MONTHLY` | *(empty)* | Optional informative monthly USD warning cap (never blocks service) |
| `GROCERCLAW_LANG` | `es` | Language for prose-generating commands (`es` or `en`) |
| `GROCERCLAW_ASR_CMD` | *(empty)* | Shell command receiving audio path as `$1` and printing transcript to stdout |
| `GROCERCLAW_ASR_LANG` | `auto` | Language passed to `GROCERCLAW_ASR_CMD` (`es`, `en`, `auto`) |
| `GROCERCLAW_WEB_TOKEN` | *(empty)* | Mandatory auth token when serving the PWA on `--host 0.0.0.0` |
| `GROCERCLAW_TELEGRAM_BOT_TOKEN` | *(empty)* | Telegram bot token (kept out of git) |
| `GROCERCLAW_OWNER_CHAT_ID` | *(empty)* | Primary chat ID for multi-chat family allowlist snippet |
