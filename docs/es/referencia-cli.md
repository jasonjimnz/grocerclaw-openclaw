# Referencia CLI, Skills, PWA y Modo Familia

## Comandos principales del CLI

Todos los subcomandos devuelven JSON determinista por `stdout`:

| Grupo | Comandos clave | Descripción |
|---|---|---|
| **Tiendas y precios** | `stores list/add/update/remove`, `price set/list/history/compare`, `price watch add/list/remove` | Catálogo de tiendas, precios normalizados (`€/kg`, `€/l`, `€/ud`), histórico, ranking `--best-value` y alertas por umbral (`--lt` / `--gt`). |
| **Inventario y hogar** | `inv list/adjust/threshold/ical`, `category set/unset/list` | Stock de alimentación y hogar (`hogar`, `higiene`…), umbrales por producto (`0` = silenciar alerta), exportación `.ics` (`inv ical --days 14`). |
| **Cesta y multi-tienda** | `cart add/list/plan/clear`, `trip plan/finish/create/list/show`, `suggest plan/insights/caducidad` | Plan smart de compra, orden multi-tienda manual (`--visit-order Lidl,Mercadona`) o por subtotal descendente **sin GPS ni tracking**, propuestas de insights solo lectura. |
| **Recibos** | `receipt batch`, `receipt ocr/extract/apply/undo/list/show` | Foto → extracción visión-primero / OCR → vista previa → `--apply` itemizado → `receipt undo` reversible. |
| **Gastos y presupuestos** | `expense add/summary/list`, `goal set/status/forecast/projection/remove`, `alerts`, `import csv/undo` | Presupuestos diarios/semanales/mensuales, proyección de cierre, alertas de presupuesto/stock/caducidad/precio e importación CSV bancaria 100 % local. |
| **Informes y digest** | `report month/week/anomalies/cost/ask`, `digest morning [--chart]` | Informes periódicos, anomalías semanales, medidor de tokens/coste LLM, SQL de solo lectura en lenguaje natural (`report ask`) y digest matutino con gráfico semanal opcional. |
| **Folletos, recetas y voz** | `flyer add/list/show/use/remove`, `recipes suggest/missing`, `recipe add/list`, `voice apply/note` | Folletos foto/PDF/manual con aviso de disponibilidad no verificada, recetas estrictamente ancladas al inventario real y notas de voz con ASR enchufable. |
| **Utilidades** | `init --demo`, `demo`, `doctor`, `llm test`, `backup`, `export`, `settings`, `family`, `web` | Diagnóstico, prueba de endpoint LLM, copias SQLite verificadas, exportación CSV/JSON, modo familia y PWA móvil. |

Consulta los ejemplos completos con flags en la [CLI Reference (EN)](../features/cli-reference.md).

---

## Las 9 Skills de OpenClaw (`skills/`)

Cada skill en `skills/<nombre>/SKILL.md` está normalizada para **ClawHub** (`version: 1.0.0`, sin rutas personales ni secretos, con instrucciones en inglés y directiva bilingüe ES/EN):

1. `expenses` — gastos, presupuestos, alertas, digest, categorías e importación CSV bancaria.
2. `flyers` — escaneo de folletos foto/PDF/manual e integración de ofertas (siempre con nota de disponibilidad no verificada).
3. `inventory` — despensa, umbrales por producto y plan determinista de caducidades.
4. `receipts` — flujo completo de recibos (`receipt batch` visión-primero y flujo paso a paso + `undo`).
5. `recipes` — sugerencias de recetas con ingredientes reales del inventario y lista de faltantes.
6. `reports` — informes mensuales/semanales, proyecciones, anomalías, `report ask` (SQL protegido), coste LLM, iCal y gráfico semanal.
7. `shopping` — cesta, viajes, plan multi-tienda sin GPS, `suggest plan` e `insights` (solo propuestas).
8. `stores` — tiendas, precios por unidad canónica, histórico y `price watch`.
9. `voice` — notas de voz con ASR enchufable (`GROCERCLAW_ASR_CMD` o modelo con audio) y confirmación antes de aplicar.

---

## Mini App / PWA móvil

Interfaz progresiva en JavaScript puro servida desde Python stdlib sin paso de compilación:

```bash
# Solo local (sin token, 127.0.0.1:8090)
~/.grocerclaw/runtime/bin/grocerclaw web --port 8090

# Acceso desde el móvil en LAN (token OBLIGATORIO)
export GROCERCLAW_WEB_TOKEN="$(openssl rand -hex 24)"
~/.grocerclaw/runtime/bin/grocerclaw web --host 0.0.0.0 --port 8090
# Abrir en el móvil: http://<ip-del-equipo>:8090/?token=<GROCERCLAW_WEB_TOKEN>
```

- **Vistas:** Resumen (`SUMMARY`), Inventario (`INVENTORY`), Cesta (`CART`, con botón *"Pedir al agente"* para Telegram) y Folletos (`FLYERS`, con aviso de disponibilidad no verificada).
- **Límite estricto de escritura:** Todas las rutas `GET /api/*` abren SQLite en modo solo lectura; las únicas escrituras permitidas desde la web son `POST /api/cart/add` y `POST /api/cart/clear` (exclusivamente tabla `cart`). Nunca puede registrar gastos, recibos ni modificar inventario.
- **Seguridad en LAN:** Con `--host 0.0.0.0`, el servidor rechaza arrancar si falta `GROCERCLAW_WEB_TOKEN`, y devuelve `401` si falta `?token=` o la cabecera `X-Web-Token`.

---

## Modo familia (allowlist multi-chat, una sola DB)

```bash
GC=~/.grocerclaw/runtime/bin/grocerclaw
$GC settings set owner_chat_id <tu_chat_id>
$GC family add <chat_id_familiar> --name "Ana"
$GC family list
$GC family snippet --show
```

- Genera únicamente el snippet `~/.grocerclaw/grocerclaw-family.snippet.json` (`{"allowlist": [...]}`) sin tocar nunca `~/.openclaw/openclaw.json`.
- Permite atribuir gastos opcionalmente con `expense add --by "Ana"` y filtrarlos con `report month --by "Ana"` (metadatos informativos sobre una única base de datos compartida, manteniendo siempre *confirm-before-write*).
