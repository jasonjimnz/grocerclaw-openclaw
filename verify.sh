#!/usr/bin/env bash
# verify.sh — verificación local de GrocerClaw (sin remoto, solo stdlib Python).
# Comprueba: esquema SQLite, CLI determinista (JSON estable), idempotencia del
# esquema y cobertura de los subcomandos del CLI.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON:-python3}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
DB="$TMP/verify.db"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"

pass=0
fail=0
check() { # check <nombre> <cmd...>
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then echo "  OK   $name"; pass=$((pass+1));
  else echo "  FAIL $name"; fail=$((fail+1)); fi
}

cli() { "$PY" -m grocerclaw.cli --db "$DB" "$@"; }

echo "== 1. Esquema SQLite =="
"$PY" - "$DB" <<'PY'
import sys
from grocerclaw import db
p = sys.argv[1]
db.init_db(db_path=p)
c = db.connect(p)
tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
expected = {"profiles","stores","prices","inventory","cart","trips","trip_items",
            "receipts","expenses","goals","settings"}
missing = expected - tables
assert not missing, f"faltan tablas: {missing}"
assert c.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
c.close()
PY
check "tablas del esquema v1 + WAL" true

echo "== 2. Idempotencia del esquema (migrate x3) =="
"$PY" - "$DB" <<'PY'
import sys
from grocerclaw import db
p = sys.argv[1]
before = None
for _ in range(3):
    db.init_db(db_path=p)
    c = db.connect(p)
    cur = sorted(r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
    c.close()
    if before is not None:
        assert cur == before, "esquema cambió entre migraciones"
    before = cur
PY
check "init_db idempotente" true

echo "== 3. CLI determinista (misma salida en 2 ejecuciones) =="
for cmd in "stores list" "cart list" "inv list" "trip list" "expense summary" \
           "goal status" "alerts" "settings list" "price list"; do
  a="$(cli $cmd)"
  b="$(cli $cmd)"
  [ "$a" = "$b" ] || { echo "  no determinista: $cmd"; fail=$((fail+1)); continue; }
  echo "$a" | "$PY" -c 'import json,sys; d=json.load(sys.stdin); assert isinstance(d, dict)'
  check "determinista+JSON: comando $cmd" true
done

echo "== 4. Cobertura de subcomandos =="
check "stores add" bash -c "$PY -m grocerclaw.cli --db '$DB' stores add Mercadona | grep -q Mercadona"
check "stores update" bash -c "$PY -m grocerclaw.cli --db '$DB' stores update Mercadona --notes super | grep -q super"
check "stores list" bash -c "$PY -m grocerclaw.cli --db '$DB' stores list | grep -q Mercadona"
check "price set" bash -c "$PY -m grocerclaw.cli --db '$DB' price set Mercadona 'arroz' 1.25 | grep -q 1.25"
check "cart add" bash -c "$PY -m grocerclaw.cli --db '$DB' cart add tomate --qty 2 --unit kg --price 1.60 --store Mercadona | grep -q tomate"
check "cart add 2" bash -c "$PY -m grocerclaw.cli --db '$DB' cart add 'arroz' --qty 1 --price 1.15 --store Mercadona | grep -q arroz"
check "cart list" bash -c "$PY -m grocerclaw.cli --db '$DB' cart list | grep -q '\"total\": 4.35'"
check "trip finish" bash -c "$PY -m grocerclaw.cli --db '$DB' trip finish --store Mercadona --date 2026-12-17 | grep -q '\"status\": \"ok\"'"
check "inv list" bash -c "$PY -m grocerclaw.cli --db '$DB' inv list | grep -q tomate"
check "inv adjust" bash -c "$PY -m grocerclaw.cli --db '$DB' inv adjust tomate -1 | grep -q '\"quantity\": 1.0'"
check "receipt ocr (registro)" bash -c "$PY - '$DB' <<'PY'
import sys
from grocerclaw import db
from grocerclaw.services import receipts as r
c = db.connect(sys.argv[1]); db.init_db(c)
with c:
    cur = c.execute(\"INSERT INTO receipts(image_path, ocr_text) VALUES ('mock.png','TOMATE 2 kg 1.60')\")
print(cur.lastrowid)
c.close()
PY"
check "receipt apply" bash -c "$PY -m grocerclaw.cli --db '$DB' receipt apply 1 --items '[{\"product\":\"tomate\",\"qty\":2,\"unit\":\"kg\",\"price\":1.6}]' --store Mercadona --date 2026-12-17 | grep -q '\"total\": 3.2'"
check "expense add" bash -c "$PY -m grocerclaw.cli --db '$DB' expense add 10 --store Mercadona --category alimentacion --date 2026-12-17 | grep -q 10.0"
check "expense summary" bash -c "$PY -m grocerclaw.cli --db '$DB' expense summary --period week --on 2026-12-17 | grep -q '\"total\": 17.55'"
check "goal set" bash -c "$PY -m grocerclaw.cli --db '$DB' goal set Alimentacion 100 month --category alimentacion | grep -q 100.0"
check "goal status" bash -c "$PY -m grocerclaw.cli --db '$DB' goal status --on 2026-12-17 | grep -q '\"spent\": 17.55'"
check "alerts" bash -c "$PY -m grocerclaw.cli --db '$DB' alerts --on 2026-12-17 | grep -q '\"count\":'"
check "inv adjust caducidad 1" bash -c "$PY -m grocerclaw.cli --db '$DB' inv adjust yogur 2 --unit ud --expires 2026-12-18 >/dev/null"
check "inv adjust caducidad 2" bash -c "$PY -m grocerclaw.cli --db '$DB' inv adjust pan 1 --unit ud --expires 2026-12-19 >/dev/null"
check "inv adjust caducidad 3" bash -c "$PY -m grocerclaw.cli --db '$DB' inv adjust leche 1 --unit ud --expires 2026-12-20 >/dev/null"
check "price leche ud" bash -c "$PY -m grocerclaw.cli --db '$DB' price set Mercadona leche 0.95 --unit ud | grep -q '\"unit_price\": 0.95'"
check "suggest plan json" bash -c "$PY -m grocerclaw.cli --db '$DB' suggest plan --on 2026-12-17 | grep -q '\"total_est\": 0.95'"
check "suggest plan caducidad" bash -c "$PY -m grocerclaw.cli --db '$DB' suggest plan --on 2026-12-17 | grep -q 'reponer si se acaba'"
check "suggest plan count 3" bash -c "$PY -m grocerclaw.cli --db '$DB' suggest plan --on 2026-12-17 | grep -q '\"count\": 3'"
check "suggest plan --add" bash -c "$PY -m grocerclaw.cli --db '$DB' suggest plan --on 2026-12-17 --add --max 1 | grep -q '\"added_count\": 1'"
check "digest línea semana compra" bash -c "$PY -m grocerclaw.cli --db '$DB' digest morning --on 2026-12-17 | grep -q 'Semana de compra: 3 items'"
check "cart clear" bash -c "$PY -m grocerclaw.cli --db '$DB' cart clear >/dev/null"
check "stores remove" bash -c "$PY -m grocerclaw.cli --db '$DB' stores remove Mercadona | grep -q '\"removed\": true'"

echo "== 4b. Portabilidad (T44): init --demo, doctor, install.sh =="
DEMO_DB="$TMP/demo.db"
DEMO_DB2="$TMP/demo2.db"
mkdir -p "$TMP/demo-home" "$TMP/empty-skills"
check "init --demo" bash -c "'$PY' -m grocerclaw.cli --db '$DEMO_DB' init --demo | grep -q '\"mode\": \"demo\"'"
check "init --demo 2" bash -c "'$PY' -m grocerclaw.cli --db '$DEMO_DB2' init --demo >/dev/null"
check "init --demo determinista (sha igual)" bash -c "[ \"\$(sha256sum '$DEMO_DB' | cut -d' ' -f1)\" = \"\$(sha256sum '$DEMO_DB2' | cut -d' ' -f1)\" ]"
check "init --demo existente falla sin --force" bash -c "'$PY' -m grocerclaw.cli --db '$DEMO_DB' init --demo | grep -q 'ya existe'"
check "init --demo --force" bash -c "'$PY' -m grocerclaw.cli --db '$DEMO_DB' init --demo --force | grep -q '\"status\": \"ok\"'"
check "init --demo counts" bash -c "'$PY' -m grocerclaw.cli --db '$DEMO_DB' report month --on 2026-12-19 | grep -q '\"count\": 8'"
check "doctor JSON sobre demo (verdict)" bash -c "env -u GROCERCLAW_LLM_URL -u GROCERCLAW_SKILLS_DIR HOME='$TMP/demo-home' '$PY' -m grocerclaw.cli --db '$DEMO_DB' doctor --skills-dir '$TMP/empty-skills' | grep -q '\"verdict\": \"needs_setup\"'"
check "doctor db integrity + counts" bash -c "env -u GROCERCLAW_LLM_URL -u GROCERCLAW_SKILLS_DIR HOME='$TMP/demo-home' '$PY' -m grocerclaw.cli --db '$DEMO_DB' doctor --skills-dir '$TMP/empty-skills' | grep -q '\"integrity\": \"ok\"'"
check "doctor no crea DB inexistente" bash -c "env -u GROCERCLAW_LLM_URL -u GROCERCLAW_SKILLS_DIR HOME='$TMP/demo-home' '$PY' -m grocerclaw.cli --db '$TMP/missing.db' doctor --skills-dir '$TMP/empty-skills' >/dev/null && [ ! -e '$TMP/missing.db' ]"
check "install.sh sintaxis" bash -n "$ROOT/install.sh"
check "install.sh --dry-run sin efectos" bash -c "HOME='$TMP/inst-home' GROCERCLAW_SKILLS_DIR='$TMP/inst-home/skills' GROCERCLAW_LLM_URL='http://127.0.0.1:8000/v1' bash '$ROOT/install.sh' --dry-run > '$TMP/install_dry.log' 2>&1 && [ ! -e '$TMP/inst-home' ] && grep -q 'dry-run' '$TMP/install_dry.log' && grep -q 'init --demo' '$TMP/install_dry.log'"

echo "== 4c. Quickstart (T47): quickstart.sh + grocerclaw demo =="
check "quickstart.sh sintaxis" bash -n "$ROOT/quickstart.sh"
check "quickstart --help" bash -c "'$ROOT/quickstart.sh' --help >/dev/null"
check "quickstart --dry-run sin efectos" bash -c "HOME='$TMP/qs-home' GROCERCLAW_SKILLS_DIR='$TMP/qs-home/skills' GROCERCLAW_DB='$TMP/qs-home/.grocerclaw/data/grocerclaw.db' env -u GROCERCLAW_LLM_URL -u GROCERCLAW_RUNTIME -u GROCERCLAW_TELEGRAM_BOT_TOKEN bash '$ROOT/quickstart.sh' --dry-run > '$TMP/qs_dry.log' 2>&1 && [ ! -e '$TMP/qs-home' ] && grep -q 'dry-run' '$TMP/qs_dry.log' && grep -q 'init --demo' '$TMP/qs_dry.log'"
QS_DEMO_DB="$TMP/qs_demo.db"
if env -u GROCERCLAW_LLM_URL -u GROCERCLAW_SKILLS_DIR "$PY" -m grocerclaw.cli --db "$QS_DEMO_DB" demo --on 2026-12-19 > "$TMP/qs_demo.json" 2>/dev/null && "$PY" - "$TMP/qs_demo.json" <<'PYDEMO'
import json, sys
d = json.load(open(sys.argv[1]))
assert d["mode"] == "demo" and d["seeded"] is True
assert d["verdict"] in ("ok", "ok_with_warnings", "needs_setup")
assert d["plan"]["count"] == 5 and d["plan"]["total_est"] == 6.8
assert d["digest"]["text"] and "Caducan pronto" in d["digest"]["text"]
PYDEMO
then check "grocerclaw demo JSON" true; else check "grocerclaw demo JSON" false; fi

echo "== 4d. LLM suscripción (T48): llm test sin key / mock con Bearer =="
LLM_MOCK_SCRIPT="$TMP/llm_mock_verify.py"
cat > "$LLM_MOCK_SCRIPT" <<'PYMOCK'
import json, os, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "sk-verify-test-key-1234567890"
MODEL = "mock-model"
seen = []

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        auth = self.headers.get("Authorization")
        seen.append(auth)
        if self.path != "/v1/models":
            self.send_response(404); self.end_headers(); return
        if auth != f"Bearer {KEY}":
            self.send_response(401); self.end_headers(); return
        body = json.dumps({"data": [{"id": MODEL}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *a):
        pass

srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
env = dict(os.environ)
for k in ("GROCERCLAW_LLM_URL", "GROCERCLAW_LLM_MODEL", "GROCERCLAW_LLM_API_KEY"):
    env.pop(k, None)
proc = subprocess.run([sys.executable, "-m", "grocerclaw.cli", "llm", "test", "--json",
                       "--base-url", url, "--model", MODEL, "--api-key", KEY],
                      capture_output=True, text=True, env=env, timeout=60)
srv.shutdown(); srv.server_close()
assert proc.returncode == 0, proc.stderr
raw = proc.stdout.strip()
d = json.loads(raw)
assert d["verdict"] == "ok" and d["model_present"] is True, d
assert d["auth"]["mode"] == "bearer" and KEY not in raw
assert d["auth"]["api_key_masked"].startswith(KEY[:7]) and "…" in d["auth"]["api_key_masked"]
assert any(a == f"Bearer {KEY}" for a in seen)
PYMOCK
check "llm test sin key → no_key" bash -c "env -u GROCERCLAW_LLM_URL -u GROCERCLAW_LLM_API_KEY -u GROCERCLAW_LLM_MODEL '$PY' -m grocerclaw.cli llm test --json > '$TMP/llm_nokey.json' 2>/dev/null && '$PY' - '$TMP/llm_nokey.json' <<'PYNK'
import json, sys
d = json.load(open(sys.argv[1]))
assert d['verdict'] == 'no_key'
assert 'GROCERCLAW_LLM_URL' in d['action']
PYNK"
check "llm test mock ok + key enmascarada" bash -c "env -u GROCERCLAW_LLM_URL -u GROCERCLAW_LLM_API_KEY -u GROCERCLAW_LLM_MODEL '$PY' '$LLM_MOCK_SCRIPT'"
check "ninguna key real en docs/skills/deploy" bash -c "! grep -rqE 'sk-[A-Za-z0-9]{20,}' '$ROOT/docs' '$ROOT/skills' '$ROOT/deploy' '$ROOT/README.md' '$ROOT/.env.example'"

echo "== 4e. Price watch + best-value (T49) =="
T49_DB="$TMP/t49.db"
T49="$PY -m grocerclaw.cli --db $T49_DB"
check "price watch add" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' price watch add --product tomate --lt 1.50 --store Lidl | grep -q '\"operator\": \"lt\"'"
check "price watch add gt global" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' price watch add --product arroz --gt 2.00 | grep -q '\"operator\": \"gt\"'"
check "price set dispara watch" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' price set Lidl tomate 1.40 --unit kg >/dev/null && '$PY' -m grocerclaw.cli --db '$T49_DB' price watch list | grep -q '\"triggered\": true'"
check "price watch list estado" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' price watch list | grep -q '\"last_price\": 1.4'"
check "price watch action_log price_alert" bash -c "'$PY' - '$T49_DB' <<'PYW'
import sqlite3, sys, json
c = sqlite3.connect(sys.argv[1]); c.row_factory = sqlite3.Row
r = c.execute(\"SELECT payload_json FROM action_log WHERE kind='price_alert'\").fetchone()
assert r is not None
p = json.loads(r[\"payload_json\"])
assert p[\"reversible\"] is False and p[\"severity\"] == \"info\"
assert p[\"product\"] == \"tomate\" and p[\"store\"] == \"Lidl\" and p[\"price\"] == 1.4
PYW"
check "digest morning incluye price_alerts" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' digest morning --on 2026-12-17 | grep -q '\"price_alerts\"'"
check "digest línea alerta precio" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' digest morning --on 2026-12-17 | grep -q '🏷️ Precio tomate en Lidl'"
check "alerts list price_alert" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' alerts --on 2026-12-17 | grep -q '\"type\": \"price_alert\"'"
check "price compare best-value json" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' price set Mercadona tomate 1.90 --unit kg >/dev/null && '$PY' -m grocerclaw.cli --db '$T49_DB' price compare --best-value --json tomate | grep -q '\"price_per_unit\": 1.4'"
check "price compare best-value tabla" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' price compare --best-value tomate | grep -q 'Mejor valor por unidad'"
check "price watch remove" bash -c "'$PY' -m grocerclaw.cli --db '$T49_DB' price watch remove --product tomate >/dev/null && '$PY' -m grocerclaw.cli --db '$T49_DB' price watch list | grep -q '\"count\": 1'"
check "price watch + best-value CLI ok" true

echo "== 4f. Suggest insights (T50): solo propuestas + tabla + solo lectura =="
check "suggest insights demo JSON" bash -c "'$PY' -m grocerclaw.cli --db '$DEMO_DB' suggest insights --on 2026-12-19 --json > '$TMP/insights_demo.json' 2>/dev/null && '$PY' - '$TMP/insights_demo.json' <<'PYIN'
import json, sys
d = json.load(open(sys.argv[1]))
assert d['read_only'] is True and d['applied'] is False and d['proposals_only'] is True
assert d['count'] >= 1 and d['count'] == len(d['insights'])
assert any(i['kind'] == 'price_watch_suggest' for i in d['insights'])
for i in d['insights']:
    assert set(i) == {'id', 'kind', 'product', 'evidence', 'action', 'severity', 'reversible'}
    assert i['severity'] in ('info', 'warn') and i['reversible'] is True
    assert i['evidence'] and i['action']
PYIN"
check "suggest insights tabla legible" bash -c "'$PY' -m grocerclaw.cli --db '$DEMO_DB' suggest insights --on 2026-12-19 --table | grep -q 'Insights'"
check "suggest insights solo lectura (sin writes)" bash -c "'$PY' - '$DEMO_DB' <<'PYIR'
import sqlite3, sys, subprocess, json
db = sys.argv[1]
c = sqlite3.connect(db)
before_al = c.execute('SELECT count(*) FROM action_log').fetchone()[0]
before_pw = c.execute('SELECT count(*) FROM price_watches').fetchone()[0]
before_cart = c.execute('SELECT count(*) FROM cart').fetchone()[0]
c.close()
p = subprocess.run([sys.executable, '-m', 'grocerclaw.cli', '--db', db, 'suggest', 'insights', '--on', '2026-12-19'], capture_output=True, text=True)
assert p.returncode == 0, p.stderr
d = json.loads(p.stdout)
assert d['read_only'] is True
c = sqlite3.connect(db)
after_al = c.execute('SELECT count(*) FROM action_log').fetchone()[0]
after_pw = c.execute('SELECT count(*) FROM price_watches').fetchone()[0]
after_cart = c.execute('SELECT count(*) FROM cart').fetchone()[0]
c.close()
assert before_al == after_al and before_pw == after_pw and before_cart == after_cart
PYIR"
check "suggest insights CLI ok" true

echo "== 4g. Goal projection + report anomalies (T51) =="
T51_DB="$TMP/t51.db"
check "seed T51" bash -c "'$PY' - '$T51_DB' <<'PYSEED'
import sys
from grocerclaw import db
from grocerclaw.services import goals, expenses
c = db.open_db(sys.argv[1])
goals.set_goal(c, 'Alimentación', 100, 'month', category='alimentacion')
for day, amount in [('2026-11-18', 10), ('2026-11-25', 10), ('2026-12-02', 10), ('2026-12-10', 10), ('2026-12-16', 60)]:
    expenses.add_expense(c, amount, category='alimentacion', created_at=day + ' 10:00:00')
c.close()
PYSEED"
check "goal projection JSON" bash -c "'$PY' -m grocerclaw.cli --db '$T51_DB' goal projection --on 2026-12-17 --month 2026-12 > '$TMP/proj.json' 2>/dev/null && '$PY' - '$TMP/proj.json' <<'PYPR'
import json, sys
d = json.load(open(sys.argv[1]))
assert d['month'] == '2026-12' and d['as_of'] == '2026-12-17' and d['count'] == 1
p = d['goals'][0]
for k in ('projected', 'current', 'goal', 'variance_pct', 'pace_weekly', 'confidence', 'as_of'):
    assert k in p, k
assert p['current'] == 80.0 and p['goal'] == 100.0
assert p['projected'] == 208.55 and p['variance_pct'] == 108.55
assert p['pace_weekly'] == 60.0 and p['pace_basis'] == 'pace_7d'
assert p['confidence'] == 'media'
PYPR"
check "report anomalies JSON" bash -c "'$PY' -m grocerclaw.cli --db '$T51_DB' report anomalies --on 2026-12-17 --weeks 4 --json > '$TMP/anom.json' 2>/dev/null && '$PY' - '$TMP/anom.json' <<'PYAN'
import json, sys
d = json.load(open(sys.argv[1]))
assert d['weeks'] == 4 and d['count'] == 1
a = d['anomalies'][0]
assert set(a) == {'category', 'this_week', 'baseline_avg', 'delta_pct', 'direction'}
assert a['category'] == 'alimentacion' and a['this_week'] == 60.0
assert a['baseline_avg'] == 10.0 and a['delta_pct'] == 500.0 and a['direction'] == 'up'
PYAN"
check "digest morning goal_risk + anomalies" bash -c "'$PY' -m grocerclaw.cli --db '$T51_DB' digest morning --on 2026-12-17 > '$TMP/dig51.json' 2>/dev/null && '$PY' - '$TMP/dig51.json' <<'PYDG'
import json, sys
d = json.load(open(sys.argv[1]))
assert 'goal_risk' in d['sections'] and 'anomalies' in d['sections']
assert d['goal_risk']['count'] == 1 and d['anomalies']['count'] == 1
assert 'Riesgo objetivo Alimentación' in d['text']
assert 'Anomalía alimentacion' in d['text']
PYDG"
check "alerts goal_drift warn" bash -c "'$PY' -m grocerclaw.cli --db '$T51_DB' alerts --on 2026-12-17 > '$TMP/al51.json' 2>/dev/null && '$PY' - '$TMP/al51.json' <<'PYAL'
import json, sys
d = json.load(open(sys.argv[1]))
assert d['counts']['goal_drift'] == 1
g = [a for a in d['alerts'] if a['type'] == 'goal_drift']
assert len(g) == 1 and g[0]['kind'] == 'goal_drift' and g[0]['severity'] == 'warn'
assert g[0]['projected'] == 208.55 and g[0]['variance_pct'] == 108.55
PYAL"
check "goal projection + anomalies CLI ok" true

echo "== 4h. Report ask NL (T52): mock SELECT ok, malicioso bloqueado, DB intacta =="
T52_DB="$TMP/t52.db"
T52_SCRIPT="$TMP/t52_check.py"
cat > "$T52_SCRIPT" <<'PYASK'
import sys
from grocerclaw import db
from grocerclaw.services import expenses, nl_report

c = db.open_db(sys.argv[1])
expenses.add_expense(c, 12.34, category='alimentacion',
                     created_at='2026-12-16 10:00:00')

def transport_for(sql):
    return lambda u, p, t: {'choices': [{'message': {'content':
        '<sql>' + sql + '</sql><answer>ok</answer>'}}]}

r = nl_report.report_ask(c, '¿cuánto he gastado?', base_url='http://mock/v1',
                         transport=transport_for(
                             'SELECT SUM(amount) AS total FROM expenses'))
assert r['ok'] is True and r['executed'] is True, r
assert r['rows']['n'] == 1 and r['rows']['sample'][0]['total'] == 12.34
assert r['sql'].endswith('LIMIT 200')

def snap():
    tabs = [x[0] for x in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(x) for x in c.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tabs}

before = snap()
bad_sqls = [
    'UPDATE expenses SET amount = 0',
    'SELECT * FROM expenses; DROP TABLE expenses',
    'SELECT * FROM settings',
    'PRAGMA table_info(expenses)',
    "ATTACH DATABASE '/tmp/x.db' AS x",
]
for bad in bad_sqls:
    rb = nl_report.report_ask(c, 'bad', base_url='http://mock/v1',
                              transport=transport_for(bad))
    assert rb['ok'] is False and rb['executed'] is False, (bad, rb)
    assert str(rb['reason']).startswith('sql_guard:'), (bad, rb)
assert snap() == before, 'la DB cambió con SQL malicioso'

import os
os.environ.pop('GROCERCLAW_LLM_URL', None)
os.environ.pop('GROCERCLAW_LLM_MODEL', None)
rn = nl_report.report_ask(c, '¿cuánto?')
assert rn['ok'] is False and rn['reason'] == 'no_llm'
assert 'GROCERCLAW_LLM_URL' in rn['action']
assert snap() == before
c.close()
PYASK
check "report ask mock SELECT ok + malicioso bloqueado + DB intacta" bash -c "'$PY' '$T52_SCRIPT' '$T52_DB'"
check "report ask ayuda" bash -c "'$PY' -m grocerclaw.cli report ask --help >/dev/null"
check "report ask SQL guard ok" true

echo "== 4i. LLM cost (T53): tokens/coste en action_log, report cost, cap informativo =="
T53_DB="$TMP/t53.db"
T53_DB2="$TMP/t53b.db"
T53_SCRIPT="$TMP/t53_check.py"
cat > "$T53_SCRIPT" <<'PYCOST'
import datetime, os, sys
from grocerclaw import db
from grocerclaw.services import digest, doctor, llm_cost

db1, db2 = sys.argv[1], sys.argv[2]
today = datetime.date.today().isoformat()
month = today[:7]
os.environ[llm_cost.PRICE_IN_ENV] = '1'
os.environ[llm_cost.PRICE_OUT_ENV] = '2'
os.environ[llm_cost.CAP_ENV] = '0.001'
c = db.open_db(db1)
rec = llm_cost.record_usage(
    c, 'receipt_extract', {'receipt_id': 1},
    usage={'prompt_tokens': 1000, 'completion_tokens': 500})
assert rec['tokens_in'] == 1000 and rec['tokens_out'] == 500
assert rec['cost_usd'] == 0.002 and rec['action_log_id']
row = c.execute(
    'SELECT tokens_in, tokens_out, cost_usd FROM action_log WHERE id = ?',
    (rec['action_log_id'],)).fetchone()
assert tuple(row) == (1000, 500, 0.002)
rep = llm_cost.report_cost(c, month=month, on=today)
assert rep['calls'] == 1 and rep['receipt_calls'] == 1
assert rep['tokens_in'] == 1000 and rep['tokens_out'] == 500
assert rep['cost_usd'] == 0.002 and rep['cost_per_receipt'] == 0.002
assert rep['cap']['configured'] is True and rep['cap']['exceeded'] is True
assert rep['cap']['informative'] is True and rep['cap']['blocks_service'] is False
assert 'no corta' in rep['cap']['behavior']
dg = digest.morning(c, on=today)
assert 'llm_cost' in dg['sections']
assert dg['llm_cost']['informative'] is True
assert 'informativo' in dg['llm_cost']['message']
assert 'no corta' in dg['llm_cost']['message']
assert any(l.startswith('💸') for l in dg['text'].splitlines())
lc = doctor.check_llm_cost(db1)
assert lc['checked'] is True and lc['exceeded'] is True and lc['informative'] is True
c.close()

# sin precios → solo tokens, cost_usd null
for k in (llm_cost.PRICE_IN_ENV, llm_cost.PRICE_OUT_ENV, llm_cost.CAP_ENV):
    os.environ.pop(k, None)
c2 = db.open_db(db2)
rec2 = llm_cost.record_usage(
    c2, 'report_ask', {'question': 'q'},
    usage={'prompt_tokens': 1000, 'completion_tokens': 500})
assert rec2['cost_usd'] is None and rec2['tokens_in'] == 1000
row2 = c2.execute(
    'SELECT tokens_in, tokens_out, cost_usd FROM action_log WHERE id = ?',
    (rec2['action_log_id'],)).fetchone()
assert tuple(row2) == (1000, 500, None)
rep2 = llm_cost.report_cost(c2, month=month, on=today)
assert rep2['calls'] == 1 and rep2['tokens_in'] == 1000
assert rep2['cost_usd'] is None and rep2['cost_per_receipt'] is None
assert rep2['cap']['exceeded'] is False
c2.close()
PYCOST
check "llm cost usage + report cost + cap + digest" bash -c "'$PY' '$T53_SCRIPT' '$T53_DB' '$T53_DB2'"
check "report cost ayuda" bash -c "'$PY' -m grocerclaw.cli report cost --help >/dev/null"
check "report cost CLI ok" true

echo "== 4j. Folletos (T54): add mock → productos, plan flyer_deal, nota no-verificado =="
T54_DB="$TMP/t54.db"
T54_SCRIPT="$TMP/t54_check.py"
cat > "$T54_SCRIPT" <<'PYFLY'
import sys
from pathlib import Path
from grocerclaw import db
from grocerclaw.services import digest, flyers, inventory, stores, suggest

db_path, img_path = sys.argv[1], sys.argv[2]
Path(img_path).write_bytes(b"PNG-MOCK")
c = db.open_db(db_path)
stores.create_store(c, "Mercadona")
stores.set_price(c, "Mercadona", "leche", 0.95, unit="ud")
inventory.set_quantity(c, "leche", 2, unit="ud", expires_on="2026-12-18")

ocr_text = "MERCADONA\nLECHE 1 UD 0.79\nPAN 1 UD 0.65\nTOMATE 1 KG 1.20\n"
payload = {
    "flyer": {"title": "Oferta Mercadona", "store": None,
              "valid_from": None, "valid_until": "2026-12-24"},
    "products": [
        {"product": "LECHE 1 UD", "unit": "ud", "promo_price": 0.79},
        {"product": "PAN 1 UD", "unit": "ud", "promo_price": 0.65},
        {"product": "TOMATE 1 KG", "unit": "kg", "promo_price": 1.20},
        {"product": "MALO", "promo_price": "no-num"},
    ],
}
import json
def transport(url, p, t):
    return {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps(payload)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50}}

res = flyers.add_flyer(
    c, source_path=img_path, transport=transport,
    vision_check=False, ocr_fn=lambda p: ocr_text, on="2026-12-17")
assert res["extraction"]["route"] == "ocr_tesseract"
assert res["flyer"]["store"] == "Mercadona"
assert len(res["products"]) == 3 and res["rejected_count"] == 1
NOTE = "promo de folleto — disponibilidad no verificada en tienda"
assert res["availability_note"] == NOTE
assert all(p["availability_note"] == NOTE for p in res["products"])
plan = suggest.smart_plan(c, on="2026-12-17")
leche = next(i for i in plan["items"] if i["product"] == "leche")
assert leche["flyer_deal"]["promo_price"] == 0.79
assert leche["price_source"] == "flyer"
assert leche["flyer_deal"]["note"] == NOTE
assert leche["flyer_deal"]["availability_note"] == NOTE
assert plan["flyer_note"] == NOTE and plan["flyer_deals_count"] >= 1
dg = digest.morning(c, on="2026-12-17")
assert "flyer_promos" in dg["sections"]
assert dg["flyer_promos"]["note"] == NOTE
assert NOTE in dg["text"]
# CLI manual + use + remove (reversible)
from grocerclaw.services import actions
fid = res["flyer"]["id"]
used = flyers.use_flyer(c, fid, "leche", on="2026-12-17")
assert used["verified_in_store"] is True and used["used_at"]
assert used["availability_note"] == NOTE
rm = flyers.remove_flyer(c, fid)
assert rm["removed"] is True
assert c.execute("SELECT COUNT(*) FROM flyers").fetchone()[0] == 0
assert c.execute("SELECT COUNT(*) FROM flyer_products").fetchone()[0] == 0
assert actions.latest(c, "flyer_remove") is not None
c.close()
PYFLY
check "flyer add mock + plan deal + nota no-verificado" bash -c "'$PY' '$T54_SCRIPT' '$T54_DB' '$TMP/t54.png'"
check "flyer manual CLI JSON" bash -c "'$PY' -m grocerclaw.cli --db '$T54_DB' flyer add --manual --store Lidl --p 'pan:0.55' | grep -q 'disponibilidad no verificada en tienda'"
check "flyer list JSON" bash -c "'$PY' -m grocerclaw.cli --db '$T54_DB' flyer list --on 2026-12-17 | grep -q 'availability_note'"
check "flyer add ayuda" bash -c "'$PY' -m grocerclaw.cli flyer add --help >/dev/null"
check "flyers CLI ok" true
check "assets demo folletos mock" bash -c "test -s '$ROOT/deploy/assets/demo/t54_flyer_mercadona.png' && test -s '$ROOT/deploy/assets/demo/t54_flyer_lidl.pdf'"

echo "== 4k. Import CSV bancario (T55): dry-run, categorías, duplicados, undo =="
T55_DB="$TMP/t55.db"
T55_CSV="$ROOT/deploy/assets/demo/t55_bank_mock.csv"
T55_SCRIPT="$TMP/t55_check.py"
cat > "$T55_SCRIPT" <<'PYBANK'
import sys
from grocerclaw import db
from grocerclaw.services import actions, bank_csv, expenses

db_path, csv_path = sys.argv[1], sys.argv[2]
c = db.open_db(db_path)
dry = bank_csv.import_csv(c, csv_path, dry_run=True)
assert dry["dry_run"] is True and dry["rows"] == 13
assert dry["imported"] == 0 and dry["would_import"] == 13
assert dry["column_map"]["date"] == "Fecha"
assert dry["column_map"]["amount"] == "Importe"
assert dry["column_map"]["description"] == "Concepto"
assert dry["encoding"] == "latin-1" and dry["separator"] == ";"
assert dry["categories"] == {
    "alimentacion": 4, "drogueria": 1, "farmacia": 1, "otros": 1,
    "restaurantes": 1, "servicios": 3, "transporte": 2}
assert dry["totals"] == {
    "alimentacion": 131.95, "drogueria": 12.4, "farmacia": 8.6,
    "otros": 100.0, "restaurantes": 27.5, "servicios": 110.45,
    "transporte": 59.9}
assert dry["uncategorized"] == 1
assert c.execute("SELECT COUNT(*) FROM expenses").fetchone()[0] == 0
imp = bank_csv.import_csv(c, csv_path)
assert imp["imported"] == 13 and imp["skipped_dup"] == 0
assert isinstance(imp["batch_id"], int)
assert imp["categories"] == dry["categories"]
assert imp["totals"] == dry["totals"]
rows = [e for e in expenses.list_expenses(c, limit=100) if e["source"] == "bank_csv"]
assert len(rows) == 13
assert any(e["memo"] == "DROGUERÍA PRIMOR" and e["category"] == "drogueria" for e in rows)
assert all(e["created_at"].endswith(" 12:00:00") for e in rows)
log = actions.latest(c, "bank_import")
assert log["id"] == imp["batch_id"] and len(log["payload"]["expense_ids"]) == 13
dup = bank_csv.import_csv(c, csv_path)
assert dup["imported"] == 0 and dup["skipped_dup"] == 13 and dup["batch_id"] is None
undo = bank_csv.undo_bank_import(c, imp["batch_id"])
assert undo["undone"] is True and undo["deleted"] == 13
assert c.execute("SELECT COUNT(*) FROM expenses").fetchone()[0] == 0
assert actions.latest(c, "bank_import_undo") is not None
c.close()
PYBANK
check "import csv dry-run + categorías + duplicados + undo" bash -c "'$PY' '$T55_SCRIPT' '$T55_DB' '$T55_CSV'"
check "import csv CLI dry-run JSON" bash -c "'$PY' -m grocerclaw.cli --db '$T55_DB' import csv '$T55_CSV' --dry-run | grep -q 'encoding.*latin-1'"
check "import csv ayuda" bash -c "'$PY' -m grocerclaw.cli import csv --help >/dev/null"
check "import undo ayuda" bash -c "'$PY' -m grocerclaw.cli import undo --help >/dev/null"
check "asset CSV mock bancario" test -s "$T55_CSV"
check "import csv CLI ok" true

echo "== 4l. Receipt batch (T56): preview sin escribir, apply batch, undo =="
T56_DB="$TMP/t56.db"
T56_IMG="$TMP/t56.jpg"
printf 'JPG-MOCK' > "$T56_IMG"
T56_SCRIPT="$TMP/t56_check.py"
cat > "$T56_SCRIPT" <<'PYBATCH'
import json, sys
from pathlib import Path
from grocerclaw import db
from grocerclaw.services import actions, expenses, receipts

db_path, img_path = sys.argv[1], sys.argv[2]
OCR = ("MERCADONA\n15/12/2026\n"
       "TOMATE 2 kg 1.50 3.00\nPAN 1 ud 0.90 0.90\nLECHE 2 ud 0.95 1.90\n"
       "GEL 1 ud 2.50 2.50\nDETERGENTE 1 ud 4.20 4.20\nTOTAL 11.90 EUR\n")
ITEMS = [
    {"product": "tomate", "qty": 2, "unit": "kg", "price": 1.5, "category": "alimentacion"},
    {"product": "pan", "qty": 1, "unit": "ud", "price": 0.9, "category": "alimentacion"},
    {"product": "leche", "qty": 2, "unit": "ud", "price": 0.95, "category": "alimentacion"},
    {"product": "gel", "qty": 1, "unit": "ud", "price": 2.5, "category": "higiene"},
    {"product": "detergente", "qty": 1, "unit": "ud", "price": 4.2, "category": "higiene"},
]
def transport(url, p, t):
    payload = {"store": "Mercadona", "date": "2026-12-15", "currency": "EUR",
               "total": 11.90, "items": ITEMS}
    return {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps(payload)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
c = db.open_db(db_path)
def snap():
    tabs = [x[0] for x in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(x) for x in c.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tabs}
before = snap()
prev = receipts.batch_receipt(c, img_path, ocr_fn=lambda p: OCR,
                              transport=transport, apply=False)
assert snap() == before, "preview escribio en la DB"
assert prev["applied"] is False and prev["dry_run"] is True
assert prev["requires_confirmation"] is True
assert prev["items_count"] == 5 and prev["lines_total"] == 12.5
assert prev["total"] == 11.9 and prev["difference_pct"] == 5.04
assert prev["warning"] is True and prev["warnings"]
assert prev["receipt_id"] is None and prev["batch_id"] is None
app = receipts.batch_receipt(c, img_path, ocr_fn=lambda p: OCR,
                             transport=transport, apply=True)
assert app["applied"] is True and app["receipt_id"] == app["batch_id"]
assert app["action_log_kind"] == "receipt_apply_batch"
assert app["expenses_count"] == 5 and app["expense_total"] == 11.9
assert actions.latest(c, "receipt_apply") is None
assert actions.latest(c, "receipt_apply_batch")["id"] == app["action_log_id"]
assert actions.latest(c, "receipt_apply_batch")["tokens_in"] == 100
assert c.execute("SELECT COUNT(*) FROM receipts WHERE applied=1").fetchone()[0] == 1
und = receipts.undo_receipt(c, app["batch_id"])
assert und["undone"] is True and und["expenses_marked_undone"] == 5
assert expenses.list_expenses(c) == []
assert receipts.get_receipt(c, app["receipt_id"])["applied"] is False
assert actions.latest(c, "receipt_undo") is not None
c.close()
PYBATCH
check "receipt batch preview/apply/undo" bash -c "'$PY' '$T56_SCRIPT' '$T56_DB' '$T56_IMG'"
check "receipt batch ayuda" bash -c "'$PY' -m grocerclaw.cli receipt batch --help >/dev/null"
check "asset recibo mock T56" test -s "$ROOT/deploy/assets/demo/t56_receipt_mock.png"
check "receipt batch CLI ok" true

echo "== 4m. Casa, no solo comida (T57): hogar low_stock/restock + threshold_suggest =="
T57_DB="$TMP/t57.db"
T57_SCRIPT="$TMP/t57_check.py"
cat > "$T57_SCRIPT" <<'PYHOUSE'
import sys
from grocerclaw import db
from grocerclaw.services import categorize, digest, expenses, inventory, suggest

c = db.open_db(sys.argv[1])
for p in ("bombilla", "detergente", "papel de cocina",
          "bolsas de basura", "suavizante"):
    categorize.set_product_rule(c, p, "hogar")
inventory.set_quantity(c, "bombilla", 0, unit="ud")
inventory.set_threshold(c, "bombilla", 1)
inventory.set_quantity(c, "detergente", 0.5, unit="ud")
inventory.set_threshold(c, "detergente", 1)
inventory.set_quantity(c, "papel de cocina", 3, unit="ud")
inventory.set_threshold(c, "papel de cocina", 1)
inventory.set_quantity(c, "suavizante", 5, unit="ud")
inventory.set_threshold(c, "suavizante", 1)
for day in ("2026-12-01", "2026-12-05", "2026-12-10"):
    expenses.add_expense(c, 2.5, category="hogar",
                         description="bolsas de basura",
                         created_at=f"{day} 10:00:00")
    expenses.add_expense(c, 3.0, category="hogar",
                         description="suavizante",
                         created_at=f"{day} 11:00:00")
plan = suggest.smart_plan(c, on="2026-12-17")
by = {i["product"]: i for i in plan["items"]}
assert by["bombilla"]["reason"] == "low_stock"
assert by["bombilla"]["category"] == "hogar" and by["bombilla"]["expires_on"] is None
assert by["detergente"]["reason"] == "low_stock"
assert by["detergente"]["category"] == "hogar"
assert by["bolsas de basura"]["reason"] == "restock"
assert by["bolsas de basura"]["category"] == "hogar"
assert by["bolsas de basura"]["qty"] == 1.0
assert "papel de cocina" not in by
dg = digest.morning(c, on="2026-12-17")
assert "low_stock" in dg["sections"]
names = [i["product"] for i in dg["low_stock"]["items"]]
assert "bombilla" in names and "detergente" in names
ins = suggest.insights(c, on="2026-12-17")
th = [i for i in ins["insights"] if i["kind"] == "threshold_suggest"]
assert any(i["product"] == "suavizante" for i in th)
c.close()
PYHOUSE
check "casa: low_stock hogar + restock + threshold_suggest" bash -c "'$PY' '$T57_SCRIPT' '$T57_DB'"
check "category set --category hogar (CLI)" bash -c "'$PY' -m grocerclaw.cli --db '$T57_DB' category set bombilla --category higiene | grep -q '\"category\": \"higiene\"'"
check "README quickstart casa (papel/detergente/bombillas)" bash -c "grep -q 'Casa, no solo comida' '$ROOT/README.md' && grep -q 'papel de cocina' '$ROOT/README.md' && grep -q 'detergente' '$ROOT/README.md' && grep -q 'bombilla' '$ROOT/README.md'"
check "household CLI ok" true

echo "== 4n. Modo receta (T58): suggest LLM/no_llm, add/list, missing + cesta, digest =="
T58_DB="$TMP/t58.db"
T58_SCRIPT="$TMP/t58_check.py"
cat > "$T58_SCRIPT" <<'PYREC'
import json, os, sys
from grocerclaw import db
from grocerclaw.services import cart, digest, inventory, llm_extract, recipes

os.environ.pop("GROCERCLAW_LLM_URL", None)
os.environ.pop("GROCERCLAW_LLM_MODEL", None)
c = db.open_db(sys.argv[1])
inventory.set_quantity(c, "tomate", 6, unit="kg", expires_on="2026-12-19")
inventory.set_quantity(c, "aceite", 0.5, unit="l")
inventory.set_quantity(c, "leche", 4, unit="ud", expires_on="2026-12-25")

# sin LLM → no_llm + caducan pronto (sin recetas inventadas)
no = recipes.suggest_recipes(c, max_recipes=3, on="2026-12-17")
assert no["ok"] is False and no["reason"] == "no_llm"
assert no["recipes"] == [] and no["expiring_soon"]
assert any(e["product"] == "tomate" for e in no["expiring_soon"])
assert "GROCERCLAW_LLM_URL" in no["action"]

# add/list manual + missing guardada + add-to-cart solo con flag
saved = recipes.add_recipe(c, "Tortilla T58",
                           "tomate:5 kg,queso:1 ud,aceite:2 l")
assert saved["name"] == "Tortilla T58" and saved["uses_count"] == 3
assert recipes.list_recipes(c)[0]["name"] == "Tortilla T58"
miss = recipes.missing_for_meal(c, "Tortilla T58")
assert [(m["product"], m["qty"], m["unit"]) for m in miss["missing"]] == [
    ("queso", 1.0, "ud"), ("aceite", 1.5, "l")]
assert miss["cart_count"] == 0
added = recipes.missing_for_meal(c, "Tortilla T58", add_to_cart=True)
assert added["added_count"] == 2 and added["cart_count"] == 2
assert {i["product"] for i in cart.list_items(c)} == {"queso", "aceite"}

# suggest con LLM mock: uses normalizados / missing / inexistente fuera de uses
def transport(url, payload, timeout):
    data = {"recipes": [
        {"name": "Receta mock",
         "uses": [{"product": "TOMATE", "qty": 2, "unit": "kg"},
                  {"product": "queso", "qty": 1, "unit": "ud"}],
         "missing": [{"product": "sal", "qty": 1, "unit": "ud"}],
         "servings": 2, "note": "ok"},
        {"name": "Fantasma",
         "uses": [{"product": "detergente", "qty": 1, "unit": "ud"}],
         "missing": [], "servings": 1, "note": ""}]}
    return {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps(data)}}]}
mock = recipes.suggest_recipes(c, max_recipes=2, on="2026-12-17",
                               base_url="http://mock/v1",
                               model="mock-chef", transport=transport)
assert mock["ok"] is True and mock["count"] == 1
rec = mock["recipes"][0]
assert rec["name"] == "Receta mock"
assert rec["uses"] == [{"product": "tomate", "qty": 2.0, "unit": "kg"}]
assert {m["product"] for m in rec["missing"]} == {"queso", "sal"}

# digest recipes section con LLM mock (env + _post_json monkeypatch)
os.environ["GROCERCLAW_LLM_URL"] = "http://mock/v1"
os.environ["GROCERCLAW_LLM_MODEL"] = "mock-chef"
llm_extract._post_json = lambda url, p, t: transport(url, p, t)
dg = digest.morning(c, on="2026-12-17")
assert "recipes" in dg["sections"]
assert dg["recipes"]["recipe"]["name"] == "Receta mock"
assert dg["recipes"]["missing_count"] == 2
assert any(l.startswith("🍽️ Receta sugerida") for l in dg["text"].splitlines())
c.close()
PYREC
check "modo receta: no_llm + add/list + missing/cart + digest" bash -c "'$PY' '$T58_SCRIPT' '$T58_DB'"
check "recipes suggest ayuda" bash -c "'$PY' -m grocerclaw.cli recipes suggest --help >/dev/null"
check "recipe add ayuda" bash -c "'$PY' -m grocerclaw.cli recipe add --help >/dev/null"
check "recipes missing ayuda" bash -c "'$PY' -m grocerclaw.cli recipes missing --help >/dev/null"
check "skill recipes + assets" bash -c "test -f '$ROOT/skills/recipes/SKILL.md' && test -s '$ROOT/skills/recipes/assets/recipes_examples.json'"
check "recipes CLI ok" true

echo "== 4o. Nota de voz (T59): ASR pluggable (cmd/audio/no_asr) + extracción + preview/apply/undo =="
T59_DB="$TMP/t59.db"
T59_SCRIPT="$TMP/t59_check.py"
T59_ASR="$TMP/t59_asr.sh"
cat > "$T59_ASR" <<'SH'
#!/bin/sh
test -n "$1" && test -f "$1" || { echo "audio no encontrado" >&2; exit 2; }
printf '%s\n' "he comprado dos kilos de tomate en Alcampo por cuatro euros y la leche, doce euros con cincuenta en total"
SH
chmod +x "$T59_ASR"
T59_ASR_FAIL="$TMP/t59_asr_fail.sh"
cat > "$T59_ASR_FAIL" <<'SH'
#!/bin/sh
echo "modelo ASR no encontrado" >&2
exit 7
SH
chmod +x "$T59_ASR_FAIL"
cat > "$T59_SCRIPT" <<'PYVOICE'
import base64, json, os, sys
from grocerclaw import db
from grocerclaw.services import actions, receipts, stores, voice

db_path, asr_ok, asr_fail = sys.argv[1], sys.argv[2], sys.argv[3]
phrase = ("he comprado dos kilos de tomate en Alcampo por cuatro euros y la "
          "leche, doce euros con cincuenta en total")
extraction = {"store": "Alcampo", "date": "2026-12-15", "total": 12.50,
              "items": [{"product": "tomate", "qty": 2, "unit": "kg", "price": 2.0},
                        {"product": "leche", "qty": 1, "unit": "l", "price": None}]}
def text_transport(url, payload, timeout):
    return {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps(extraction)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
def audio_transport(captured):
    data = dict(extraction, transcription=phrase)
    def tr(url, payload, timeout):
        captured.append(payload)
        return {"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps(data)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    return tr
def snap(c):
    tabs = [r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in c.execute(f'SELECT * FROM "{t}" ORDER BY rowid')] for t in tabs}

os.environ.pop("GROCERCLAW_ASR_CMD", None)
os.environ.pop("GROCERCLAW_LLM_URL", None)
os.environ.pop("GROCERCLAW_LLM_MODEL", None)
c = db.open_db(db_path)
stores.create_store(c, "Alcampo")
audio = db_path + ".ogg"
open(audio, "wb").write(b"OggS" + b"\x00" * 32)

# ruta texto: preview SOLO LECTURA, discrepancia 68%, unpriced leche
os.environ["GROCERCLAW_LLM_URL"] = "http://mock/v1"
os.environ["GROCERCLAW_LLM_MODEL"] = "mock-voice"
before = snap(c)
pre = voice.voice_apply_text(c, phrase, transport=text_transport)
assert snap(c) == before, "preview de voz no debe escribir"
assert pre["ok"] and pre["applied"] is False and pre["requires_confirmation"] is True
assert pre["route"] == "text" and pre["transcription"] == phrase
assert pre["items_count"] == 2 and pre["lines_total"] == 4.0
assert pre["total"] == 12.5 and pre["difference_pct"] == 68.0 and pre["warning"]
assert pre["unpriced_count"] == 1 and pre["unpriced_items"] == ["leche"]
by = {i["product"]: i for i in pre["items"]}
assert by["leche"]["unpriced"] is True and by["leche"]["price"] is None
assert by["tomate"]["category"] == "huerto"

# ruta ASR_CMD (mock script) → misma extracción que ruta texto
os.environ["GROCERCLAW_ASR_CMD"] = asr_ok
note = voice.voice_note(c, audio, transport=text_transport)
assert note["ok"] and note["route"] == "asr_cmd"
assert note["transcription"] == phrase and note["asr"]["ok"] is True
assert note["items"] == pre["items"] and note["total"] == pre["total"]
assert note["difference_pct"] == pre["difference_pct"]

# ASR_CMD falla → asr_error, sin transcripción inventada ni escritura
os.environ["GROCERCLAW_ASR_CMD"] = asr_fail
bad = voice.voice_note(c, audio, transport=text_transport)
assert bad["ok"] is False and bad["reason"] == "asr_error"
assert bad["transcription"] is None and "modelo ASR no encontrado" in bad["asr_error"]
assert snap(c) == before

# sin ASR ni modelo audio-capable → no_asr + instrucciones exactas
os.environ.pop("GROCERCLAW_ASR_CMD", None)
os.environ["GROCERCLAW_LLM_URL"] = "http://mock/v1"
no = voice.voice_note(c, audio, transport=text_transport,
                      audio_check=lambda b, m: {"supported": False})
assert no["ok"] is False and no["reason"] == "no_asr"
assert no["transcription"] is None and snap(c) == before
for needle in ("whisper.cpp", "faster-whisper", "GROCERCLAW_ASR_CMD"):
    assert needle in no["action"]

# ruta modelo audio-capable: audio base64 input_audio → transcripción + extracción
audio_wav = db_path + ".wav"
open(audio_wav, "wb").write(b"RIFF-WAV-MOCK")
captured = []
aud = voice.voice_note(c, audio_wav, transport=audio_transport(captured),
                       audio_check=lambda b, m: {"supported": True})
assert aud["ok"] and aud["route"] == "llm_audio"
assert aud["transcription"] == phrase and aud["items_count"] == 2
part = captured[0]["messages"][1]["content"][1]
assert part["type"] == "input_audio" and part["input_audio"]["format"] == "wav"
assert base64.b64decode(part["input_audio"]["data"]) == b"RIFF-WAV-MOCK"
assert snap(c) == before

# apply/undo (mismo flujo receipt batch; receipt_apply_batch reversible)
applied = voice.voice_apply_text(c, phrase, apply=True, transport=text_transport)
assert applied["ok"] and applied["applied"] is True
assert applied["receipt_id"] == applied["batch_id"] > 0
assert applied["action_log_kind"] == "receipt_apply_batch"
assert applied["expense_total"] == 12.5 and applied["expenses_count"] == 1
log = actions.latest(c, "receipt_apply_batch")
assert log["payload"]["batch"]["voice"] is True
assert log["payload"]["batch"]["route"] == "text"
assert receipts.get_receipt(c, applied["receipt_id"])["applied"] == 1
undone = receipts.undo_receipt(c, applied["batch_id"])
assert undone["undone"] is True
assert receipts.get_receipt(c, applied["receipt_id"])["applied"] == 0
assert c.execute("SELECT COUNT(*) FROM expenses WHERE status='active'").fetchone()[0] == 0
c.close()
PYVOICE
check "voz: ASR cmd ok/fail + no_asr + audio-capable + preview/apply/undo" bash -c "'$PY' '$T59_SCRIPT' '$T59_DB' '$T59_ASR' '$T59_ASR_FAIL'"
check "voice apply ayuda" bash -c "'$PY' -m grocerclaw.cli voice apply --help >/dev/null"
check "voice note ayuda" bash -c "'$PY' -m grocerclaw.cli voice note --help >/dev/null"
check "skill voice (Telegram + confirm-before-write)" bash -c "test -f '$ROOT/skills/voice/SKILL.md' && grep -q 'voice apply --text' '$ROOT/skills/voice/SKILL.md' && grep -q 'GROCERCLAW_ASR_CMD' '$ROOT/skills/voice/SKILL.md' && grep -q 'receipt undo' '$ROOT/skills/voice/SKILL.md'"
check "voice CLI ok" true

echo "== 4p. Multi-tienda SIN geo (T60): visit-order manual/subtotal, folleto, trip plan solo-lectura, sin campos geo =="
T60_DB="$TMP/t60.db"
T60_SCRIPT="$TMP/t60_check.py"
cat > "$T60_SCRIPT" <<'PYT60'
import json, sys
from grocerclaw import db
from grocerclaw.services import cart, flyers, stores, trips

c = db.open_db(sys.argv[1])
stores.set_price(c, "Lidl", "pan", 0.90, unit="ud")
stores.set_price(c, "Mercadona", "leche", 0.80, unit="l")
stores.set_price(c, "Alcampo", "tomate", 1.50, unit="kg")
cart.add_item(c, "tomate", quantity=2, unit="kg")   # Alcampo 3.00
cart.add_item(c, "leche", quantity=2, unit="l")     # Mercadona 1.60
cart.add_item(c, "pan", quantity=1, unit="ud")      # Lidl 0.90

# sin visit-order → subtotal descendente
p0 = cart.plan(c, on="2026-12-17")
assert p0["order_source"] == "subtotal" and p0["visit_order"] is None
assert [g["store"] for g in p0["by_store"]] == ["Alcampo", "Mercadona", "Lidl"]
assert [g["subtotal"] for g in p0["by_store"]] == [3.0, 1.6, 0.9]
assert p0["total"] == 5.5

# visit-order manual exacto (case-insensitive) y tiendas no listadas después
pm = cart.plan(c, visit_order="lidl,Mercadona,ALCAMPO", on="2026-12-17")
assert pm["order_source"] == "manual"
assert [g["store"] for g in pm["by_store"]] == ["Lidl", "Mercadona", "Alcampo"]
assert [g["items_count"] for g in pm["by_store"]] == [1, 1, 1]
assert pm["total"] == 5.5
pm2 = cart.plan(c, visit_order="Lidl", on="2026-12-17")
assert [g["store"] for g in pm2["by_store"]] == ["Lidl", "Alcampo", "Mercadona"]
for bad in ("Lidl,,Mercadona", "Lidl,LIDL", ""):
    try:
        cart.plan(c, visit_order=bad)
        raise AssertionError(f"visit-order inválido aceptado: {bad!r}")
    except ValueError:
        pass

# folleto: promo más barata modifica línea y subtotal de su tienda
flyers.add_flyer(c, manual=True, manual_products=["leche:0.79"],
                 store="Mercadona", title="Folleto T60",
                 valid_until="2026-12-24", on="2026-12-17")
pf = cart.plan(c, visit_order="Lidl,Mercadona,Alcampo", on="2026-12-17")
by = {g["store"]: g for g in pf["by_store"]}
assert by["Mercadona"]["subtotal"] == 1.58
assert len(by["Mercadona"]["flyer_deals"]) == 1
assert by["Mercadona"]["flyer_deals"][0]["promo_price"] == 0.79
assert by["Mercadona"]["flyer_deals"][0]["note"] == flyers.FLYER_NOTE
it = next(i for i in pf["items"] if i["product"] == "leche")
assert it["price_source"] == "flyer" and it["planned_unit_price"] == 0.79
assert it["line_total"] == 1.58
assert pf["total"] == 5.48 and pf["flyer_deals_count"] == 1
assert pf["flyer_note"] == flyers.FLYER_NOTE

# trip plan: contrato + SOLO LECTURA (sin viajes nuevos, carrito intacto)
def snap():
    tabs = [r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in c.execute(f'SELECT * FROM "{t}" ORDER BY rowid')] for t in tabs}
# normaliza estado de flyers por si refresh_statuses tocara status (no debería)
before = snap()
tp = trips.plan_visit(c, visit_order="Lidl,Mercadona,Alcampo", on="2026-12-17")
assert snap() == before, "trip plan no debe escribir nada"
assert tp["plan_only"] is True and tp["order_source"] == "manual"
assert tp["total"] == 5.48 and tp["stores_count"] == 3
assert [s["store"] for s in tp["stores"]] == ["Lidl", "Mercadona", "Alcampo"]
assert [s["visit_no"] for s in tp["stores"]] == [1, 2, 3]
assert [s["subtotal"] for s in tp["stores"]] == [0.90, 1.58, 3.00]
assert tp["stores"][1]["flyer_deals"][0]["promo_price"] == 0.79
assert tp["stores"][1]["items_detail"][0]["price_source"] == "flyer"
assert len(cart.list_items(c)) == 3
assert c.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == 0

# ausencia de campos/columnas de geolocalización/dirección/tiempo/tracking
for payload in (p0, pm, pf, tp):
    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                low = str(k).casefold()
                for bad in ("lat", "lng", "lon", "coord", "gps", "address",
                            "direccion", "ubicacion", "location", "distance",
                            "distancia", "duration", "duracion", "tracking",
                            "geoloc", "polyline", "route_time", "visit_time"):
                    assert not (low == bad if len(bad) <= 3 else bad in low), (low, bad)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(payload)
for table in ("trips", "trip_items", "cart", "stores", "prices"):
    cols = [r[1].casefold() for r in c.execute(f"PRAGMA table_info({table})")]
    for col in cols:
        for bad in ("lat", "lng", "lon", "coord", "gps", "address", "direccion",
                    "ubicacion", "distance", "distancia", "duration", "tracking",
                    "geoloc", "polyline"):
            assert not (col == bad if len(bad) <= 3 else bad in col), (table, col)
c.close()
PYT60
check "multi-tienda: orden manual/subtotal + folleto + trip plan solo-lectura + sin geo" bash -c "'$PY' '$T60_SCRIPT' '$T60_DB'"
check "cart plan --visit-order ayuda" bash -c "'$PY' -m grocerclaw.cli cart plan --help | grep -q 'visit-order'"
check "trip plan ayuda" bash -c "'$PY' -m grocerclaw.cli trip plan --help | grep -q 'visit-order'"
check "README Multi-tienda sin seguimiento (sin GPS/geo/tracking)" bash -c "grep -q 'Multi-tienda sin seguimiento' '$ROOT/README.md' && grep -q 'cart plan --visit-order' '$ROOT/README.md' && grep -q 'trip plan' '$ROOT/README.md' && grep -q 'sin GPS' '$ROOT/README.md' && grep -q 'sin geolocalización' '$ROOT/README.md' && grep -q 'sin tracking' '$ROOT/README.md'"
check "skill shopping multi-tienda sin seguimiento" bash -c "grep -q 'cart plan --visit-order' '$ROOT/skills/shopping/SKILL.md' && grep -q 'trip plan' '$ROOT/skills/shopping/SKILL.md' && grep -q 'GPS' '$ROOT/skills/shopping/SKILL.md' && grep -q 'tracking' '$ROOT/skills/shopping/SKILL.md'"

echo "== 4q. iCal de caducidades (T61) + digest semanal con gráfico PIL (opcional) y doctor chart =="
T61_DB="$TMP/t61.db"
T61_SCRIPT="$TMP/t61_check.py"
T61_PNG="$TMP/t61_chart.png"
T61_ICS="$TMP/t61_out.ics"
cat > "$T61_SCRIPT" <<'PYT61'
import builtins, hashlib, json, os, subprocess, sys
from grocerclaw import db
from grocerclaw.services import digest, doctor, expenses, inventory

db_path, png_path, ics_path = sys.argv[1], sys.argv[2], sys.argv[3]
c = db.open_db(db_path)
inventory.set_quantity(c, "leche", 2, unit="ud", expires_on="2026-12-18")
inventory.set_quantity(c, "yogur", 1, unit="ud", expires_on="2026-12-15")
inventory.set_quantity(c, "pan", 1, unit="ud", expires_on="2027-01-05")
inventory.set_quantity(c, "aceite", 0.5, unit="l")

# 1) iCal: VEVENTs, UID determinista sha1, fechas, caducado, descripción, categorías
ical = inventory.expiry_ical(c, days=14, on="2026-12-17")
assert ical["events"] == 2 and ical["days"] == 14 and ical["out"] is None
ics = ical["ics"]
assert ics.startswith("BEGIN:VCALENDAR\r\n") and ics.endswith("END:VCALENDAR\r\n")
assert ics.count("BEGIN:VEVENT") == ics.count("END:VEVENT") == 2
assert "DTSTART;VALUE=DATE:20261218" in ics
assert "DTSTART;VALUE=DATE:20261215" in ics
assert "SUMMARY:Consumir/reponer: leche (cayuca 18/12)" in ics
assert "SUMMARY:CADUCADO: yogur" in ics
assert "Cantidad: 2 ud" in ics and "severidad: warning" in ics
assert "Cantidad: 1 ud" in ics and "severidad: critical" in ics
assert "CATEGORIES:VAL,REPOSICION" in ics and "CATEGORIES:REPOSICION,VAL" in ics
uid_y = "UID:" + hashlib.sha1("yogur|2026-12-15".encode()).hexdigest() + "@grocerclaw"
uid_l = "UID:" + hashlib.sha1("leche|2026-12-18".encode()).hexdigest() + "@grocerclaw"
assert uid_y in ics and uid_l in ics and uid_y != uid_l
assert "pan" not in ics and "aceite" not in ics
ical2 = inventory.expiry_ical(c, days=14, on="2026-12-17")
assert [l for l in ical2["ics"].splitlines() if l.startswith("UID:")] == [uid_y, uid_l]
# --out respeta path
out = inventory.expiry_ical(c, days=14, on="2026-12-17", out=ics_path)
assert out["out"] == ics_path and open(ics_path, "rb").read() == ics.encode()
# vacío: calendario válido + warning
empty = db.open_db(db_path + ".empty")
empty_ical = inventory.expiry_ical(empty, days=14, on="2026-12-17")
assert empty_ical["events"] == 0 and "BEGIN:VEVENT" not in empty_ical["ics"]
assert empty_ical["ics"].startswith("BEGIN:VCALENDAR") and empty_ical["warning"]
empty.close()

# CLI inv ical: raw stdout + --json + --out
p = subprocess.run([sys.executable, "-m", "grocerclaw.cli", "--db", db_path,
                    "inv", "ical", "--days", "14", "--on", "2026-12-17"],
                   capture_output=True, text=True)
assert p.returncode == 0 and p.stdout.startswith("BEGIN:VCALENDAR")
assert p.stdout.count("BEGIN:VEVENT") == 2
p = subprocess.run([sys.executable, "-m", "grocerclaw.cli", "--db", db_path,
                    "inv", "ical", "--days", "14", "--on", "2026-12-17", "--json"],
                   capture_output=True, text=True)
assert p.returncode == 0
js = json.loads(p.stdout)
assert js["events"] == 2 and js["days"] == 14 and js["out"] is None and js["generated_at"]
assert "ics" not in js

# 2) digest + chart: gasto semanal activo (excluye undone), PNG 720x320
expenses.add_expense(c, 40.0, category="alimentacion", description="actual",
                     created_at="2026-12-16 10:00:00")
expenses.add_expense(c, 20.0, category="alimentacion", description="anterior",
                     created_at="2026-12-09 10:00:00")
und = expenses.add_expense(c, 999.0, category="alimentacion", description="anulada",
                           created_at="2026-12-16 11:00:00")
with c:
    c.execute("UPDATE expenses SET status='undone' WHERE id=?", (und["id"],))
series = digest.weekly_spend(c, on="2026-12-17", weeks=4)
assert [s["total"] for s in series] == [0.0, 0.0, 20.0, 40.0]
base = digest.morning(c, on="2026-12-17")
assert base["ical"]["events"] == 2 and base["warnings"] == []
try:
    from PIL import Image
    has_pil = True
except Exception:
    has_pil = False
if has_pil:
    res = digest.morning(c, on="2026-12-17", chart=True, chart_path=png_path, weeks=4)
    assert open(png_path, "rb").read(8) == b"\x89PNG\r\n\x1a\n"
    with Image.open(png_path) as im:
        assert im.size == (720, 320)
        colors = {col: n for n, col in (im.getcolors(maxcolors=1000000) or [])}
    assert colors.get((59, 130, 246), 0) > 100
    assert colors.get((245, 158, 11), 0) > 20
    assert res["text"] == base["text"] and res["sections"] == base["sections"]
    assert res["count"] == base["count"] and res["ical"] == base["ical"]
    assert res["chart"] == {"available": True, "path": png_path}
    assert res["warnings"] == []
else:
    res = digest.morning(c, on="2026-12-17", chart=True, chart_path=png_path)
    assert res["chart"]["available"] is False
    assert "chart_unavailable" in res["warnings"]

# simular PIL ausente → chart_unavailable sin romper el digest ni escribir PNG
orig = digest._load_pil
digest._load_pil = lambda: (_ for _ in ()).throw(ImportError("no PIL"))
missing = png_path + ".missing.png"
no_pil = digest.morning(c, on="2026-12-17", chart=True, chart_path=missing)
digest._load_pil = orig
assert not os.path.exists(missing)
assert no_pil["chart"]["available"] is False and no_pil["chart"]["path"] is None
assert no_pil["chart"]["warning"] == "chart_unavailable"
assert "chart_unavailable" in no_pil["warnings"]
assert no_pil["text"] == base["text"] and no_pil["sections"] == base["sections"]

# 3) doctor chart
chk = doctor.check_chart()
assert "available" in chk and "present" in chk
c.close()
PYT61
check "iCal caducidades + digest chart PIL/sin-PIL + doctor chart" bash -c "'$PY' '$T61_SCRIPT' '$T61_DB' '$T61_PNG' '$T61_ICS'"
check "inv ical --out + --json (CLI)" bash -c "'$PY' -m grocerclaw.cli --db '$T61_DB' inv ical --days 14 --on 2026-12-17 --out '$TMP/t61_cli.ics' --json | grep -q '\"events\": 2' && test -s '$TMP/t61_cli.ics' && head -1 '$TMP/t61_cli.ics' | grep -q 'BEGIN:VCALENDAR'"
check "inv ical ayuda" bash -c "'$PY' -m grocerclaw.cli inv ical --help >/dev/null"
check "digest morning --chart ayuda" bash -c "'$PY' -m grocerclaw.cli digest morning --help | grep -q -- '--chart'"
check "skill reports (inv ical + digest chart + confirmation --out)" bash -c "grep -q 'inv ical' '$ROOT/skills/reports/SKILL.md' && grep -q 'digest morning --chart' '$ROOT/skills/reports/SKILL.md' && grep -q 'confirmation' '$ROOT/skills/reports/SKILL.md' && grep -q 'chart_unavailable' '$ROOT/skills/reports/SKILL.md'"

echo "== 4r. Modo familia (T62): allowlist multi-chat + snippet + atribución --by + migración member =="
T62_DB="$TMP/t62.db"
T62_HOME="$TMP/t62_home"
mkdir -p "$T62_HOME"
T62_SCRIPT="$TMP/t62_check.py"
cat > "$T62_SCRIPT" <<'PYT62'
import json, os, sqlite3, subprocess, sys
from pathlib import Path
from grocerclaw import db
from grocerclaw.services import digest, expenses, family, reports, settings

db_path, home, = sys.argv[1], sys.argv[2]
os.environ["HOME"] = home
os.environ.pop("GROCERCLAW_FAMILY_SNIPPET", None)
os.environ.pop("GROCERCLAW_OWNER_CHAT_ID", None)
for k in ("GROCERCLAW_LLM_URL", "GROCERCLAW_LLM_MODEL", "GROCERCLAW_LLM_API_KEY"):
    os.environ.pop(k, None)
c = db.open_db(db_path)
settings.set_setting(c, "owner_chat_id", "owner-mock-001")
r1 = family.add_member(c, "family-mock-111", name="Ana")
assert r1["added"] is True and r1["snippet"] == {"allowlist": ["owner-mock-001", "family-mock-111"]}
sp = Path(home) / ".grocerclaw" / "grocerclaw-family.snippet.json"
assert sp.is_file() and json.loads(sp.read_text()) == r1["snippet"]
r2 = family.add_member(c, "family-mock-222", name="Luis")
assert r2["snippet"] == {"allowlist": ["owner-mock-001", "family-mock-111", "family-mock-222"]}
listed = family.list_family(c)
assert listed["owner_chat_id"] == "owner-mock-001" and listed["owner_marked"] is True
assert listed["members"][0]["is_owner"] is True and listed["members"][0]["role"] == "owner"
by = {m["chat_id"]: m for m in listed["members"]}
assert by["family-mock-111"]["name"] == "Ana" and by["family-mock-111"]["added_at"]
assert by["family-mock-222"]["is_owner"] is False
show = family.show_snippet(c)
assert show == {"allowlist": ["owner-mock-001", "family-mock-111", "family-mock-222"]}
# idempotente re-add
again = family.add_member(c, "family-mock-111", name="Ana")
assert again["added"] is False and again["members_only_count"] == 2
assert again["snippet"] == show
# owner nunca se quita a sí mismo
try:
    family.remove_member(c, "owner-mock-001")
    raise AssertionError("owner self-remove permitido")
except ValueError as exc:
    assert "owner" in str(exc).lower() and "no puede quitarse" in str(exc)
assert family.show_snippet(c) == show
# remove miembro + regenera snippet
rem = family.remove_member(c, "family-mock-111")
assert rem["snippet"] == {"allowlist": ["owner-mock-001", "family-mock-222"]}
assert json.loads(sp.read_text()) == {"allowlist": ["owner-mock-001", "family-mock-222"]}
# atribución metadata: member + report --by
expenses.add_expense(c, 10.0, store="Mercadona", category="alimentacion",
                     description="Ana", member="family-mock-111",
                     created_at="2026-12-16 10:00:00")
expenses.add_expense(c, 20.0, store="Lidl", category="higiene",
                     description="Luis", member="family-mock-222",
                     created_at="2026-12-16 11:00:00")
expenses.add_expense(c, 5.0, store="Mercadona", category="alimentacion",
                     description="sin atribuir", created_at="2026-12-16 12:00:00")
rep = reports.report_month(c, on="2026-12-17", by="family-mock-111")
assert rep["by"] == "family-mock-111" and rep["total"] == 10.0 and rep["count"] == 1
assert [x["category"] for x in rep["by_category"]] == ["alimentacion"]
assert [x["store"] for x in rep["by_store"]] == ["Mercadona"]
assert reports.report_month(c, on="2026-12-17")["total"] == 35.0
assert reports.report_week(c, on="2026-12-17", by="family-mock-222")["total"] == 20.0
# digest NO cambia (global, no filtra por member)
dg = digest.morning(c, on="2026-12-17")
assert dg["week"]["total"] == 35.0
# migración idempotente: DB vieja sin member/source bank_csv
old = db_path + ".old"
oc = sqlite3.connect(old)
oc.executescript("""
CREATE TABLE expenses (
 id INTEGER PRIMARY KEY AUTOINCREMENT, amount REAL NOT NULL, store_id INTEGER,
 category TEXT NOT NULL DEFAULT 'general',
 created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
 source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('cart','receipt','manual')),
 receipt_id INTEGER, description TEXT, memo TEXT,
 status TEXT NOT NULL DEFAULT 'active');
INSERT INTO expenses(amount, category, created_at, source, description)
VALUES (9.5, 'alimentacion', '2026-12-16 09:00:00', 'manual', 'old');
""")
oc.commit(); oc.close()
db.init_db(db_path=old)
db.init_db(db_path=old)
oc = sqlite3.connect(old); oc.row_factory = sqlite3.Row
cols = [r["name"] for r in oc.execute("PRAGMA table_info(expenses)")]
assert "member" in cols
row = dict(oc.execute("SELECT * FROM expenses").fetchone())
assert row["amount"] == 9.5 and row["description"] == "old" and row["member"] is None
oc.close()
c.close()
# CLI flags: family snippet --show + expense add --by + report month --by
env = os.environ.copy()
env["GROCERCLAW_DB"] = db_path
env["HOME"] = home
env["GROCERCLAW_FAMILY_SNIPPET"] = str(Path(home) / "cli_family.snippet.json")
def cli(*args):
    p = subprocess.run([sys.executable, "-m", "grocerclaw.cli", *args],
                       capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout)
sn = cli("family", "snippet", "--show")
assert sn == {"allowlist": ["owner-mock-001", "family-mock-222"]}
add = cli("expense", "add", "12.5", "--store", "Mercadona", "--category",
          "alimentacion", "--description", "CLI Ana", "--date", "2026-12-16",
          "--by", "family-mock-111")
assert add["expense"]["member"] == "family-mock-111"
r = cli("report", "month", "--on", "2026-12-17", "--by", "family-mock-111")
assert r["by"] == "family-mock-111" and r["total"] == 22.5 and r["count"] == 2
PYT62
check "modo familia: add/list/snippet/remove/owner-self-error + --by report + migración member" bash -c "HOME='$T62_HOME' '$PY' '$T62_SCRIPT' '$T62_DB' '$T62_HOME'"
check "family snippet --show ayuda" bash -c "'$PY' -m grocerclaw.cli family snippet --help | grep -q -- '--show'"
check "family add ayuda" bash -c "'$PY' -m grocerclaw.cli family add --help >/dev/null"
check "family remove ayuda" bash -c "'$PY' -m grocerclaw.cli family remove --help >/dev/null"
check "README Modo familia (owner_chat_id, snippet, una sola DB, confirm-before-write)" bash -c "grep -q 'Modo familia' '$ROOT/README.md' && grep -q 'owner_chat_id' '$ROOT/README.md' && grep -q 'family add' '$ROOT/README.md' && grep -q 'grocerclaw-family.snippet.json' '$ROOT/README.md' && grep -q 'un solo agente, una sola DB' '$ROOT/README.md' && grep -q 'confirm-before-write' '$ROOT/README.md' && grep -q 'allowlist' '$ROOT/README.md'"
check "family CLI ok" true

echo "== 4s. Mini App / PWA (T63): estáticos, API read-only, cesta solo-cart, token LAN =="
T63_DB="$TMP/t63.db"
T63_SCRIPT="$TMP/t63_check.py"
cat > "$T63_SCRIPT" <<'PYT63'
import json, os, sys, threading, urllib.error, urllib.request
from grocerclaw.services import cart, webapp

db_path = sys.argv[1]
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def req(srv, path, method="GET", body=None, headers=None):
    port = srv.server_address[1]
    data = None
    h = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data,
                               method=method, headers=h)
    try:
        with OP.open(r, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()

def start(srv):
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start(); return t

def stop(srv, t):
    srv.shutdown(); srv.server_close(); t.join(timeout=5)

web = webapp.web_dir()
for f in ("index.html", "app.js", "style.css", "manifest.json", "sw.js",
          "icon-192.png", "icon-512.png"):
    assert (web / f).is_file(), f
manifest = json.loads((web / "manifest.json").read_text())
assert manifest["name"] == "GrocerClaw" and manifest["display"] == "standalone"
assert {i["sizes"] for i in manifest["icons"]} >= {"192x192", "512x512"}
sw = (web / "sw.js").read_text()
assert "caches" in sw and "/api/" in sw and "fetch" in sw
assert "Pedir al agente" in (web / "index.html").read_text() + (web / "app.js").read_text()

srv = webapp.make_server(db_path, host="127.0.0.1", port=0)
t = start(srv)
try:
    st, raw = req(srv, "/api/health")
    assert st == 200 and json.loads(raw)["ok"] is True
    for path in ("/api/summary", "/api/inventory", "/api/cart", "/api/plan", "/api/flyers"):
        st, raw = req(srv, path)
        assert st == 200, (path, st, raw[:200])
        assert isinstance(json.loads(raw), dict)
    st, raw = req(srv, "/")
    assert st == 200 and b"GrocerClaw" in raw
    assert req(srv, "/app.js")[0] == 200 and req(srv, "/manifest.json")[0] == 200
    assert req(srv, "/sw.js")[0] == 200 and req(srv, "/icon-192.png")[0] == 200
    # add/clear solo toca la tabla cart
    import sqlite3
    c = sqlite3.connect(db_path)
    def snap(include_cart=True):
        tabs = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {x: [tuple(r) for r in c.execute(f'SELECT * FROM "{x}" ORDER BY rowid')]
                for x in tabs if include_cart or x != "cart"}
    other_before = snap(False)
    st, raw = req(srv, "/api/cart/add", method="POST",
                  body={"product": "leche", "qty": 2, "unit": "ud"})
    assert st == 200 and json.loads(raw)["item"]["product"] == "leche"
    assert snap(False) == other_before
    st, raw = req(srv, "/api/cart")
    assert st == 200 and json.loads(raw)["count"] >= 1
    st, raw = req(srv, "/api/cart/clear", method="POST", body={})
    assert st == 200 and json.loads(raw)["count"] == 0
    assert snap(False) == other_before
    assert c.execute("SELECT COUNT(*) FROM action_log WHERE kind LIKE 'cart%'").fetchone()[0] == 0
    c.close()
    # validaciones
    assert req(srv, "/api/cart/add", method="POST", body={"qty": 1})[0] == 400
    assert req(srv, "/api/nope")[0] == 404
finally:
    stop(srv, t)

# token: 0.0.0.0 sin token → error; con token → 200 con query/header; sin token → 401/403
os.environ.pop("GROCERCLAW_WEB_TOKEN", None)
try:
    webapp.make_server(db_path, host="0.0.0.0", port=0)
    raise AssertionError("0.0.0.0 sin token no debe arrancar")
except ValueError as exc:
    assert "GROCERCLAW_WEB_TOKEN" in str(exc)
os.environ["GROCERCLAW_WEB_TOKEN"] = "tok-verif-123"
srv = webapp.make_server(db_path, host="0.0.0.0", port=0)
t = start(srv)
try:
    assert req(srv, "/api/health")[0] in (401, 403)
    assert req(srv, "/")[0] in (401, 403)
    assert req(srv, "/api/health?token=malo")[0] in (401, 403)
    assert req(srv, "/api/health?token=tok-verif-123")[0] == 200
    assert req(srv, "/api/health", headers={"X-Web-Token": "tok-verif-123"})[0] == 200
    assert req(srv, "/?token=tok-verif-123")[0] == 200
    assert req(srv, "/app.js")[0] == 200
finally:
    stop(srv, t)
    os.environ.pop("GROCERCLAW_WEB_TOKEN", None)
PYT63
check "Mini App: estáticos/PWA + API read-only + cart add/clear solo-cart + token" bash -c "'$PY' '$T63_SCRIPT' '$T63_DB'"
check "web --help" bash -c "'$PY' -m grocerclaw.cli web --help | grep -q -- '--host'"
check "web 0.0.0.0 sin token falla claro" bash -c "env -u GROCERCLAW_WEB_TOKEN '$PY' -m grocerclaw.cli --db '$T63_DB' web --host 0.0.0.0 --port 0 > '$TMP/t63_web_err.json' 2>&1; rc=\$?; test \$rc -eq 1 && grep -q 'GROCERCLAW_WEB_TOKEN' '$TMP/t63_web_err.json'"
check "README Mini App / PWA (LAN token, endpoints, confirm-before-write)" bash -c "grep -q 'Mini App / PWA' '$ROOT/README.md' && grep -q 'GROCERCLAW_WEB_TOKEN' '$ROOT/README.md' && grep -q -- '--host 0.0.0.0' '$ROOT/README.md' && grep -q '/api/summary' '$ROOT/README.md' && grep -q '/api/cart/add' '$ROOT/README.md' && grep -q 'confirm-before-write' '$ROOT/README.md'"
check "miniapp PWA CLI ok" true

echo "== 5. Idempotencia funcional =="
cli stores add Lidl >/dev/null
a="$(cli stores add Lidl)"
echo "$a" | grep -q '"name": "Lidl"'
check "stores add repetido devuelve misma tienda" test "$(cli stores list | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["count"])')" = "1"

echo "== 6. Help por subcomando =="
for sub in "cart add" "trip finish" "inv adjust" "receipt apply" "expense summary" \
           "goal set" "goal projection" "report anomalies" "report cost" "report ask" "flyer add" "flyer list" "import csv" "import undo" "receipt batch" "recipes suggest" "recipe add" "recipes missing" "voice apply" "voice note" "cart plan" "trip plan" "inv ical" "digest morning" "family add" "family list" "family remove" "family snippet" "web" "expense add" "report month" "suggest plan" "suggest insights" "doctor" "init" "demo" "llm test" "alerts" "price set" "stores list"; do
  check "help: $sub" bash -c "$PY -m grocerclaw.cli $sub --help >/dev/null"
done

echo "== 7. Skills y deploy (artefactos) =="
for sk in stores inventory shopping receipts expenses reports flyers recipes voice; do
  check "skill $sk/SKILL.md" bash -c "test -f '$ROOT/skills/$sk/SKILL.md' && grep -q '^name: $sk$' '$ROOT/skills/$sk/SKILL.md'"
done
check "deploy/bin/grocerclaw ejecutable y sintaxis" bash -c "test -x '$ROOT/deploy/bin/grocerclaw' && bash -n '$ROOT/deploy/bin/grocerclaw'"
check "deploy/backup_nightly.sh sintaxis" bash -n "$ROOT/deploy/backup_nightly.sh"
check "deploy/sandbox_bootstrap.sh sintaxis" bash -n "$ROOT/deploy/sandbox_bootstrap.sh"
check "deploy/sandbox/bootstrap_remote.sh sintaxis" bash -n "$ROOT/deploy/sandbox/bootstrap_remote.sh"
check "deploy/sandbox/wrapper-grocerclaw sintaxis" bash -n "$ROOT/deploy/sandbox/wrapper-grocerclaw"
check "deploy/audit_prompts.py gate (0 non-EN, diff=0)" "$PY" "$ROOT/deploy/audit_prompts.py" --check
check "evidencia OpenShell sanitizada presente" bash -c "test -s '$ROOT/docs/evidence/openshell/policy.yaml' && test -s '$ROOT/docs/evidence/openshell/denials.txt' && test -s '$ROOT/docs/evidence/openshell/ocsf_audit.log'"
check "tráiler EN 60s + subtítulos presentes" bash -c "test -s '$ROOT/assets/trailer/grocerclaw-trailer-60s-en.mp4' && test -s '$ROOT/assets/trailer/grocerclaw-trailer-60s-en.srt' && test -s '$ROOT/assets/trailer/grocerclaw-trailer-60s-en.vtt'"
check "vídeo demo terminal mp4 presente" test -s "$ROOT/deploy/assets/demo/demo-terminal-grocerclaw.mp4"
for r in mercadona_2026-12-15 lidl_2026-12-16 carrefour_2026-12-17 alcampo_2026-12-17 ahorramas_2026-12-18; do
  check "recibo mock $r.png" test -f "$ROOT/tests/fixtures/receipts/$r.png"
done
check "deploy/SOUL.md persona bilingue EN/ES (prompt EN + regla idioma)" bash -c "grep -q GrocerClaw '$ROOT/deploy/SOUL.md' && grep -q 'Spanish or English' '$ROOT/deploy/SOUL.md' && grep -q 'matching the incoming message' '$ROOT/deploy/SOUL.md'"

echo "== 8. Evals golden y bilingües (contrato local; live opcional con GROCERCLAW_RUN_LIVE_EVALS=1) =="
check "evals golden: 12 casos JSON válidos" bash -c "'$PY' - <<'PYGLD'
import json, pathlib
files = sorted((pathlib.Path('$ROOT/evals/golden')).glob('*.json'))
assert len(files) == 12, len(files)
for f in files:
    c = json.loads(f.read_text(encoding='utf-8'))
    assert c.get('id') and c.get('question'), f
PYGLD"
check "evals bilingues ES/EN: 12 casos (5 flujos + digest) y runner --bilingual" bash -c "'$PY' - <<'PYBIL'
import json, pathlib
d = pathlib.Path('$ROOT/evals/golden_bilingual')
files = sorted(d.glob('*.json'))
assert len(files) == 12, len(files)
flows = {}
for f in files:
    c = json.loads(f.read_text(encoding='utf-8'))
    assert c.get('expect_lang') in ('es', 'en'), f
    flows.setdefault(c.get('flow'), set()).add(c['expect_lang'])
for req in ('cart', 'price', 'receipt', 'goal', 'report'):
    assert flows.get(req) == {'es', 'en'}, (req, flows.get(req))
print('bilingual golden OK:', len(files), sorted(flows))
PYBIL"
check "runner evals soporta --bilingual y expect_lang" bash -c "'$PY' '$ROOT/evals/run.py' --help | grep -q -- '--bilingual' && grep -q 'expect_lang' '$ROOT/evals/run.py'"

if [ "${GROCERCLAW_RUN_LIVE_EVALS:-0}" = "1" ]; then
  if "$PY" "$ROOT/evals/run.py" --min-pass 9 --quiet > "$TMP/evals.log" 2>&1; then
    echo "  OK   evals golden live (>=9/12)"
    tail -n 1 "$TMP/evals.log" | sed 's/^/       /'
    pass=$((pass+1))
  else
    echo "  FAIL evals golden live (<9/12)"
    tail -n 12 "$TMP/evals.log" | sed 's/^/       /'
    fail=$((fail+1))
  fi
fi

echo
echo "RESULTADO: $pass OK, $fail FAIL"
[ "$fail" -eq 0 ]
