#!/usr/bin/env bash
# Prepara el HOME del usuario (no-root) al arrancar el contenedor:
# - crea directorios de datos/workspace (los volúmenes bind pueden estar vacíos)
# - copia skills + SOUL.md + AGENTS.md de la imagen si faltan (sin pisar)
# - genera el snippet del proveedor LLM local (auth: none) si no existe
set -euo pipefail
mkdir -p "$HOME/.grocerclaw/data" "$HOME/.openclaw/workspace"
if [ -d /opt/grocerclaw/workspace ]; then
  cp -R -n /opt/grocerclaw/workspace/. "$HOME/.openclaw/workspace/" 2>/dev/null || true
fi
SNIPPET="$HOME/.openclaw/workspace/grocerclaw-provider.snippet.json"
if [ ! -f "$SNIPPET" ] && command -v python3 >/dev/null 2>&1; then
  python3 - "${GROCERCLAW_LLM_URL:-http://host.docker.internal:7000/v1}" \
            "${GROCERCLAW_LLM_MODEL:-nvidia/Qwen3.8-27B-NVFP4}" > "$SNIPPET" <<'PY'
import json, sys
url, model = sys.argv[1], sys.argv[2]
print(json.dumps({
    "models": {"providers": {"grocerclaw-local": {
        "baseUrl": url, "apiKey": "none", "auth": "none",
        "api": "openai-completions",
        "models": [{"id": model, "name": model,
                    "contextWindow": 128000, "maxTokens": 8192}]}}},
    "agents": {"defaults": {"model": {"primary": f"grocerclaw-local/{model}"}}},
}, ensure_ascii=False, indent=2))
PY
fi
