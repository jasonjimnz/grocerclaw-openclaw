#!/usr/bin/env bash
# install.sh — single-machine portable installation of GrocerClaw.
#
#   ./install.sh [--dry-run] [--force] [--force-provider] [--with-ocr]
#                [--systemd] [--skills-dir DIR] [--help]
#
# Idempotente: copia el runtime a ~/.grocerclaw/runtime, el wrapper
# bin/grocerclaw, las skills a ~/.openclaw/workspace/skills (o --skills-dir),
# SOUL.md/AGENTS.md al workspace (sin pisar salvo --force), genera un snippet
# de proveedor LLM OpenAI-compatible local (auth: none) y, opcionalmente,
# systemd user units para backup. Al terminar ejecuta `grocerclaw doctor`.
#
# Variables: GROCERCLAW_RUNTIME, GROCERCLAW_DB, GROCERCLAW_LLM_URL,
#   GROCERCLAW_LLM_MODEL, GROCERCLAW_SKILLS_DIR, OPENCLAW_WORKSPACE,
#   GROCERCLAW_TELEGRAM_BOT_TOKEN (opcional; nunca se imprime ni se guarda).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY_RUN=0
FORCE=0
FORCE_PROVIDER=0
WITH_OCR=0
SYSTEMD=0
SKILLS_DIR_OPT=""
WORKSPACE_OPT=""

usage() {
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --force) FORCE=1 ;;
    --force-provider) FORCE_PROVIDER=1 ;;
    --with-ocr) WITH_OCR=1 ;;
    --systemd) SYSTEMD=1 ;;
    --skills-dir)
      [ $# -ge 2 ] || { echo "ERROR: --skills-dir requiere un directorio" >&2; exit 2; }
      SKILLS_DIR_OPT="$2"; shift ;;
    --skills-dir=*) SKILLS_DIR_OPT="${1#--skills-dir=}" ;;
    --help|-h) usage; exit 0 ;;
    *) echo "ERROR: opción desconocida: $1 (usa --help)" >&2; exit 2 ;;
  esac
  shift
done

say() { printf '%s\n' "$*"; }
dry_note() { if [ "$DRY_RUN" = 1 ]; then say "   [dry-run] $*"; fi; }

HOME_DIR="${HOME:?HOME no está definido}"
RUNTIME="${GROCERCLAW_RUNTIME:-$HOME_DIR/.grocerclaw/runtime}"
WORKSPACE="${WORKSPACE_OPT:-${OPENCLAW_WORKSPACE:-$HOME_DIR/.openclaw/workspace}}"
SKILLS_DIR="${SKILLS_DIR_OPT:-${GROCERCLAW_SKILLS_DIR:-$WORKSPACE/skills}}"
LLM_URL="${GROCERCLAW_LLM_URL:-http://127.0.0.1:8000/v1}"
LLM_MODEL="${GROCERCLAW_LLM_MODEL:-nvidia/Qwen3.8-27B-NVFP4}"
WRAPPER="$RUNTIME/bin/grocerclaw"

say "== GrocerClaw install =="
say "   repo:      $ROOT"
say "   runtime:   $RUNTIME"
say "   workspace: $WORKSPACE"
say "   skills:    $SKILLS_DIR"
say "   modo:      $([ "$DRY_RUN" = 1 ] && echo 'dry-run (sin efectos)' || echo 'instalación')"

# --- 1. Detecciones --------------------------------------------------------
say "== 1/7 Detecciones =="
PY_BIN="$(command -v python3 || true)"
if [ -z "$PY_BIN" ]; then
  say "ERROR: python3 no encontrado. Instala Python >= 3.10 (p. ej. apt-get install python3)." >&2
  exit 1
fi
PY_VER="$("$PY_BIN" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')"
if ! "$PY_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
  say "ERROR: Python $PY_VER demasiado antiguo; se requiere >= 3.10." >&2
  exit 1
fi
say "   OK   python3 $PY_VER ($PY_BIN)"

NODE_BIN="$(command -v node || true)"
NPM_BIN="$(command -v npm || true)"
OPENCLAW_BIN="$(command -v openclaw || true)"
if [ -n "$NODE_BIN" ] && [ -n "$NPM_BIN" ]; then
  say "   OK   node $(node --version 2>/dev/null | head -1) · npm $(npm --version 2>/dev/null | head -1)"
else
  say "   WARN node/npm no encontrados (OpenClaw requiere Node >= 22.19)."
  say "        Instálalos:  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - && sudo apt-get install -y nodejs"
  say "        (o descarga desde https://nodejs.org) y después:  npm install -g openclaw && openclaw onboard"
fi
if [ -n "$OPENCLAW_BIN" ]; then
  say "   OK   openclaw $(openclaw --version 2>/dev/null | head -1) ($OPENCLAW_BIN)"
else
  say "   WARN openclaw no encontrado en PATH (la CLI de GrocerClaw funciona igual sin agente)."
  say "        Instálalo con:  npm install -g openclaw && openclaw onboard"
fi

TESS_BIN="$(command -v tesseract || true)"
install_with_ocr() {
  if [ -n "$TESS_BIN" ]; then
    say "   OK   tesseract $(tesseract --version 2>&1 | head -1)"
    return 0
  fi
  say "   WARN tesseract no instalado: el OCR de recibos quedará deshabilitado (el resto funciona)."
  say "        Instálalo con una de estas (según tu sistema):"
  say "          Debian/Ubuntu:  sudo apt-get install -y tesseract-ocr tesseract-ocr-spa tesseract-ocr-eng"
  say "          macOS (brew):   brew install tesseract tesseract-lang"
  say "          Fedora (dnf):   sudo dnf install -y tesseract tesseract-langpack-spa"
  if [ "$WITH_OCR" = 1 ]; then
    if [ "$DRY_RUN" = 1 ]; then
      say "   [dry-run] --with-ocr intentaría instalar tesseract con el gestor de paquetes del sistema"
      return 0
    fi
    say "   --with-ocr: intentando instalar tesseract..."
    set +e
    if command -v apt-get >/dev/null 2>&1; then
      if sudo -n true 2>/dev/null; then
        sudo -n apt-get update -qq && sudo -n apt-get install -y -qq tesseract-ocr tesseract-ocr-spa tesseract-ocr-eng
      else
        say "   WARN sin sudo sin contraseña; ejecuta manualmente: sudo apt-get install -y tesseract-ocr tesseract-ocr-spa tesseract-ocr-eng"
      fi
    elif command -v brew >/dev/null 2>&1; then
      brew install tesseract tesseract-lang
    elif command -v dnf >/dev/null 2>&1; then
      sudo -n dnf install -y tesseract tesseract-langpack-spa 2>/dev/null || \
        say "   WARN ejecuta manualmente: sudo dnf install -y tesseract tesseract-langpack-spa"
    else
      say "   WARN no se detectó apt-get/brew/dnf; instala tesseract manualmente."
    fi
    rc=$?
    set -e
    if [ "$rc" = 0 ] && command -v tesseract >/dev/null 2>&1; then
      say "   OK   tesseract instalado: $(tesseract --version 2>&1 | head -1)"
    else
      say "   WARN no se pudo instalar tesseract automáticamente; el resto de GrocerClaw sigue funcionando."
    fi
  fi
}
install_with_ocr

# --- 2. Runtime + wrapper --------------------------------------------------
say "== 2/7 Runtime + wrapper → $RUNTIME =="
if [ "$DRY_RUN" = 1 ]; then
  dry_note "copiar $ROOT/grocerclaw → $RUNTIME/grocerclaw"
  dry_note "escribir wrapper $WRAPPER"
else
  mkdir -p "$RUNTIME" "$RUNTIME/bin" "$RUNTIME/data"
  rm -rf "$RUNTIME/grocerclaw"
  cp -R "$ROOT/grocerclaw" "$RUNTIME/grocerclaw"
  find "$RUNTIME/grocerclaw" -name '__pycache__' -type d -prune -exec rm -rf {} +
  cat > "$WRAPPER" <<'WRAP'
#!/usr/bin/env bash
# Wrapper de GrocerClaw instalado con ./install.sh.
set -euo pipefail
RUNTIME="${GROCERCLAW_RUNTIME:-$HOME/.grocerclaw/runtime}"
export PYTHONPATH="$RUNTIME${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m grocerclaw.cli --db "${GROCERCLAW_DB:-$RUNTIME/data/grocerclaw.db}" "$@"
WRAP
  chmod +x "$WRAPPER"
  say "   OK   runtime y wrapper listos"
fi

# --- 3. Skills -------------------------------------------------------------
say "== 3/7 Skills → $SKILLS_DIR =="
if [ "$DRY_RUN" = 1 ]; then
  dry_note "copiar $(ls "$ROOT/skills" 2>/dev/null | tr '\n' ' ') → $SKILLS_DIR/<skill>/SKILL.md (wrapper $WRAPPER)"
else
  mkdir -p "$SKILLS_DIR"
  for sk in "$ROOT"/skills/*/SKILL.md; do
    [ -f "$sk" ] || continue
    name="$(basename "$(dirname "$sk")")"
    mkdir -p "$SKILLS_DIR/$name"
    sed -e "s#~/.grocerclaw/runtime/bin/grocerclaw#$WRAPPER#g" \
        -e "s#/sandbox/grocerclaw-runtime/bin/grocerclaw#$WRAPPER#g" \
        "$sk" > "$SKILLS_DIR/$name/SKILL.md"
  done
  say "   OK   skills copiadas ($(find "$SKILLS_DIR" -maxdepth 2 -name SKILL.md | wc -l | tr -d ' '))"
fi

# --- 4. SOUL.md / AGENTS.md ------------------------------------------------
say "== 4/7 SOUL.md y AGENTS.md → $WORKSPACE =="
for f in SOUL.md AGENTS.md; do
  src="$ROOT/deploy/$f"
  dst="$WORKSPACE/$f"
  [ -f "$src" ] || continue
  if [ -f "$dst" ] && [ "$FORCE" != 1 ]; then
    if cmp -s "$src" "$dst"; then
      say "   OK   $f ya existe (idéntico)"
    else
      say "   WARN $dst ya existe y difiere; no se pisa (usa --force)"
    fi
  elif [ "$DRY_RUN" = 1 ]; then
    dry_note "copiar $src → $dst"
  else
    mkdir -p "$WORKSPACE"
    cp "$src" "$dst"
    say "   OK   $f copiado"
  fi
done

# --- 5. Snippet configuración OpenClaw --------------------------------------
say "== 5/7 Configuración OpenClaw (proveedor local OpenAI-compatible) =="
SNIPPET="$WORKSPACE/grocerclaw-provider.snippet.json"
SNIPPET_JSON="$("$PY_BIN" - "$LLM_URL" "$LLM_MODEL" <<'PY'
import json, sys
url, model = sys.argv[1], sys.argv[2]
snippet = {
    "models": {
        "providers": {
            "grocerclaw-local": {
                "baseUrl": url,
                "apiKey": "none",
                "auth": "none",
                "api": "openai-completions",
                "models": [{
                    "id": model,
                    "name": model,
                    "contextWindow": 128000,
                    "maxTokens": 8192,
                }],
            }
        }
    },
    "agents": {"defaults": {"model": {"primary": f"grocerclaw-local/{model}"}}},
}
print(json.dumps(snippet, ensure_ascii=False, indent=2))
PY
)"
OPENCLAW_CFG="$HOME_DIR/.openclaw/openclaw.json"
SNIPPET_EXISTS=0
[ -f "$SNIPPET" ] && SNIPPET_EXISTS=1
if [ "$SNIPPET_EXISTS" = 1 ] && [ "$FORCE_PROVIDER" != 1 ]; then
  say "   WARN snippet ya existe: $SNIPPET (no se pisa; usa --force-provider para regenerarlo)"
elif [ "$DRY_RUN" = 1 ]; then
  dry_note "escribir snippet $SNIPPET (baseUrl=$LLM_URL, modelo=$LLM_MODEL, auth=none)"
else
  mkdir -p "$WORKSPACE"
  printf '%s\n' "$SNIPPET_JSON" > "$SNIPPET"
  say "   OK   snippet escrito: $SNIPPET (baseUrl=$LLM_URL, modelo=$LLM_MODEL, auth=none)"
fi
if [ -f "$OPENCLAW_CFG" ] && [ "$FORCE_PROVIDER" != 1 ]; then
  say "   WARN OpenClaw ya tiene configuración ($OPENCLAW_CFG): NO se pisa."
  say "        Aplica solo el proveedor con:  openclaw config patch --file \"$SNIPPET\""
  say "        (o re-ejecuta con --force-provider para forzar el snippet/patch)"
elif [ -z "$OPENCLAW_BIN" ]; then
  say "   INFO OpenClaw no instalado: cuando lo instales aplica el snippet con"
  say "        openclaw config patch --file \"$SNIPPET\""
else
  if [ "$DRY_RUN" = 1 ]; then
    dry_note "openclaw config patch --file $SNIPPET"
  else
    set +e
    "$OPENCLAW_BIN" config patch --file "$SNIPPET" >/dev/null 2>&1
    rc=$?
    set -e
    if [ "$rc" = 0 ]; then
      say "   OK   proveedor aplicado con openclaw config patch"
    else
      say "   WARN no se pudo aplicar automáticamente; ejecuta: openclaw config patch --file \"$SNIPPET\""
    fi
  fi
fi

# --- 6. Telegram opcional ---------------------------------------------------
say "== 6/7 Telegram (opcional) =="
if [ -n "${GROCERCLAW_TELEGRAM_BOT_TOKEN:-}" ]; then
  TOK_LEN=${#GROCERCLAW_TELEGRAM_BOT_TOKEN}
  TOK_PREFIX="${GROCERCLAW_TELEGRAM_BOT_TOKEN:0:4}"
  say "   INFO token de Telegram detectado ($TOK_PREFIX…, $TOK_LEN chars): NO se imprime ni se guarda en el repo."
  say "   Configúralo en OpenClaw (sin pegarlo en el repo):"
  say "     openclaw config set channels.telegram.botToken \"<TU_TOKEN>\""
  say "     openclaw config set channels.telegram.allowFrom '[\\\"<TU_CHAT_ID>\\\"]'"
  say "   o exporta GROCERCLAW_TELEGRAM_BOT_TOKEN y usa el canal oficial de OpenClaw (Telegram)."
else
  say "   INFO sin GROCERCLAW_TELEGRAM_BOT_TOKEN: canal Telegram omitido (opcional)."
fi

# --- 7. systemd user units (opcional) ---------------------------------------
say "== 7/7 systemd user units (opcional) =="
UNITS_DIR="$HOME_DIR/.config/systemd/user"
if [ "$SYSTEMD" != 1 ]; then
  say "   INFO omitido (usa --systemd para instalar grocerclaw-backup.timer)"
else
  if [ "$DRY_RUN" = 1 ]; then
    dry_note "escribir $UNITS_DIR/grocerclaw-backup.service y .timer (03:15, Persistent=true)"
    [ -n "$OPENCLAW_BIN" ] && dry_note "habilitar gateway openclaw si existe la unidad openclaw-gateway"
  else
    mkdir -p "$UNITS_DIR"
    cat > "$UNITS_DIR/grocerclaw-backup.service" <<UNIT
[Unit]
Description=GrocerClaw SQLite backup
After=default.target

[Service]
Type=oneshot
ExecStartPre=/bin/mkdir -p $RUNTIME/backups
ExecStart=$WRAPPER backup --out $RUNTIME/backups/grocerclaw-%%Y%%m%%d-%%H%%M%%S.db
UNIT
    cat > "$UNITS_DIR/grocerclaw-backup.timer" <<UNIT
[Unit]
Description=GrocerClaw nightly backup (03:15)

[Timer]
OnCalendar=*-*-* 03:15:00
Persistent=true

[Install]
WantedBy=timers.target
UNIT
    set +e
    systemctl --user daemon-reload >/dev/null 2>&1
    systemctl --user enable --now grocerclaw-backup.timer >/dev/null 2>&1
    rc=$?
    set -e
    if [ "$rc" = 0 ]; then
      say "   OK   grocerclaw-backup.timer habilitado (03:15, rotación gestionada por backups/)"
    else
      say "   WARN unidades escritas en $UNITS_DIR; no se pudo habilitar el timer ahora (ejecuta: systemctl --user daemon-reload && systemctl --user enable --now grocerclaw-backup.timer)"
    fi
    if [ -n "$OPENCLAW_BIN" ]; then
      if systemctl --user show openclaw-gateway -p LoadState --value 2>/dev/null | grep -q loaded; then
        systemctl --user enable --now openclaw-gateway >/dev/null 2>&1 || \
          say "   WARN no se pudo habilitar openclaw-gateway; revisa systemctl --user status openclaw-gateway"
      else
        say "   INFO gateway openclaw sin unidad user; instálalo con: openclaw onboard (o openclaw gateway install)"
      fi
    fi
  fi
fi

# --- Final: doctor + próximos pasos ----------------------------------------
say "== Doctor y próximos pasos =="
if [ "$DRY_RUN" = 1 ]; then
  dry_note "$WRAPPER doctor --skills-dir \"$SKILLS_DIR\""
  say "Próximos pasos (tras ejecutar sin --dry-run):"
  say "  1) export PATH=\"$RUNTIME/bin:\$PATH\""
  say "  2) $WRAPPER init --demo     # DB demo determinista (o exporta GROCERCLAW_DB=...)"
  say "  3) export GROCERCLAW_LLM_URL=\"$LLM_URL\" GROCERCLAW_LLM_MODEL=\"$LLM_MODEL\""
  say "  4) $WRAPPER doctor"
  say "  5) Telegram: GROCERCLAW_TELEGRAM_BOT_TOKEN=... y openclaw onboard"
  say "[dry-run] sin cambios en el sistema."
else
  "$WRAPPER" doctor --skills-dir "$SKILLS_DIR" || true
  say ""
  say "Instalación completada. Próximos pasos:"
  say "  1) export PATH=\"$RUNTIME/bin:\$PATH\"   # o usa $WRAPPER"
  say "  2) $WRAPPER init --demo                  # DB demo determinista (o exporta GROCERCLAW_DB=...)"
  say "  3) export GROCERCLAW_LLM_URL=\"$LLM_URL\" GROCERCLAW_LLM_MODEL=\"$LLM_MODEL\""
  say "  4) $WRAPPER doctor                       # verdict ok / ok_with_warnings / needs_setup"
  say "  5) Telegram: GROCERCLAW_TELEGRAM_BOT_TOKEN=... y openclaw onboard"
fi
say "OK install completado$([ "$DRY_RUN" = 1 ] && echo ' (dry-run)')"
