# GrocerClaw with Docker Compose — Reproducible Setup

`docker compose` levanta GrocerClaw (CLI + skills + tesseract/OCR + OpenClaw)
en cualquier máquina con Docker. La GPU es **opcional** (solo el perfil
`vllm`); por defecto se apunta a un endpoint LLM local/externo
OpenAI-compatible. Todo el dominio es stdlib de Python; la imagen
`docker/Dockerfile.agent` añade `tesseract-ocr` (+ `spa`/`eng`), Node 24 y
OpenClaw.

## Ficheros

| Fichero | Qué es |
|---|---|
| `docker/Dockerfile.agent` | Imagen del agente: `python:3.12-slim` + tesseract + Node 24/OpenClaw, runtime CLI en `/opt/grocerclaw/runtime`, skills/SOUL/AGENTS, usuario no-root `grocer` (uid 10001). Entrypoint flexible: `grocerclaw ...`, `openclaw ...` o sin args → `grocerclaw doctor --json`. |
| `docker/Dockerfile.vllm-optional` | **Opcional y pesado** (~decenas de GB): `vllm/vllm-openai` para el perfil `vllm`. No se construye por defecto. |
| `compose.yaml` | Compose raíz (servicios `agent`, perfil `demo`, perfil `vllm`). `docker/compose.yaml` es la copia equivalente para `docker compose -f docker/compose.yaml`. |
| `docker/entrypoint.sh`, `docker/demo-entrypoint.sh`, `docker/seed-runtime.sh` | Entrypoints y siembra del workspace/volúmenes al arrancar. |
| `docker/prepare-volumes.sh` | Crea `docker/volumes/*` con permisos para el uid 10001 del contenedor. |

> **Nota de path (contenedor no-root):** el runtime de la imagen vive en
> `/opt/grocerclaw/runtime` (fuera de los volúmenes) y el `HOME` del usuario
> `grocer` es `/home/grocer`. Por eso los volúmenes persistentes son
> `./docker/volumes/agent-data:/home/grocer/.grocerclaw` (datos/DB) y
> `./docker/volumes/openclaw-workspace:/home/grocer/.openclaw/workspace`
> (workspace OpenClaw: skills, SOUL/AGENTS, config), en lugar de `/root`.
> El wrapper `/usr/local/bin/grocerclaw` y las skills se adaptan a ese path.

## Preparación (una vez)

```bash
./docker/prepare-volumes.sh     # mkdir + chmod 0777 en docker/volumes/* (bind mounts no-root)
docker compose build            # construye grocerclaw-agent:local
# alternativa desde docker/: docker compose -f docker/compose.yaml build
docker compose config -q        # valida compose (añade --profile demo|vllm para perfiles)
```

## Escenario 1 — Sin GPU: CLI + doctor + demo con LLM externo

```bash
# apunta al vLLM/llama.cpp/Ollama de tu máquina o LAN:
export GROCERCLAW_LLM_URL=http://host.docker.internal:7000/v1   # default del compose
# (or e.g. http://<vllm-host>:7000/v1)
./docker/prepare-volumes.sh
docker compose run --rm agent grocerclaw init --demo            # DB demo determinista
docker compose run --rm agent grocerclaw doctor --json          # verdict ok / ok_with_warnings
docker compose run --rm agent grocerclaw suggest plan --on 2026-12-19
docker compose run --rm agent grocerclaw digest morning --on 2026-12-19
docker compose run --rm agent grocerclaw report month --on 2026-12-19
docker compose run --rm agent grocerclaw price compare tomate
```

- `doctor --json` devuelve `verdict` (`ok` / `ok_with_warnings` /
  `needs_setup`) con `python`, `tesseract`, `llm_endpoint` (GET `/models`),
  `db` (`integrity_check`+counts), `skills` y `openclaw`.
- **Sin endpoint LLM** el doctor da `needs_setup` y `receipt extract` usa el
  fallback heurístico (`GROCERCLAW_LLM_STRUCTURED=0` fuerza heuristic-only):
  el resto de la CLI (lista, precios, inventario, plan, digest, informe)
  funciona igual.
- Sin `init --demo`, `doctor` avisa `DB no existe` (`needs_setup`); la DB vive
  en el volumen `docker/volumes/agent-data` (`/home/grocer/.grocerclaw/data/grocerclaw.db`).

## Escenario 2 — Con GPU: vLLM local (perfil `vllm`)

Requiere GPU NVIDIA + `nvidia-container-toolkit` y espacio/disco para el
modelo (~decenas de GB; `HF_TOKEN` si el modelo lo necesita). **No se
construye por defecto**; el compose usa `vllm/vllm-openai:latest` y puedes
usar `docker/Dockerfile.vllm-optional` (descomentando `build:` en el servicio
`vllm`).

```bash
# 1) arranca el vLLM del compose (perfil vllm; descarga el modelo en HF cache)
docker compose --profile vllm up -d vllm
# 2) apunta el agente al servicio vllm (misma red del compose)
GROCERCLAW_LLM_URL=http://vllm:8000/v1 \
  docker compose --profile vllm run --rm agent grocerclaw doctor --json
docker compose --profile vllm run --rm agent grocerclaw init --demo
docker compose --profile vllm run --rm agent grocerclaw receipt extract 1
```

- El servicio `vllm` reserva `driver: nvidia`, `count: all`,
  `capabilities: [gpu]` en `deploy.resources.reservations.devices`.
- Modelo configurable con `GROCERCLAW_LLM_MODEL` (default
  `nvidia/Qwen3.8-27B-NVFP4`).
- Si prefieres vLLM nativo en el host: no uses el perfil `vllm`; exporta
  `GROCERCLAW_LLM_URL=http://host.docker.internal:7000/v1` (escenario 1).

## Escenario 3 — OpenClaw gateway + Telegram (perfil `demo` y gateway manual)

El perfil `demo` siembra la DB demo y arranca el gateway de OpenClaw para
jueces sin GPU (`GROCERCLAW_LLM_STRUCTURED=0` + fallback heurístico si no hay
LLM):

```bash
docker compose --profile demo up -d
# logs del arranque (seed + doctor + gateway)
docker compose --profile demo logs -f demo
# CLI dentro del contenedor demo:
docker compose --profile demo exec demo grocerclaw suggest plan --on 2026-12-19
docker compose --profile demo exec demo grocerclaw digest morning --on 2026-12-19
# parar
docker compose --profile demo down
```

Por seguridad el gateway del perfil `demo` escucha en **loopback** sin auth
dentro del contenedor (el CLI funciona con `exec`). Para exponerlo en LAN
(puerto 18789 mapeado) exporta antes `OPENCLAW_GATEWAY_TOKEN` (secreto, no se
commitea):

```bash
export OPENCLAW_GATEWAY_TOKEN="$(openssl rand -hex 24)"
docker compose --profile demo up -d
```

Gateway manual en el servicio `agent` (misma imagen, sin perfil demo):

```bash
docker compose run --rm agent openclaw gateway --allow-unconfigured --bind loopback --auth none --port 18789 run
# o con Telegram (token SOLO como variable de entorno, nunca en el repo):
export GROCERCLAW_TELEGRAM_BOT_TOKEN="<token de @BotFather>"
docker compose run --rm -e GROCERCLAW_TELEGRAM_BOT_TOKEN agent sh -c \
  'openclaw config set channels.telegram.botToken "$GROCERCLAW_TELEGRAM_BOT_TOKEN" && \
   openclaw config set channels.telegram.allowFrom "[\"<tu_chat_id>\"]" && \
   openclaw gateway --allow-unconfigured --bind loopback --auth none --port 18789 run'
```

`docker/seed-runtime.sh` genera en el workspace
`grocerclaw-provider.snippet.json` con el proveedor local (`auth: none`,
`baseUrl=$GROCERCLAW_LLM_URL`, `model=$GROCERCLAW_LLM_MODEL`); el
`demo-entrypoint` lo aplica con `openclaw config patch --file` antes de
arrancar el gateway.

## Verificación rápida

```bash
docker compose build
./docker/prepare-volumes.sh
docker compose run --rm agent grocerclaw init --demo
docker compose run --rm agent grocerclaw doctor --json     # verdict ok|ok_with_warnings
docker compose run --rm agent grocerclaw suggest plan --on 2026-12-19
docker compose run --rm agent grocerclaw digest morning --on 2026-12-19
docker compose config -q && docker compose --profile demo config -q && docker compose --profile vllm config -q
```

## Notas

- **Native vs Docker**: `./install.sh` (native runtime + optional systemd
  backup timer) and Docker Compose are independent reproducible paths.
- **Sin secretos en la imagen/repo**: el token de Telegram y `HF_TOKEN` se
  pasan por entorno; `.env`/`docker/volumes/` están en `.gitignore`.
- **Dockerfiles**: `Dockerfile.agent` se construye (`docker compose build`);
  `Dockerfile.vllm-optional` es solo documentación/opcional (no se construye).
