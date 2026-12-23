#!/usr/bin/env bash
# quickstart.sh — one-command GrocerClaw setup & demo.
#
#   ./quickstart.sh [--dry-run] [--api-key KEY] [--help]
#   (KEY también por env GROCERCLAW_LLM_API_KEY; nunca se imprime)
#
# Steps:
#   1) ./install.sh                (runtime + skills + snippet LLM + doctor)
#   2) grocerclaw init --demo      (solo si la DB demo no existe; no la pisa)
#   3) grocerclaw doctor --json    (verdict ok / ok_with_warnings / needs_setup)
#   4) grocerclaw suggest plan + digest morning → ves el valor en la 1ª ejecución
#
# Idempotente y con --dry-run sin efectos. Si no hay LLM configurado, doctor
# lo dice y los recibos usan el fallback heurístico (el resto funciona igual).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY_RUN=0
API_KEY_OPT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --api-key)
      [ $# -ge 2 ] || { echo "ERROR: --api-key requiere un valor" >&2; exit 2; }
      API_KEY_OPT="$2"; shift ;;
    --api-key=*) API_KEY_OPT="${1#--api-key=}" ;;
    --help|-h)
      sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) echo "ERROR: opción desconocida: $1 (usa --help)" >&2; exit 2 ;;
  esac
  shift
done
if [ -n "$API_KEY_OPT" ]; then
  export GROCERCLAW_LLM_API_KEY="$API_KEY_OPT"
fi

HOME_DIR="${HOME:?HOME no está definido}"
PY_BIN="${PYTHON:-python3}"
RUNTIME="${GROCERCLAW_RUNTIME:-$HOME_DIR/.grocerclaw/runtime}"
WRAPPER="$RUNTIME/bin/grocerclaw"
DB="${GROCERCLAW_DB:-$HOME_DIR/.grocerclaw/data/grocerclaw.db}"
SKILLS_DIR="${GROCERCLAW_SKILLS_DIR:-$HOME_DIR/.openclaw/workspace/skills}"
ON="${GROCERCLAW_DEMO_DATE:-2026-12-19}"

if [ "$DRY_RUN" = 1 ]; then
  echo "== GrocerClaw quickstart (dry-run, sin efectos) =="
  if ! DRY_OUT="$(bash "$ROOT/install.sh" --dry-run 2>&1)"; then
    printf '%s\n' "$DRY_OUT" >&2
    exit 1
  fi
  printf '%s\n' "$DRY_OUT" | grep -E '^(== |   \[dry-run\]|   (OK|WARN|INFO))' || true
  echo "[dry-run] 2/4 $WRAPPER init --demo  (DB: $DB; si ya existe NO se toca)"
  echo "[dry-run] 3/4 $WRAPPER doctor --json --skills-dir $SKILLS_DIR"
  echo "[dry-run] 4/4 $WRAPPER suggest plan --on $ON ; $WRAPPER digest morning --on $ON"
  echo "[dry-run] resumen final + próximos pasos (Telegram / LLM / systemd)"
  echo "[dry-run] sin cambios en el sistema."
  exit 0
fi

START="$("$PY_BIN" -c 'import time; print(f"{time.time():.3f}")')"
echo "== GrocerClaw quickstart (1 comando) =="
echo "== 1/4 install.sh =="
if ! INSTALL_OUT="$(bash "$ROOT/install.sh" 2>&1)"; then
  printf '%s\n' "$INSTALL_OUT" >&2
  exit 1
fi
printf '%s\n' "$INSTALL_OUT" | grep -E '^(== |   (OK|WARN|INFO))' || true
if [ ! -x "$WRAPPER" ]; then
  echo "ERROR: no se encontró el wrapper instalado en $WRAPPER" >&2
  exit 1
fi
export GROCERCLAW_RUNTIME="$RUNTIME"
export GROCERCLAW_DB="$DB"
export GROCERCLAW_SKILLS_DIR="$SKILLS_DIR"

echo "== 2/4 DB demo → $DB =="
mkdir -p "$(dirname "$DB")"
SEEDED="no"
if [ -f "$DB" ]; then
  echo "   DB ya existe: NO se toca (bórrala o usa 'grocerclaw demo --force' para resembrar)"
else
  INIT_JSON="$("$WRAPPER" init --demo)"
  INIT_TXT="$("$PY_BIN" -c 'import json,sys; d=json.loads(sys.argv[1]); print(", ".join(f"{k}={v}" for k,v in d["counts"].items()))' "$INIT_JSON")"
  echo "   init --demo OK: $INIT_TXT"
  SEEDED="sí"
fi

echo "== 3/4 doctor --json =="
DOCTOR_JSON="$("$WRAPPER" doctor --json --skills-dir "$SKILLS_DIR")"
echo "   doctor: verdict=$("$PY_BIN" -c 'import json,sys; print(json.loads(sys.argv[1])["verdict"])' "$DOCTOR_JSON")"

echo "== 4/4 suggest plan + digest morning =="
PLAN_JSON="$("$WRAPPER" suggest plan --on "$ON")"
DIGEST_JSON="$("$WRAPPER" digest morning --on "$ON")"


"$PY_BIN" - "$DOCTOR_JSON" "$PLAN_JSON" "$DIGEST_JSON" "$START" "$DB" "$SEEDED" <<'PY'
import json, sys, time
doctor = json.loads(sys.argv[1]); plan = json.loads(sys.argv[2])
digest = json.loads(sys.argv[3]); start_ts = float(sys.argv[4])
db = sys.argv[5]; seeded = sys.argv[6]
elapsed = f"{time.time() - start_ts:.1f}"

def eur(v):
    return f"{float(v):.2f}".replace(".", ",") + " €"

verdict = doctor["verdict"]
llm = doctor["llm_endpoint"]
if llm.get("ok"):
    llm_txt = f"LLM OK ({llm.get('url')})"
elif llm.get("configured"):
    llm_txt = f"LLM no responde ({llm.get('error')}) → fallback heurístico para OCR"
else:
    llm_txt = "LLM sin configurar (export GROCERCLAW_LLM_URL=...) → fallback heurístico para OCR"
cad = int((digest.get("expiring") or {}).get("count") or 0)
stock = int((digest.get("low_stock") or {}).get("total_count") or 0)
items = [i["product"] for i in plan.get("items", [])]
sections = ", ".join(digest.get("sections") or [])
print("")
print("== Resumen ==")
print(f"Listo en {elapsed}s: verdict={verdict} · DB demo "
      f"{'recién sembrada' if seeded == 'sí' else 'ya existía (no tocada)'} en {db}")
print(f"LLM: {llm_txt}")
print(f"Plan de compra: {plan['count']} items ~{eur(plan['total_est'])} → {', '.join(items)}")
print(f"Digest: {cad} caducan pronto · stock bajo {stock} avisos · secciones: {sections}")
print("")
print("Próximos pasos opcionales:")
print("  • LLM: export GROCERCLAW_LLM_URL=http://127.0.0.1:8000/v1  (vLLM/Ollama/llama.cpp) · suscripción: + GROCERCLAW_LLM_API_KEY=sk-...")
print("  • Telegram: export GROCERCLAW_TELEGRAM_BOT_TOKEN=... y openclaw onboard")
print("  • Backup diario: ./install.sh --systemd · Docker: docker/README.md · Sandbox: deploy/sandbox_bootstrap.sh")
PY
