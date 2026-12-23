# Arquitectura y diseño bilingüe

GrocerClaw separa claramente la **orquestación conversacional** (OpenClaw + skills en Markdown + LLM) de la **lógica de negocio y persistencia** (CLI determinista en Python stdlib sobre una base de datos SQLite en modo WAL).

## Diagrama del sistema

```mermaid
flowchart LR
    U["Usuario (Telegram / CLI / Móvil)"] --> TG["Bot Telegram<br/>(Allowlist)"]
    U --> PWA["PWA Móvil<br/>(Solo lectura + Cesta)"]

    subgraph Sandbox["Sandbox NVIDIA OpenShell (Landlock + OPA L7)"]
        TG --> OC["Gateway OpenClaw<br/>SOUL.md + AGENTS.md"]
        OC --> SK["9 Skills Modulares<br/>skills/*/SKILL.md"]
        SK -->|exec JSON| CLI["CLI GrocerClaw<br/>Python 3.10+ stdlib"]
        CLI --> OCR["Visión-primero /<br/>Tesseract OCR + PIL"]
        CLI --> SQLG["Guarda SQL<br/>(Authorizer Solo Lectura)"]
        CLI --> DB[("SQLite Local WAL<br/>grocerclaw.db")]
    end

    PWA -->|"GET /api/* (RO)<br/>POST /api/cart/*"| DB
    OC -.->|"Permitido por OPA"| LLM["LLM OpenAI-Compatible<br/>(vLLM / Ollama /<br/>llama.cpp / API opcional)"]
    CLI -.->|"json_schema / visión"| LLM
```

---

## Principios fundamentales

1. **Cálculos 100 % deterministas:** Totales, precios por unidad canónica (`g→kg`, `ml→l`), ritmo diario de presupuesto, proyecciones, anomalías y árbol de categorías se calculan exclusivamente en Python/SQLite. El agente jamás calcula ni inventa cifras.
2. **Confirmación antes de escribir (*confirm-before-write*):** Toda operación de escritura relevante (aplicar recibos, notas de voz, importar CSV bancarios, vaciar cesta, borrar tiendas/objetivos, añadir ingredientes/promos a la cesta o exportar ficheros) presenta primero una vista previa de solo lectura y exige confirmación explícita del usuario.
3. **Auditoría y reversibilidad:** Cada acción importante deja un registro en `action_log`. Los gastos anulados no se borran físicamente: pasan a `status = 'undone'` con asiento de anulación auditado.
4. **Cero nube por defecto:** El núcleo no requiere paquetes externos fuera de la librería estándar de Python; OCR (`tesseract-ocr`), `Pillow`, `pdftotext` y ASR (`whisper-cli`) son opcionales y se degradan con diagnósticos claros.

---

## Arquitectura bilingüe ES/EN

El idioma vive únicamente en la **capa de prompts**, nunca duplicando el esquema de datos:

- **Todos los prompts están en inglés:** `deploy/SOUL.md`, `deploy/AGENTS.md`, las 9 `skills/*/SKILL.md` y los prompts LLM de `grocerclaw/services/` (`llm_extract.py`, `nl_report.py`, `recipes.py`, `flyers.py`, `voice.py`), validados automáticamente con `python3 deploy/audit_prompts.py --check`.
- **Respuesta en el idioma del usuario:** Los prompts visibles incluyen la directiva obligatoria de responder en español o inglés según el mensaje entrante, sin mezclar idiomas en una misma respuesta.
- **Nombres intactos en extracción:** Los prompts de extracción ordenan preservar literalmente nombres de productos, marcas y tiendas. Extraer el mismo recibo en contexto ES y EN genera un JSON **idéntico byte a byte**.
- **Variables de idioma:** `GROCERCLAW_LANG=es|en` configura los comandos con prosa (`report ask`, `recipes suggest`, `flyer add`, `digest morning`) y `GROCERCLAW_ASR_LANG=es|en|auto` se exporta al motor de voz `GROCERCLAW_ASR_CMD`.

---

## Flujo de recibos (visión-primero con fallback automático)

1. `receipt batch` y `receipt extract` consultan `/models` (`supports_vision`).
2. Si el modelo soporta visión, lee directamente la imagen (`extraction_path: "vision_llm"`).
3. Si no hay visión o falla, preprocesa con PIL y ejecuta Tesseract OCR (`spa+eng`), enviando el texto al LLM con `response_format: json_schema` (`extraction_path: "ocr_llm"`).
4. Si no hay LLM configurado o falla la validación de esquema, entra el parser heurístico determinista (`source: "fallback_heuristic"`).
5. Se muestra la vista previa (items, categorías, diferencia >2 % frente al total del ticket, items sin precio) y solo tras confirmación se ejecuta `--apply` con rollback disponible vía `receipt undo <id>`.
