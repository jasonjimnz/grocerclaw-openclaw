#!/usr/bin/env bash
# bootstrap_remote.sh — runs on the OpenShell sandbox host (invoked by
# deploy/sandbox_bootstrap.sh). See comments in sandbox_bootstrap.sh.
set -euo pipefail

STAGE_SRC="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
export PATH="$HOME/.local/bin:$PATH"
RUNTIME="${GROCERCLAW_RUNTIME:-$HOME/.grocerclaw/runtime}"
VENDOR="$RUNTIME/vendor/sandbox"
PROD_DB="$RUNTIME/data/grocerclaw.db"
SB="grocerclaw"
WORK="$(mktemp -d /tmp/grocerclaw-sb-stage.XXXXXX)"
trap 'rm -rf "$WORK"' EXIT

echo "== 1/6 Comprobando sandbox '$SB'"
nemoclaw "$SB" status >/dev/null
openshell sandbox list | grep -q "$SB"

echo "== 2/6 Bundle portable de tesseract+PIL (vendor en host; caché idempotente)"
mkdir -p "$VENDOR"
BUNDLE="$VENDOR/tesseract.tar.gz"
if [ ! -s "$BUNDLE" ]; then
  echo "   construyendo $BUNDLE con docker debian:trixie-slim..."
  docker run --rm debian:trixie-slim bash -c '
set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null
apt-get install -y -qq --no-install-recommends tesseract-ocr tesseract-ocr-spa tesseract-ocr-eng tesseract-ocr-osd python3-pil >/dev/null
mkdir -p /bundle/bin /bundle/lib /bundle/tessdata /bundle/python
cp /usr/bin/tesseract /bundle/bin/
TESSDIR=$(dirname $(find /usr/share/tesseract-ocr -name eng.traineddata | head -1))
cp "$TESSDIR"/eng.traineddata "$TESSDIR"/spa.traineddata "$TESSDIR"/osd.traineddata /bundle/tessdata/
cp -r /usr/lib/python3/dist-packages/PIL /bundle/python/
LIBS=$(ldd /usr/bin/tesseract /bundle/python/PIL/*.so 2>/dev/null | awk "/=> \\//{print \$3} /^\\//{print \$1}" | sort -u)
for l in $LIBS; do
  b=$(basename "$l")
  case "$b" in libc.so.6|ld-linux-x86-64.so.2|libm.so.6|libdl.so.2|libpthread.so.0|librt.so.1|libresolv.so.2) continue;; esac
  cp -L "$l" /bundle/lib/ 2>/dev/null || true
done
tar -C /bundle -czf - .
' > "$BUNDLE"
fi
HASH="$(sha256sum "$BUNDLE" | awk '{print $1}')"

echo "== 3/6 Preparando stage (runtime + DB copia read-only + skills)"
mkdir -p "$WORK/grocerclaw-runtime/bin" "$WORK/grocerclaw-runtime/data"
cp -r "$RUNTIME/grocerclaw" "$WORK/grocerclaw-runtime/grocerclaw"
find "$WORK/grocerclaw-runtime" -name __pycache__ -type d -prune -exec rm -rf {} +
cp "$STAGE_SRC/wrapper-grocerclaw" "$WORK/grocerclaw-runtime/bin/grocerclaw"
cp "$STAGE_SRC/vllm-proxy.mjs" "$WORK/grocerclaw-runtime/bin/vllm-proxy.mjs"
# Copia de la DB real SIN escribir en ella (sqlite3 API backup en modo ro)
python3 - "$PROD_DB" "$WORK/grocerclaw-runtime/data/grocerclaw.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=10)
dst = sqlite3.connect(sys.argv[2])
try:
    src.backup(dst)
finally:
    dst.close(); src.close()
PY

echo "== 4/6 Subiendo tesseract+PIL, runtime, wrapper, proxy, DB copia y skills"
nemoclaw "$SB" exec --timeout 30 -- sh -c \
  'mkdir -p /sandbox/vendor/tesseract /sandbox/grocerclaw-runtime/bin /sandbox/grocerclaw-runtime/data /sandbox/.openclaw/workspace/skills' >/dev/null
CUR_HASH="$(nemoclaw "$SB" exec --timeout 20 -- sh -c \
  'cat /sandbox/vendor/tesseract/.bundle_sha256 2>/dev/null || true' 2>/dev/null | tr -d '\r\n ' || true)"
if [ "$CUR_HASH" != "$HASH" ]; then
  nemoclaw "$SB" upload "$BUNDLE" /sandbox/tesseract.tar.gz 2>&1 | tail -1
  nemoclaw "$SB" exec --timeout 60 -- sh -c \
    "rm -rf /sandbox/vendor/tesseract/* && tar -xzf /sandbox/tesseract.tar.gz -C /sandbox/vendor/tesseract && rm -f /sandbox/tesseract.tar.gz && printf '%s' '$HASH' > /sandbox/vendor/tesseract/.bundle_sha256" >/dev/null
else
  echo "   bundle en sandbox ya actualizado ($HASH)"
fi
nemoclaw "$SB" exec --timeout 30 -- sh -c 'rm -rf /sandbox/grocerclaw-runtime/grocerclaw /sandbox/.openclaw/workspace/skills' >/dev/null
nemoclaw "$SB" upload "$WORK/grocerclaw-runtime/grocerclaw" /sandbox/grocerclaw-runtime/ 2>&1 | tail -1
nemoclaw "$SB" upload "$WORK/grocerclaw-runtime/bin/grocerclaw" /sandbox/grocerclaw-runtime/bin/grocerclaw 2>&1 | tail -1
nemoclaw "$SB" upload "$WORK/grocerclaw-runtime/bin/vllm-proxy.mjs" /sandbox/grocerclaw-runtime/bin/vllm-proxy.mjs 2>&1 | tail -1
nemoclaw "$SB" upload "$WORK/grocerclaw-runtime/data/grocerclaw.db" /sandbox/grocerclaw-runtime/data/grocerclaw.db 2>&1 | tail -1
nemoclaw "$SB" upload "$STAGE_SRC/skills" /sandbox/.openclaw/workspace/ 2>&1 | tail -1
nemoclaw "$SB" exec --timeout 30 -- sh -c 'chmod +x /sandbox/grocerclaw-runtime/bin/grocerclaw' >/dev/null

echo "== 5/6 Verifying inside sandbox (CLI, DB copy, tesseract, PIL, skills)"
nemoclaw "$SB" exec --timeout 60 -- sh -c '
set -e
cd /sandbox/grocerclaw-runtime
./bin/grocerclaw stores list >/dev/null
V=/sandbox/vendor/tesseract
LD_LIBRARY_PATH="$V/lib" TESSDATA_PREFIX="$V/tessdata" "$V/bin/tesseract" --version | head -1
LD_LIBRARY_PATH="$V/lib" TESSDATA_PREFIX="$V/tessdata" "$V/bin/tesseract" --list-langs | grep -q "^spa$"
python3 -c "import sys; sys.path.insert(0, \"$V/python\"); import PIL; print(\"PIL\", PIL.__version__)"
ls /sandbox/.openclaw/workspace/skills | wc -l
echo "   sandbox: CLI OK · DB copy OK · tesseract + spa/eng/osd · PIL OK"
' 2>&1 | tail -5
READY="$(nemoclaw "$SB" skill list 2>/dev/null | grep "openclaw-workspace" | grep "✓ ready" | wc -l | tr -d ' ')"
[ "$READY" -ge 6 ] || { echo "MISSING: ready skills in workspace = $READY (expected >=6)" >&2; exit 1; }

echo "== 6/6 Bootstrap sandbox OK (idempotente)"
