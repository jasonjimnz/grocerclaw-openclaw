# Inicio rápido e instalación

## 1. Puesta en marcha en un comando (`quickstart.sh`)

```bash
git clone https://github.com/jasonjimnz/grocerclaw-openclaw.git
cd grocerclaw-openclaw
./quickstart.sh
```

El script es **idempotente** (si ya existe una base de datos, no la sobreescribe) y soporta vista previa sin cambios (`./quickstart.sh --dry-run`):

1. Ejecuta `./install.sh` (copia el runtime a `~/.grocerclaw/runtime`, crea el wrapper `bin/grocerclaw`, instala las 9 skills y genera `grocerclaw-provider.snippet.json` sin pisar configuraciones previas de OpenClaw).
2. Inicializa la base de datos demo determinista (`grocerclaw init --demo`) solo si no existe.
3. Ejecuta `grocerclaw doctor --json` para diagnosticar el entorno.
4. Ejecuta `suggest plan` y `digest morning` para mostrar resultados al instante.

---

## 2. Modos de hardware y LLM (sin GPU obligatoria)

| Modo | Requisitos | GPU | RAM | Capacidades |
|---|---|---|---|---|
| **Solo CLI** | Python ≥ 3.10 + SQLite (stdlib) | 0 GB | ~MBs | DB completa, plan smart, presupuestos, digest, import CSV bancario, iCal, PWA y fallback heurístico de recibos |
| **+ Agente Telegram** | Node ≥ 22.19 + OpenClaw | 0 GB | ~300 MB–1 GB | Asistente conversacional ES/EN con las 9 skills |
| **+ LLM local en CPU** | Ollama o `llama.cpp` (modelo 1–4B) | 0 GB | 1–4 GB | Extracción estructurada de recibos/folletos/voz, recetas y `report ask` |
| **+ API por suscripción** | Endpoint OpenAI-compatible con Bearer key | 0 GB | ~MBs | Todas las funciones LLM con clave enmascarada y tope mensual informativo |
| **+ vLLM local con GPU** | GPU NVIDIA + vLLM (o Docker `--profile vllm`) | GPU | Según modelo | Visión local de alta velocidad y `json_schema` nativo |

### Presets de proveedor LLM

Comprueba cualquier configuración con `grocerclaw llm test --sample --json` (la API key nunca se imprime; solo aparece enmascarada):

=== "vLLM local (sin auth)"

    ```bash
    export GROCERCLAW_LLM_URL=http://127.0.0.1:8000/v1
    export GROCERCLAW_LLM_MODEL=nvidia/Qwen3.8-27B-NVFP4
    unset GROCERCLAW_LLM_API_KEY
    ~/.grocerclaw/runtime/bin/grocerclaw llm test --sample --json
    ```

=== "CPU sin GPU (Ollama / llama.cpp)"

    ```bash
    export GROCERCLAW_LLM_URL=http://127.0.0.1:11434/v1   # Ollama (o :8080 para llama.cpp)
    export GROCERCLAW_LLM_MODEL=qwen2.5:3b
    unset GROCERCLAW_LLM_API_KEY
    ~/.grocerclaw/runtime/bin/grocerclaw llm test --sample --json
    ```

=== "Suscripción (Bearer key)"

    ```bash
    export GROCERCLAW_LLM_URL=https://router.requesty.ai/v1
    export GROCERCLAW_LLM_MODEL=<id-del-modelo>
    export GROCERCLAW_LLM_API_KEY="<tu-api-key>"   # nunca commitear en git
    ~/.grocerclaw/runtime/bin/grocerclaw llm test --sample --json
    ```

---

## 3. Instalación nativa y opciones avanzadas

```bash
./install.sh --dry-run      # vista previa sin cambios
./install.sh                # runtime + wrapper + 9 skills + SOUL/AGENTS + snippet
./install.sh --with-ocr     # opcional: instala tesseract-ocr (apt/brew/dnf)
./install.sh --systemd      # opcional: activa backups nocturnos (03:15, rotación 14 días)
```

Para fusionar el proveedor local en OpenClaw y conectar Telegram (sin guardar tokens en el repositorio):

```bash
openclaw config patch --file ~/.openclaw/workspace/grocerclaw-provider.snippet.json

export GROCERCLAW_TELEGRAM_BOT_TOKEN="<token-de-BotFather>"
openclaw config set channels.telegram.botToken "$GROCERCLAW_TELEGRAM_BOT_TOKEN"
openclaw config set channels.telegram.allowFrom '["<tu_chat_id>"]'
```

---

## 4. Docker Compose

```bash
./docker/prepare-volumes.sh
docker compose build
docker compose run --rm agent grocerclaw init --demo
docker compose run --rm agent grocerclaw doctor --json

# Perfil demo (siembra DB + levanta gateway OpenClaw sin GPU):
docker compose --profile demo up -d
```

Consulta la tabla completa de variables de entorno en la [guía de instalación (EN)](../getting-started/installation.md#4-environment-variables-reference) y en `.env.example`.
