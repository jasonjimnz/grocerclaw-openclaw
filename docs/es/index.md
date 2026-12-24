# GrocerClaw (Español)

**Tu agente doméstico OpenClaw, privado y 100 % local, para la compra y la gestión del hogar.**

![Portada GrocerClaw](../assets/cover.png)

[Inicio rápido en 60s](inicio-rapido.md){ .md-button .md-button--primary }
[Arquitectura](arquitectura.md){ .md-button }
[Seguridad OpenShell](seguridad-openshell.md){ .md-button }
[Read in English](../index.md){ .md-button }

---

## ¿Qué es GrocerClaw?

GrocerClaw combina una única base de datos local SQLite y un CLI determinista en Python (salida JSON, sin dependencias externas en el núcleo) con **9 skills modulares de OpenClaw** operables desde Telegram y una **Mini App / PWA móvil** — con **cero nube por defecto**, **confirmación antes de escribir (confirm-before-write)** y aislamiento real en la **sandbox NVIDIA OpenShell**.

<div class="grid cards" markdown>

-   :material-shield-lock:{ .lg .middle } **Privacidad por diseño**

    ---

    Tus recibos, gastos, despensa y listas permanecen en tu propia base de datos SQLite local. Sin telemetría, sin seguimiento GPS y sin nube obligatoria.

-   :material-code-json:{ .lg .middle } **CLI JSON determinista + 9 Skills**

    ---

    Toda la lógica de dominio corre en Python stdlib con salida JSON exacta, orquestada mediante 9 skills (`skills/*/SKILL.md`) listas para ClawHub.

-   :material-translate:{ .lg .middle } **Asistente bilingüe ES/EN**

    ---

    Todos los prompts y skills están en inglés; el asistente responde automáticamente en español o inglés según tu mensaje sin traducir jamás nombres de productos, marcas o tiendas.

-   :material-security:{ .lg .middle } **Sandbox NVIDIA OpenShell**

    ---

    Aislamiento del sistema de ficheros con Landlock y política de red OPA Capa 7 que permite **únicamente** el endpoint LLM configurado; todo lo demás queda bloqueado y auditado en OCSF.

-   :material-receipt-text-check:{ .lg .middle } **Recibos visión-primero, folletos y voz**

    ---

    Procesa fotos de tickets (LLM con visión primero y fallback automático a Tesseract OCR + heurístico), folletos en foto/PDF, extractos CSV bancarios locales y notas de voz con ASR enchufable.

-   :material-cellphone-link:{ .lg .middle } **PWA móvil y modo familia**

    ---

    Web progresiva ligera en JavaScript puro (vistas solo lectura, escrituras limitadas a la cesta, token obligatorio en LAN) y modo familia multi-chat sobre una sola DB.

</div>

---

## Inicio rápido en 60 segundos

```bash
git clone https://github.com/jasonjimnz/grocerclaw-openclaw.git
cd grocerclaw-openclaw
./quickstart.sh
```

No necesitas GPU ni clave de API para probarlo: `./quickstart.sh` instala el runtime en `~/.grocerclaw/runtime`, crea una base de datos de demostración determinista, ejecuta `grocerclaw doctor` y muestra tu primer plan de compra inteligente y digest matutino en menos de un segundo.

---

## Resumen de capacidades

| Área | Funcionalidades |
|---|---|
| **Gastos, objetivos y alertas** | Gastos manuales e itemizados, presupuestos diarios/semanales/mensuales, forecast a 7 días, proyecciones de cierre, anomalías semanales, importación CSV bancaria 100 % local + undo, autocategorización jerárquica. |
| **Compra inteligente y multi-tienda** | Plan smart por caducidad, stock bajo, frecuencia y precio más barato; orden multi-tienda manual (`--visit-order`) o por subtotal descendente (sin GPS ni tracking); comparador por unidad (`€/kg`, `€/l`, `€/ud`) y alertas de precio (`price watch`). |
| **Despensa y hogar** | Categorías de alimentación y hogar (`hogar`, `higiene`, limpieza…), umbrales por producto (`0` = silenciado), sugerencias deterministas de caducidad y exportación a calendario `.ics` (`inv ical`). |
| **Recibos, folletos y voz** | Extracción visión-primero o Tesseract OCR + `json_schema` + fallback heurístico, `receipt batch` en un paso (preview/apply/undo), folletos con nota obligatoria de disponibilidad no verificada y notas de voz con ASR enchufable. |
| **Informes y SQL en lenguaje natural** | Informes mensuales/semanales, contador de tokens/coste LLM con tope informativo y consultas `report ask` con SQL de solo lectura estrictamente protegido. |
| **Recetas, PWA y familia** | Recetas basadas únicamente en el inventario real (priorizando caducidades), PWA móvil con escrituras restringidas a la cesta y allowlist familiar multi-chat. |

---

## OpenClaw Challenge — Round 2

Creado para el [OpenClaw Challenge — Round 2](https://dev.to/challenges/openclaw-2026-12-16) en el track **All I Want for Clawmas** y el sponsor track **North Pole Security** (NVIDIA OpenShell).

- **Artículo publicado en Dev.to:** [GrocerClaw: I Turned My Paper Receipts Into a 100% Local Groceries Agent—Locked Inside NVIDIA OpenShell](https://dev.to/jasonjimnz/grocerclaw-i-turned-my-paper-receipts-into-a-100-local-groceries-agent-locked-inside-nvidia-5ea9)
- **Tráiler oficial (60 s, EN):** [Ver en YouTube](https://youtu.be/U-_PBsKrUZs) · [`assets/trailer/grocerclaw-trailer-60s-en.mp4`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/assets/trailer/grocerclaw-trailer-60s-en.mp4) (con subtítulos `.srt` / `.vtt`)
- **Demo en terminal:** [`deploy/assets/demo/demo-terminal-grocerclaw.mp4`](https://github.com/jasonjimnz/grocerclaw-openclaw/blob/main/deploy/assets/demo/demo-terminal-grocerclaw.mp4)
- **Evidencias sanitizadas de OpenShell:** [Seguridad y OpenShell](seguridad-openshell.md)
