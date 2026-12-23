"""CLI de GrocerClaw — salida JSON determinista, una sola operación por llamada.

Uso:
  python3 -m grocerclaw.cli [--db PATH] <grupo> <acción> [opciones]

Grupos: stores, price, cart, trip, inv, receipt, expense, import, goal, category, alerts, suggest, recipe, voice, flyer, family, web, settings, report, digest, backup, export, init, doctor, demo, llm.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from . import db as db_mod
from .services import alerts as alerts_svc
from .services import backup as backup_svc
from .services import bank_csv as bank_csv_svc
from .services import categorize as categorize_svc
from .services import cart as cart_svc
from .services import demo as demo_svc
from .services import digest as digest_svc
from .services import doctor as doctor_svc
from .services import expenses as expenses_svc
from .services import family as family_svc
from .services import flyers as flyers_svc
from .services import goals as goals_svc
from .services import inventory as inv_svc
from .services import llm_cost as llm_cost_svc
from .services import llm_extract as llm_extract_svc
from .services import nl_report as nl_report_svc
from .services import receipts as receipts_svc
from .services import recipes as recipes_svc
from .services import reports as reports_svc
from .services import settings as settings_svc
from .services import stores as stores_svc
from .services import suggest as suggest_svc
from .services import trips as trips_svc
from .services import voice as voice_svc
from .services import webapp as webapp_svc


class RawOutput(str):
    """Salida de texto tal cual (p. ej. tabla legible de --best-value)."""


def emit(obj: object) -> None:
    if isinstance(obj, RawOutput):
        print(str(obj))
        return
    print(json.dumps(obj, ensure_ascii=False, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="grocerclaw.cli",
        description="GrocerClaw: tiendas, lista de compra, inventario, recibos, "
                    "gastos, objetivos y alertas (salida JSON).")
    parser.add_argument("--db", default=None,
                        help="Ruta de la SQLite (default: env GROCERCLAW_DB o data/grocerclaw.db)")
    groups = parser.add_subparsers(dest="group", required=True, metavar="<grupo>")

    # --- stores ------------------------------------------------------------
    p_stores = groups.add_parser("stores", help="Tiendas")
    st_sub = p_stores.add_subparsers(dest="action", required=True, metavar="<acción>")
    st_sub.add_parser("list", help="Lista tiendas")
    p = st_sub.add_parser("add", help="Añade una tienda")
    p.add_argument("name")
    p.add_argument("--notes", default="")
    p = st_sub.add_parser("update", help="Actualiza nombre/notas de una tienda")
    p.add_argument("name", help="Tienda actual (nombre o id)")
    p.add_argument("--new-name", default=None)
    p.add_argument("--notes", default=None)
    p = st_sub.add_parser("remove", help="Elimina una tienda (o restaura la última con --undo)")
    p.add_argument("name")
    p.add_argument("--undo", action="store_true", help="Restaura la tienda eliminada (con precios)")

    # --- price -------------------------------------------------------------
    p_price = groups.add_parser("price", help="Precios de referencia")
    pr_sub = p_price.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = pr_sub.add_parser("set", help="Fija el precio de un producto en una tienda")
    p.add_argument("store")
    p.add_argument("product")
    p.add_argument("price", type=float)
    p.add_argument("--unit", default="ud", help="Unidad (kg/g/l/ml/ud; desconocida → ud)")
    p.add_argument("--size", type=float, default=1.0, help="Tamaño del envase (p. ej. 1.5 kg, 500 ml)")
    p = pr_sub.add_parser("list", help="Lista precios (opcional: de un producto)")
    p.add_argument("product", nargs="?", default=None)
    p = pr_sub.add_parser("history", help="Historial de precios de un producto (Δ %% vs anterior)")
    p.add_argument("product")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--store", default=None)
    p = pr_sub.add_parser("compare", help="Compara €/unidad canónica (o --best-value cross-store)")
    p.add_argument("product", nargs="?", default=None)
    p.add_argument("--best-value", action="store_true",
                   help="Ranking de mejor valor por unidad cross-store (tabla legible; --json para JSON)")
    p.add_argument("--json", action="store_true",
                   help="Salida JSON con --best-value (por defecto tabla legible)")
    p_watch = pr_sub.add_parser("watch", help="Alertas de precio (--lt/--gt) por producto/tienda")
    w_sub = p_watch.add_subparsers(dest="watch_action", required=True, metavar="<acción>")
    p = w_sub.add_parser("add", help="Crea/actualiza un watch de precio")
    p.add_argument("--product", required=True)
    grp = p.add_mutually_exclusive_group(required=True)
    grp.add_argument("--lt", type=float, default=None, help="Dispara si precio < umbral")
    grp.add_argument("--gt", type=float, default=None, help="Dispara si precio > umbral")
    p.add_argument("--store", default=None, help="Limita el watch a una tienda")
    p = w_sub.add_parser("list", help="Lista watches con estado (disparada/no, último precio, tienda)")
    p.add_argument("--all", action="store_true", help="Incluye inactivos")
    p = w_sub.add_parser("remove", help="Elimina watch(s) de un producto")
    p.add_argument("--product", required=True)
    p.add_argument("--store", default=None, help="Elimina solo el watch de esa tienda")

    # --- cart --------------------------------------------------------------
    p_cart = groups.add_parser("cart", help="Lista de compra")
    c_sub = p_cart.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = c_sub.add_parser("add", help="Añade (o acumula) un producto a la lista")
    p.add_argument("product")
    p.add_argument("--qty", type=float, default=1.0)
    p.add_argument("--unit", default=None)
    p.add_argument("--price", type=float, default=None)
    p.add_argument("--store", default=None)
    p.add_argument("--purpose", default=None)
    c_sub.add_parser("list", help="Muestra la lista y su total")
    p = c_sub.add_parser("plan", help="Plan multi-tienda: mejor tienda por item, subtotales y orden (sin GPS)")
    p.add_argument("--store", default=None, help="Fuerza todas las líneas a esta tienda")
    p.add_argument("--visit-order", default=None,
                   help="Orden manual de visitas separado por comas (p. ej. Lidl,Mercadona,Alcampo); sin él: subtotal descendente")
    p.add_argument("--on", default=None, help="Fecha YYYY-MM-DD para validez de folletos")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p = c_sub.add_parser("clear", help="Vacía la lista (--undo restaura la última lista vaciada)")
    p.add_argument("--undo", action="store_true", help="Restaura la última lista vaciada")

    # --- trip --------------------------------------------------------------
    p_trip = groups.add_parser("trip", help="Viajes de compra")
    t_sub = p_trip.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = t_sub.add_parser("finish", help="Termina la compra: gasto + inventario")
    p.add_argument("--store", default=None)
    p.add_argument("--category", default="alimentacion")
    p.add_argument("--date", default=None, help="Fecha fija YYYY-MM-DD del viaje/gasto (fixtures)")
    p = t_sub.add_parser("plan", help="Plan de visita multi-tienda SOLO-LECTURA (orden manual o subtotal; sin GPS)")
    p.add_argument("--visit-order", default=None,
                   help="Orden manual de visitas separado por comas (p. ej. Lidl,Mercadona,Alcampo); sin él: subtotal descendente")
    p.add_argument("--store", default=None, help="Fuerza el plan a una tienda")
    p.add_argument("--on", default=None, help="Fecha YYYY-MM-DD para validez de folletos")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p = t_sub.add_parser("create", help="Crea viaje(s) desde el carrito (--from cart [--plan])")
    p.add_argument("--from", dest="from_", choices=["cart"], default="cart")
    p.add_argument("--plan", action="store_true", help="Un viaje por tienda según cart plan")
    p.add_argument("--store", default=None, help="Fuerza el plan a una tienda (con --plan)")
    p.add_argument("--category", default="alimentacion")
    p = t_sub.add_parser("list", help="Lista viajes")
    p.add_argument("--limit", type=int, default=30)
    p = t_sub.add_parser("show", help="Detalle de un viaje")
    p.add_argument("trip_id", type=int)

    # --- inv ---------------------------------------------------------------
    p_inv = groups.add_parser("inv", help="Inventario de casa")
    i_sub = p_inv.add_subparsers(dest="action", required=True, metavar="<acción>")
    i_sub.add_parser("list", help="Lista el inventario")
    p = i_sub.add_parser("adjust", help="Suma/resta cantidad (delta con signo)")
    p.add_argument("product")
    p.add_argument("delta", type=float)
    p.add_argument("--unit", default=None)
    p.add_argument("--expires", default=None, help="Fecha de caducidad YYYY-MM-DD")
    p = i_sub.add_parser("threshold", help="Umbral de stock por producto (0 = nunca avisa)")
    p.add_argument("product")
    p.add_argument("threshold", type=float, nargs="?", default=None)
    p.add_argument("--clear", action="store_true", help="Quita el umbral (vuelve al global)")
    p = i_sub.add_parser("ical", help="Genera .ics de caducidades (VCALENDAR/VEVENT; sin dependencias)")
    p.add_argument("--days", type=int, default=14, help="Días de ventana (default 14; incluye caducados)")
    p.add_argument("--out", default=None, help="Escribe el .ics en ARCHIVO (si no, stdout)")
    p.add_argument("--json", action="store_true", help="Resumen JSON {events, days, out, generated_at}")
    p.add_argument("--on", default=None, help="Fecha YYYY-MM-DD (determinista/tests)")

    # --- receipt -----------------------------------------------------------
    p_rec = groups.add_parser("receipt", help="Recibos (OCR + aplicación)")
    r_sub = p_rec.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = r_sub.add_parser("ocr", help="OCR de una imagen de recibo (tesseract)")
    p.add_argument("image")
    p.add_argument("--lang", default="spa+eng")
    p = r_sub.add_parser("apply", help="Aplica items extraídos: inventario + gasto")
    p.add_argument("receipt_id", type=int)
    p.add_argument("--items", required=True, help="JSON [{product, qty, unit, price}]")
    p.add_argument("--category", default="alimentacion")
    p.add_argument("--store", default=None)
    p.add_argument("--total", type=float, default=None,
                   help="Importe real pagado (p. ej. con promociones); por defecto suma de líneas")
    p.add_argument("--categories", default=None,
                   help='JSON de categorías por item (p. ej. ["alimentacion","higiene"]); '
                        "si se pasa, itemiza en un gasto por item")
    p.add_argument("--date", default=None,
                   help="Fecha fija YYYY-MM-DD de compra/gasto (fixtures/backfill)")
    p = r_sub.add_parser("batch",
                         help="Foto → lote: OCR+LLM, preview (sin escribir) o --apply (como 1 recibo) + undo")
    p.add_argument("image", help="Archivo .jpg/.jpeg/.png del recibo")
    p.add_argument("--store", default=None, help="Tienda (default: extraída del recibo)")
    p.add_argument("--apply", action="store_true",
                   help="Aplica el lote (SOLO tras mostrar el preview y confirmación)")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p.add_argument("--base-url", default=None, help="Endpoint LLM (default: env o vLLM)")
    p.add_argument("--model", default=None, help="Modelo LLM (default: env o Qwen)")
    p.add_argument("--timeout", type=int, default=None, help="Timeout LLM (s)")
    p.add_argument("--api-key", default=None, help="API key Bearer opcional (nunca se imprime)")
    p = r_sub.add_parser("extract",
                         help="Extrae items/total/tienda/fecha con LLM local (json_schema) + fallback")
    p.add_argument("receipt_id", type=int)
    p.add_argument("--no-llm", action="store_true", help="Fuerza el fallback heurístico")
    p.add_argument("--base-url", default=None, help="OpenAI-compatible base URL (default: env GROCERCLAW_LLM_URL or http://127.0.0.1:8000/v1)")
    p.add_argument("--model", default=None, help="Modelo (default: env GROCERCLAW_LLM_MODEL o nvidia/Qwen3.8-27B-NVFP4)")
    p.add_argument("--timeout", type=int, default=None)
    p.add_argument("--api-key", default=None,
                   help="API key Bearer (default: env GROCERCLAW_LLM_API_KEY; nunca se imprime)")
    p = r_sub.add_parser("undo", help="Deshace la aplicación de un recibo/lote batch (gastos anulados + inventario)")
    p.add_argument("receipt_id", type=int)
    r_sub.add_parser("list", help="Lista recibos")
    p = r_sub.add_parser("show", help="Muestra un recibo")
    p.add_argument("receipt_id", type=int)

    # --- expense -----------------------------------------------------------
    p_exp = groups.add_parser("expense", help="Gastos")
    e_sub = p_exp.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = e_sub.add_parser("add", help="Registra un gasto")
    p.add_argument("amount", type=float)
    p.add_argument("--store", default=None)
    p.add_argument("--category", default=None)
    p.add_argument("--description", default=None, help="Descripción del gasto (p. ej. item)")
    p.add_argument("--date", default=None, help="Fecha YYYY-MM-DD (para pruebas/backfill)")
    p.add_argument("--by", default=None, metavar="CHAT_ID|NOMBRE",
                   help="Atribución familiar (metadata, no permisos): guarda expenses.member")
    p = e_sub.add_parser("summary", help="Resumen de gastos por periodo")
    p.add_argument("--period", choices=["week", "month"], default="week")
    p.add_argument("--category", default=None)
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p = e_sub.add_parser("list", help="Últimos gastos (por defecto solo activos)")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--all", action="store_true", help="Incluye gastos anulados (status=undone)")
    p.add_argument("--by", default=None, metavar="CHAT_ID|NOMBRE",
                   help="Filtra por miembro atribuido (expenses.member)")

    # --- import (CSV bancario) --------------------------------------------
    p_imp = groups.add_parser("import", help="Importación de extractos bancarios CSV (local) y undo")
    imp_sub = p_imp.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = imp_sub.add_parser("csv", help="Importa un extracto bancario/billing CSV (100%% local, determinista)")
    p.add_argument("file", help="Archivo CSV (separador , o ; ; UTF-8 o latin-1)")
    p.add_argument("--dry-run", action="store_true",
                   help="Muestra mapeo de columnas, categorías y duplicados SIN escribir")
    p.add_argument("--store-map", default=None,
                   help="JSON opcional {tienda/patrón: categoría} (mapeo explícito)")
    p = imp_sub.add_parser("undo", help="Deshace un batch de importación (borra sus filas exactas)")
    p.add_argument("--batch", type=int, required=True,
                   help="ID de batch (action_log bank_import)")

    # --- category ----------------------------------------------------------
    p_cat = groups.add_parser("category", help="Auto-categorización: memoria aprendida y reglas")
    c_sub2 = p_cat.add_subparsers(dest="action", required=True, metavar="<acción>")
    c_sub2.add_parser("list", help="Memoria producto→categoría (nº de usos) y reglas explícitas")
    p = c_sub2.add_parser("set", help="Regla explícita producto → categoría")
    p.add_argument("product")
    p.add_argument("category", nargs="?", default=None)
    p.add_argument("--category", dest="category_opt", default=None,
                   help="Categoría (alternativa a argumento posicional)")
    p = c_sub2.add_parser("unset", help="Quita la regla explícita de un producto")
    p.add_argument("product")

    # --- goal --------------------------------------------------------------
    p_goal = groups.add_parser("goal", help="Objetivos de gasto")
    g_sub = p_goal.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = g_sub.add_parser("set", help="Crea/actualiza un objetivo")
    p.add_argument("name")
    p.add_argument("amount", type=float)
    p.add_argument("period", choices=["day", "daily", "week", "weekly",
                                      "month", "monthly"])
    p.add_argument("--category", default=None)
    p = g_sub.add_parser("status", help="Progreso de los objetivos")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p = g_sub.add_parser("remove", help="Elimina un objetivo (--undo restaura el último eliminado)")
    p.add_argument("name")
    p.add_argument("--undo", action="store_true", help="Restaura el objetivo eliminado")
    p = g_sub.add_parser("forecast", help="Proyección de fin de mes (pace 7 días / F1 / insufficient)")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p.add_argument("--name", default=None, help="Filtra por nombre de objetivo")
    p = g_sub.add_parser("projection", help="Proyección fin de mes vs objetivo (semanas/pace 7d; confianza)")
    p.add_argument("--month", default=None, help="Mes YYYY-MM (default: mes de --on/hoy)")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p.add_argument("--name", default=None, help="Filtra por nombre de objetivo")

    # --- report ------------------------------------------------------------
    p_rep = groups.add_parser("report", help="Informes de gastos (month|week)")
    rp_sub = p_rep.add_subparsers(dest="action", required=True, metavar="<acción>")
    for act, label in (("month", "Informe mensual (comparativa con el mes anterior)"),
                       ("week", "Informe semanal (comparativa con la semana anterior)")):
        p = rp_sub.add_parser(act, help=label)
        p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
        p.add_argument("--top", type=int, default=10, help="Nº de top items (default 10)")
        p.add_argument("--by", default=None, metavar="CHAT_ID|NOMBRE",
                       help="Filtra gastos por miembro atribuido (metadata; digest no cambia)")
    p = rp_sub.add_parser("anomalies", help="Anomalías por categoría (semana actual vs media de N previas)")
    p.add_argument("--weeks", type=int, default=4, help="Semanas previas de baseline (default 4)")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p.add_argument("--by", default=None, metavar="CHAT_ID|NOMBRE",
                   help="Filtra gastos por miembro atribuido")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p = rp_sub.add_parser("cost", help="Coste/uso LLM del mes (tokens, coste estimado, cap informativo)")
    p.add_argument("--month", default=None, help="Mes YYYY-MM (default: mes de --on/hoy)")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p = rp_sub.add_parser("ask", help="Pregunta en lenguaje natural → SQL solo lectura con guardas duras")
    p.add_argument("question")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p.add_argument("--base-url", default=None, help="Endpoint LLM (default: env GROCERCLAW_LLM_URL)")
    p.add_argument("--model", default=None, help="Modelo LLM (default: env GROCERCLAW_LLM_MODEL)")
    p.add_argument("--timeout", type=int, default=None, help="Timeout LLM en segundos")
    p.add_argument("--query-timeout", type=float, default=10.0,
                   help="Timeout de ejecución SQL en segundos (default 10)")
    p.add_argument("--api-key", default=None, help="API key opcional (nunca se imprime)")

    # --- digest ------------------------------------------------------------
    p_dig = groups.add_parser("digest", help="Digest matinal proactivo (solo informa)")
    dg_sub = p_dig.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = dg_sub.add_parser("morning", help="Digest matinal: presupuesto, caducidades, semana, stock bajo")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p.add_argument("--top", type=int, default=3, help="Nº de items en stock bajo (default 3)")
    p.add_argument("--chart", nargs="?", const="", default=None, metavar="ARCHIVO_PNG",
                   help="Genera gráfico PNG de gasto semanal (720x320; PIL opcional)")
    p.add_argument("--weeks", type=int, default=8, help="Nº de semanas del gráfico (default 8)")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")

    # --- voice -------------------------------------------------------------
    p_v = groups.add_parser("voice", help="Nota de voz → transcripción → compra (preview/apply)")
    v_sub = p_v.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = v_sub.add_parser("apply", help="Texto transcrito → lote (preview; --apply aplica como 1 recibo)")
    p.add_argument("--text", required=True, help="Transcripción de la nota de voz")
    p.add_argument("--apply", action="store_true",
                   help="Aplica el lote (SOLO tras mostrar el preview y confirmación)")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p.add_argument("--store", default=None, help="Tienda (default: la de la extracción)")
    p.add_argument("--base-url", default=None, help="Endpoint LLM (default: env GROCERCLAW_LLM_URL)")
    p.add_argument("--model", default=None, help="Modelo LLM (default: env)")
    p.add_argument("--timeout", type=int, default=None, help="Timeout LLM (s)")
    p.add_argument("--api-key", default=None, help="API key opcional (nunca se imprime)")
    p = v_sub.add_parser("note", help="Audio .ogg/.mp3/.wav → ASR (GROCERCLAW_ASR_CMD o LLM audio) → lote")
    p.add_argument("audio", help="Archivo .ogg/.mp3/.wav")
    p.add_argument("--apply", action="store_true",
                   help="Aplica el lote (SOLO tras mostrar el preview y confirmación)")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p.add_argument("--store", default=None, help="Tienda (default: la de la extracción)")
    p.add_argument("--base-url", default=None, help="Endpoint LLM (default: env GROCERCLAW_LLM_URL)")
    p.add_argument("--model", default=None, help="Modelo LLM (default: env)")
    p.add_argument("--timeout", type=int, default=None, help="Timeout LLM (s)")
    p.add_argument("--api-key", default=None, help="API key opcional (nunca se imprime)")
    p.add_argument("--asr-timeout", type=float, default=120.0,
                   help="Timeout del comando ASR (s, default 120)")

    # --- flyer -------------------------------------------------------------
    p_fly = groups.add_parser("flyer", help="Folletos: foto/PDF/manual → promos (disponibilidad no verificada)")
    f_sub = p_fly.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = f_sub.add_parser("add", help="Añade un folleto desde foto (jpg/png), PDF o --manual")
    p.add_argument("file", nargs="?", default=None, help="Archivo .jpg/.png/.pdf")
    p.add_argument("--manual", action="store_true", help="Modo sin LLM con --p producto:precio")
    p.add_argument("--store", default=None, help="Tienda (default: detectar del folleto/desconocida)")
    p.add_argument("--title", default=None, help="Título del folleto")
    p.add_argument("--valid-from", default=None, help="Fecha inicio validez YYYY-MM-DD")
    p.add_argument("--valid-until", default=None,
                   help="Fecha fin validez YYYY-MM-DD (default: LLM o +7 días)")
    p.add_argument("--p", action="append", default=[],
                   help="Manual: 'producto:precio' (repetible, p. ej. --p 'leche 1l:0.89')")
    p.add_argument("--base-url", default=None, help="Endpoint LLM (default: env GROCERCLAW_LLM_URL o vLLM)")
    p.add_argument("--model", default=None, help="Modelo LLM (default: env GROCERCLAW_LLM_MODEL)")
    p.add_argument("--timeout", type=int, default=None, help="Timeout LLM (s)")
    p.add_argument("--api-key", default=None, help="API key Bearer opcional (nunca se imprime)")
    p = f_sub.add_parser("list", help="Lista folletos (status activo/vencido/usado, promos activas)")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p = f_sub.add_parser("show", help="Muestra un folleto y todos sus productos")
    p.add_argument("flyer_id", type=int)
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p = f_sub.add_parser("use", help="Marca un producto como verificado/usado en tienda (opcional --add-to-cart)")
    p.add_argument("flyer_id", type=int)
    p.add_argument("--product", required=True, help="Producto del folleto (normalizado)")
    p.add_argument("--add-to-cart", action="store_true",
                   help="Añade a la cesta al precio promo (SOLO tras confirmación del usuario)")
    p.add_argument("--qty", type=float, default=1.0, help="Cantidad para --add-to-cart (default 1)")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p = f_sub.add_parser("remove", help="Elimina folleto y productos (reversible; --undo restaura)")
    p.add_argument("flyer_id", type=int)
    p.add_argument("--undo", action="store_true", help="Restaura el último folleto eliminado con ese id")
    p = f_sub.add_parser("restore", help="Restaura el último folleto eliminado con ese id")
    p.add_argument("flyer_id", type=int)
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")

    # --- recipe / recipes --------------------------------------------------
    p_rec = groups.add_parser("recipe", aliases=["recipes"],
                              help="Recetas: suggest/missing (LLM) + add/list (manual)")
    rc_sub = p_rec.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = rc_sub.add_parser("suggest",
                          help="Recetas con inventario/caducidad (LLM; sin LLM → no_llm + caducan pronto)")
    p.add_argument("--max", type=int, default=3, help="Nº máximo de recetas (default 3)")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p.add_argument("--base-url", default=None, help="Endpoint LLM (default: env GROCERCLAW_LLM_URL)")
    p.add_argument("--model", default=None, help="Modelo LLM (default: env)")
    p.add_argument("--timeout", type=int, default=None, help="Timeout LLM (s)")
    p.add_argument("--api-key", default=None, help="API key opcional (nunca se imprime)")
    p = rc_sub.add_parser("missing",
                          help="Ingredientes que faltan para una receta guardada o inline 'producto:qty unidad,...'")
    p.add_argument("--meal", required=True, help="Nombre de receta guardada o ingredientes")
    p.add_argument("--add-to-cart", action="store_true",
                   help="Añade los faltantes a la cesta (confirmación explícita; el agente pregunta antes)")
    p.add_argument("--json", action="store_true", help="Salida JSON (por defecto)")
    p = rc_sub.add_parser("add", help="Añade/actualiza una receta manual sin LLM")
    p.add_argument("--name", required=True)
    p.add_argument("--uses", default="",
                   help='Ingredientes: "tomate:2 kg,queso:1 ud" (separados por coma)')
    p = rc_sub.add_parser("list", help="Lista recetas guardadas")

    # --- suggest -----------------------------------------------------------
    p_sug = groups.add_parser("suggest", help="Sugerencias: caducidad / compras")
    su_sub = p_sug.add_subparsers(dest="action", required=True, metavar="<acción>")
    for act in ("caducidad", "compras"):
        p = su_sub.add_parser(act, help="Plan de caducidades: qué consume/compra antes de que caduque")
        p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
        p.add_argument("--days", type=int, default=None,
                       help="Ventana en días (default: settings expiry_days=7)")
    p = su_sub.add_parser("plan", help="Lista smart de compra (caducidad + frecuencia + mejor precio)")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p.add_argument("--days", type=int, default=None,
                   help="Ventana de caducidad en días (default: settings smart_expiry_days=3)")
    p.add_argument("--week", action="store_true",
                   help="Planificación semanal (horizonte 7 días en vez de 14)")
    p.add_argument("--add", action="store_true",
                   help="Añade los items del plan al carrito (cart add; dedupe/acumula)")
    p.add_argument("--max", type=int, default=None,
                   help="Con --add: máximo de items a añadir")
    p = su_sub.add_parser("insights", help="Insights accionables (recurrencia, umbral, price watch, objetivo); SOLO propuestas")
    p.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p.add_argument("--days", type=int, default=90,
                   help="Ventana de historial en días (default 90)")
    fmt_grp = p.add_mutually_exclusive_group()
    fmt_grp.add_argument("--json", action="store_true",
                         help="Salida JSON (por defecto)")
    fmt_grp.add_argument("--table", action="store_true",
                         help="Tabla legible en texto (propuestas)")

    # --- alerts ------------------------------------------------------------
    p_al = groups.add_parser("alerts", help="Alertas: stock bajo, caducidad, presupuesto")
    p_al.add_argument("--on", default=None, help="Fecha de referencia YYYY-MM-DD")
    p_al.add_argument("--threshold", type=float, default=None,
                      help="Umbral de stock bajo (default: settings low_stock_threshold)")
    p_al.add_argument("--expiry-days", type=int, default=None,
                      help="Días de aviso de caducidad (default: settings expiry_days)")
    p_al.add_argument("--limit", type=int, default=None,
                      help="Máximo de alertas low_stock (default: settings low_stock_limit=10; 0 = sin límite)")

    # --- backup / export ---------------------------------------------------
    p_bak = groups.add_parser("backup", help="Backup íntegro del SQLite (VACUUM INTO)")
    p_bak.add_argument("--out", required=True, help="Ruta del .db de backup")
    p_bak.add_argument("--overwrite", action="store_true",
                       help="Sobrescribe el fichero si ya existe")
    p_exp2 = groups.add_parser("export", help="Exporta todas las tablas (JSON por tabla o CSV plano)")
    p_exp2.add_argument("scope", nargs="?", choices=["all"], default=None,
                        help="all: todos los CSV planos + manifest.csv (idempotente)")
    p_exp2.add_argument("--format", choices=["csv", "json"], default="json")
    p_exp2.add_argument("--out", required=True, help="Directorio de salida")

    # --- init / doctor (T44 portabilidad) ----------------------------------
    p_init = groups.add_parser("init", help="Inicializa una base de datos (--demo)")
    p_init.add_argument("-d", "--db", dest="db_sub", default=None,
                        help="Ruta SQLite de destino (alternativa a --db global)")
    p_init.add_argument("--demo", action="store_true",
                        help="Crea una DB demo realista y determinista")
    p_init.add_argument("--force", action="store_true",
                        help="Sobrescribe la DB si ya existe")
    p_doc = groups.add_parser("doctor", help="Diagnóstico de instalación (JSON)")
    p_doc.add_argument("-d", "--db", dest="db_sub", default=None,
                       help="Ruta SQLite a diagnosticar (alternativa a --db global)")
    p_doc.add_argument("--skills-dir", default=None,
                       help="Directorio extra de skills a comprobar")
    p_doc.add_argument("--llm-url", default=None,
                       help="URL base LLM (default: env GROCERCLAW_LLM_URL)")
    p_doc.add_argument("--llm-timeout", type=int, default=5,
                       help="Timeout (s) para GET /models (default 5)")
    p_doc.add_argument("--json", action="store_true",
                       help="Salida JSON (siempre es JSON; flag por compatibilidad)")
    p_doc.add_argument("--api-key", default=None,
                       help="API key Bearer para GET /models (default: env GROCERCLAW_LLM_API_KEY; nunca se imprime)")
    p_demo = groups.add_parser("demo", help="Demo en una llamada: init --demo + doctor + suggest plan + digest (JSON)")
    p_demo.add_argument("--force", action="store_true",
                        help="Re-siembra la DB demo aunque ya exista")
    p_demo.add_argument("--on", default=None,
                        help="Fecha de referencia YYYY-MM-DD (default: 2026-12-19)")
    p_demo.add_argument("--skills-dir", default=None,
                        help="Directorio de skills para doctor")
    p_demo.add_argument("--llm-url", default=None,
                        help="URL base LLM para doctor (default: env GROCERCLAW_LLM_URL)")
    p_demo.add_argument("--llm-timeout", type=int, default=5,
                        help="Timeout (s) para GET /models (default 5)")
    p_demo.add_argument("--api-key", default=None,
                        help="API key Bearer para doctor (default: env GROCERCLAW_LLM_API_KEY)")
    p_llm = groups.add_parser("llm", help="Cliente LLM: diagnóstico de endpoint/modelo/key")
    llm_sub = p_llm.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = llm_sub.add_parser("test", help="Prueba GET /models (+ --sample extrae un recibo mock)")
    p.add_argument("--base-url", default=None,
                   help="Base URL OpenAI-compatible (default: env GROCERCLAW_LLM_URL)")
    p.add_argument("--model", default=None,
                   help="Modelo (default: env GROCERCLAW_LLM_MODEL)")
    p.add_argument("--api-key", default=None,
                   help="API key Bearer (default: env GROCERCLAW_LLM_API_KEY; nunca se imprime)")
    p.add_argument("--sample", action="store_true",
                   help="Extrae un recibo mock de muestra (json_schema o JSON-texto)")
    p.add_argument("--timeout", type=int, default=None,
                   help="Timeout (s) de la extracción de muestra (default: GROCERCLAW_LLM_TIMEOUT o 60)")
    p.add_argument("--json", action="store_true",
                   help="Salida JSON (siempre es JSON; flag por compatibilidad)")

    # --- family ------------------------------------------------------------
    p_fam = groups.add_parser("family", help="Modo familia: allowlist multi-chat (snippet OpenClaw; misma DB)")
    f_sub = p_fam.add_subparsers(dest="action", required=True, metavar="<acción>")
    p = f_sub.add_parser("add", help="Añade chat a la allowlist familiar y regenera el snippet")
    p.add_argument("chat_id")
    p.add_argument("--name", default=None, help="Nombre del miembro (opcional)")
    p = f_sub.add_parser("list", help="Lista owner (marcado) + miembros (nombre, added_at)")
    p = f_sub.add_parser("remove", help="Quita un miembro (el owner no puede quitarse a sí mismo)")
    p.add_argument("chat_id")
    p = f_sub.add_parser("snippet", help="Muestra el snippet {allowlist} para la config de OpenClaw")
    p.add_argument("--show", action="store_true", help="Muestra el JSON allowlist")
    p.add_argument("--write", action="store_true", help="Regenera el archivo snippet propio")

    # --- web (Mini App / PWA) ----------------------------------------------
    p_web = groups.add_parser("web", help="Mini App / PWA local: inventario + cesta desde el móvil")
    p_web.add_argument("--port", type=int, default=8090, help="Puerto HTTP (default 8090)")
    p_web.add_argument("--host", default="127.0.0.1",
                       help="Host (default 127.0.0.1; 0.0.0.0/LAN requiere GROCERCLAW_WEB_TOKEN)")
    p_web.add_argument("--db", dest="db_web", default=None,
                       help="Ruta SQLite (default: --db global / env / runtime)")
    p_web.add_argument("--json", action="store_true", help="Compatibilidad (web no imprime JSON al arrancar)")

    # --- settings ----------------------------------------------------------
    p_set = groups.add_parser("settings", help="Ajustes (umbrales de alertas)")
    s_sub = p_set.add_subparsers(dest="action", required=True, metavar="<acción>")
    s_sub.add_parser("list", help="Lista ajustes con sus defaults")
    p = s_sub.add_parser("get", help="Lee un ajuste")
    p.add_argument("key")
    p = s_sub.add_parser("set", help="Fija un ajuste")
    p.add_argument("key")
    p.add_argument("value")

    return parser


def run(args: argparse.Namespace, conn: sqlite3.Connection | None) -> object:
    g, a = args.group, getattr(args, "action", None)

    if g == "doctor":
        return doctor_svc.doctor(
            db_mod.resolve_db_path(getattr(args, "db_sub", None) or args.db),
            skills_dir=args.skills_dir,
            llm_url=args.llm_url, llm_timeout=args.llm_timeout,
            api_key=getattr(args, "api_key", None))
    if g == "llm":
        if a == "test":
            return llm_extract_svc.llm_test(
                sample=bool(getattr(args, "sample", False)),
                base_url=getattr(args, "base_url", None),
                model=getattr(args, "model", None),
                api_key=getattr(args, "api_key", None),
                timeout=getattr(args, "timeout", None),
                db_path=getattr(args, "db", None))
        raise ValueError(f"Acción de llm no soportada: {a}")
    if g == "init":
        if not getattr(args, "demo", False):
            raise ValueError("Por ahora solo está soportado `grocerclaw init --demo`")
        return demo_svc.seed_demo(
            db_mod.resolve_db_path(getattr(args, "db_sub", None) or args.db),
            force=args.force)
    if g == "demo":
        return demo_svc.run_demo(
            db_mod.resolve_db_path(args.db), force=args.force, on=args.on,
            skills_dir=args.skills_dir, llm_url=args.llm_url,
            llm_timeout=args.llm_timeout,
            api_key=getattr(args, "api_key", None))

    if g == "stores":
        if a == "list":
            items = stores_svc.list_stores(conn)
            return {"stores": items, "count": len(items)}
        if a == "add":
            return {"store": stores_svc.create_store(conn, args.name, args.notes)}
        if a == "update":
            updated = stores_svc.update_store(conn, args.name, new_name=args.new_name,
                                              notes=args.notes)
            if not updated:
                raise ValueError(f"Tienda no encontrada: {args.name}")
            return {"store": updated}
        if a == "remove":
            if getattr(args, "undo", False):
                return stores_svc.undo_remove_store(conn, args.name)
            if not stores_svc.remove_store(conn, args.name):
                raise ValueError(f"Tienda no encontrada: {args.name}")
            return {"removed": True, "store": args.name}

    if g == "price":
        if a == "set":
            return {"price": stores_svc.set_price(
                conn, args.store, args.product, args.price,
                unit=args.unit, size=args.size)}
        if a == "list":
            items = stores_svc.list_prices(conn, args.product)
            return {"prices": items, "count": len(items)}
        if a == "history":
            return stores_svc.price_history(conn, args.product, limit=args.limit,
                                            store=args.store)
        if a == "compare":
            if getattr(args, "best_value", False):
                res = stores_svc.best_value(conn, args.product)
                if getattr(args, "json", False):
                    return res
                return RawOutput(stores_svc.format_best_value_table(res))
            if not args.product:
                raise ValueError("Indica un producto (o usa --best-value)")
            return stores_svc.compare_prices(conn, args.product)
        if a == "watch":
            wa = getattr(args, "watch_action", None)
            if wa == "add":
                op = "lt" if args.lt is not None else "gt"
                th = args.lt if args.lt is not None else args.gt
                return {"watch": stores_svc.watch_add(
                    conn, args.product, op, th, store=args.store)}
            if wa == "list":
                items = stores_svc.watch_list(
                    conn, include_inactive=bool(getattr(args, "all", False)))
                return {"watches": items, "count": len(items)}
            if wa == "remove":
                return stores_svc.watch_remove(
                    conn, args.product, store=getattr(args, "store", None))

    if g == "cart":
        if a == "add":
            return {"item": cart_svc.add_item(
                conn, args.product, quantity=args.qty, unit=args.unit,
                price=args.price, store=args.store, purpose=args.purpose)}
        if a == "list":
            items = cart_svc.list_items(conn)
            return {"items": items, "count": len(items), "total": cart_svc.cart_total(items)}
        if a == "plan":
            return cart_svc.plan(conn, store=args.store,
                                 visit_order=getattr(args, "visit_order", None),
                                 on=getattr(args, "on", None))
        if a == "clear":
            if getattr(args, "undo", False):
                return cart_svc.undo_last_clear(conn)
            return {"cleared": cart_svc.clear(conn)}

    if g == "trip":
        if a == "finish":
            return trips_svc.finish_trip(conn, store=args.store,
                                         category=args.category, date=args.date)
        if a == "plan":
            return trips_svc.plan_visit(
                conn, visit_order=getattr(args, "visit_order", None),
                store=getattr(args, "store", None),
                on=getattr(args, "on", None))
        if a == "create":
            return trips_svc.create_trips(conn, plan=args.plan,
                                          category=args.category, store=args.store)
        if a == "list":
            items = trips_svc.list_trips(conn, limit=args.limit)
            return {"trips": items, "count": len(items)}
        if a == "show":
            trip = trips_svc.get_trip(conn, args.trip_id)
            if not trip:
                raise ValueError(f"Viaje no encontrado: {args.trip_id}")
            return {"trip": trip}

    if g == "inv":
        if a == "list":
            items = inv_svc.list_inventory(conn)
            return {"items": items, "count": len(items)}
        if a == "adjust":
            return {"item": inv_svc.adjust(conn, args.product, args.delta,
                                           unit=args.unit, expires_on=args.expires)}
        if a == "threshold":
            if getattr(args, "clear", False):
                return {"item": inv_svc.clear_threshold(conn, args.product)}
            if args.threshold is None:
                raise ValueError("Indica un umbral >= 0 o usa --clear")
            return {"item": inv_svc.set_threshold(conn, args.product, args.threshold)}
        if a == "ical":
            res = inv_svc.expiry_ical(conn, days=args.days, out=args.out,
                                      on=getattr(args, "on", None))
            if getattr(args, "json", False):
                summary = {k: res[k] for k in
                           ("events", "days", "out", "generated_at")}
                if res.get("warning"):
                    summary["warning"] = res["warning"]
                return summary
            if res.get("warning"):
                print(f"warning: {res['warning']}", file=sys.stderr)
            return RawOutput(res["ics"])

    if g == "receipt":
        if a == "ocr":
            return {"receipt": receipts_svc.ocr_receipt(conn, args.image, lang=args.lang)}
        if a == "apply":
            raw = args.items
            if raw == "-":
                raw = sys.stdin.read()
            return receipts_svc.apply_receipt(conn, args.receipt_id, raw,
                                              category=args.category, store=args.store,
                                              total=getattr(args, "total", None),
                                              categories=getattr(args, "categories", None),
                                              date=getattr(args, "date", None))
        if a == "batch":
            return receipts_svc.batch_receipt(
                conn, args.image, store=getattr(args, "store", None),
                apply=bool(getattr(args, "apply", False)),
                base_url=getattr(args, "base_url", None),
                model=getattr(args, "model", None),
                timeout=getattr(args, "timeout", None),
                api_key=getattr(args, "api_key", None))
        if a == "extract":
            rec = receipts_svc.get_receipt(conn, args.receipt_id)
            if not rec:
                raise ValueError(f"Recibo no encontrado: {args.receipt_id}")
            # F6 (2026-12-23): vision-first — si el LLM soporta visión
            # (probe /models, como flyers) se extrae directo de la foto
            # guardada; si no (o falla) se usa el texto OCR.
            vision_ok = False
            try:
                from . import flyers as _fl
                vi = _fl.model_vision_info(
                    args.base_url or llm_extract_svc.DEFAULT_BASE_URL,
                    args.model or llm_extract_svc.DEFAULT_MODEL, timeout=5,
                    api_key=getattr(args, "api_key", None))
                vision_ok = bool(vi.get("supported"))
            except Exception:
                vision_ok = False
            res = None
            if vision_ok and rec.get("image_path"):
                try:
                    res = llm_extract_svc.extract_receipt_image(
                        rec["image_path"], base_url=args.base_url,
                        model=args.model, timeout=args.timeout,
                        api_key=getattr(args, "api_key", None))
                except Exception:  # visión falló → OCR
                    res = None
            if res is None:
                if not (rec.get("ocr_text") or "").strip():
                    raise ValueError(f"El recibo {args.receipt_id} no tiene texto OCR")
                res = llm_extract_svc.extract_receipt_text(
                    rec["ocr_text"], base_url=args.base_url, model=args.model,
                    timeout=args.timeout, use_llm=not args.no_llm,
                    api_key=getattr(args, "api_key", None))
            if res.get("usage") and str(res.get("source", "")).startswith("llm_"):
                try:
                    recorded = llm_cost_svc.record_usage(
                        conn, llm_cost_svc.RECEIPT_KIND,
                        {"receipt_id": args.receipt_id,
                         "source": res.get("source"),
                         "schema_valid": res.get("schema_valid"),
                         "items_count": len((res.get("extraction") or {}).get("items") or []),
                         "total": (res.get("extraction") or {}).get("total")},
                        usage=res.get("usage"), model=res.get("model"),
                        base_url=args.base_url or llm_extract_svc.DEFAULT_BASE_URL)
                    if recorded:
                        res["tokens_in"] = recorded["tokens_in"]
                        res["tokens_out"] = recorded["tokens_out"]
                        res["cost_usd"] = recorded["cost_usd"]
                        res["usage_action_log_id"] = recorded["action_log_id"]
                except Exception as exc:
                    res["usage_record_error"] = f"{type(exc).__name__}: {exc}"
            return res
        if a == "undo":
            return receipts_svc.undo_receipt(conn, args.receipt_id)
        if a == "list":
            items = receipts_svc.list_receipts(conn)
            return {"receipts": items, "count": len(items)}
        if a == "show":
            rec = receipts_svc.get_receipt(conn, args.receipt_id)
            if not rec:
                raise ValueError(f"Recibo no encontrado: {args.receipt_id}")
            return {"receipt": rec}

    if g == "expense":
        if a == "add":
            created = f"{args.date} 12:00:00" if args.date else None
            if args.category:
                category, cat_source = args.category, "manual"
            else:
                category, cat_source = categorize_svc.categorize(
                    description=args.description, store=args.store, db=conn)
            expense = expenses_svc.add_expense(
                conn, args.amount, store=args.store, category=category,
                source="manual", created_at=created, description=args.description,
                member=getattr(args, "by", None))
            return {"expense": expense, "category_source": cat_source}
        if a == "summary":
            return expenses_svc.summary(conn, period=args.period,
                                        category=args.category, on=args.on)
        if a == "list":
            items = expenses_svc.list_expenses(
                conn, limit=args.limit,
                include_undone=getattr(args, "all", False),
                by=getattr(args, "by", None))
            return {"expenses": items, "count": len(items)}

    if g == "goal":
        if a == "set":
            return {"goal": goals_svc.set_goal(conn, args.name, args.amount, args.period,
                                               category=args.category)}
        if a == "status":
            items = goals_svc.status(conn, on=args.on)
            return {"goals": items, "count": len(items)}
        if a == "forecast":
            return goals_svc.forecast(conn, on=args.on, name=args.name)
        if a == "projection":
            return goals_svc.projection(conn, month=getattr(args, "month", None),
                                        on=getattr(args, "on", None),
                                        name=getattr(args, "name", None))
        if a == "remove":
            if getattr(args, "undo", False):
                return goals_svc.undo_remove_goal(conn, args.name)
            if not goals_svc.remove_goal(conn, args.name):
                raise ValueError(f"Objetivo no encontrado: {args.name}")
            return {"removed": True, "goal": args.name}

    if g == "report":
        if a == "anomalies":
            return reports_svc.report_anomalies(
                conn, weeks=getattr(args, "weeks", 4),
                on=getattr(args, "on", None),
                by=getattr(args, "by", None))
        if a == "cost":
            return llm_cost_svc.report_cost(
                conn, month=getattr(args, "month", None),
                on=getattr(args, "on", None))
        if a == "ask":
            return nl_report_svc.report_ask(
                conn, args.question,
                base_url=getattr(args, "base_url", None),
                model=getattr(args, "model", None),
                timeout=getattr(args, "timeout", None),
                api_key=getattr(args, "api_key", None),
                query_timeout=getattr(args, "query_timeout", 10.0))
        if a not in ("month", "week"):
            raise ValueError(f"Acción de report no soportada: {a}")
        return reports_svc.build_report(
            conn, period=a, on=args.on, top=args.top,
            by=getattr(args, "by", None))

    if g == "digest":
        if a == "morning":
            chart_arg = getattr(args, "chart", None)
            chart_requested = chart_arg is not None
            chart_path = chart_arg if chart_arg else None
            return digest_svc.morning(
                conn, on=args.on, top=args.top,
                chart=chart_requested, chart_path=chart_path,
                weeks=getattr(args, "weeks", 8))
        raise ValueError(f"Acción de digest no soportada: {a}")

    if g == "import":
        if a == "csv":
            return bank_csv_svc.import_csv(
                conn, args.file, dry_run=bool(getattr(args, "dry_run", False)),
                store_map_path=getattr(args, "store_map", None))
        if a == "undo":
            return bank_csv_svc.undo_bank_import(conn, args.batch)
        raise ValueError(f"Acción de import no soportada: {a}")

    if g == "category":
        if a == "list":
            return categorize_svc.list_categories(conn)
        if a == "set":
            cat = args.category or getattr(args, "category_opt", None)
            if not cat:
                raise ValueError(
                    "Indica la categoría: category set <producto> <categoría> "
                    "o --category <categoría>")
            return categorize_svc.set_product_rule(conn, args.product, cat)
        if a == "unset":
            return categorize_svc.unset_product_rule(conn, args.product)
        raise ValueError(f"Acción de category no soportada: {a}")

    if g == "voice":
        if a == "apply":
            return voice_svc.voice_apply_text(
                conn, args.text, apply=bool(getattr(args, "apply", False)),
                store=getattr(args, "store", None),
                base_url=getattr(args, "base_url", None),
                model=getattr(args, "model", None),
                timeout=getattr(args, "timeout", None),
                api_key=getattr(args, "api_key", None))
        if a == "note":
            return voice_svc.voice_note(
                conn, args.audio, apply=bool(getattr(args, "apply", False)),
                store=getattr(args, "store", None),
                base_url=getattr(args, "base_url", None),
                model=getattr(args, "model", None),
                timeout=getattr(args, "timeout", None),
                api_key=getattr(args, "api_key", None),
                asr_timeout=float(getattr(args, "asr_timeout", 120.0)))
        raise ValueError(f"Acción de voice no soportada: {a}")

    if g in ("recipe", "recipes"):
        if a == "suggest":
            return recipes_svc.suggest_recipes(
                conn, max_recipes=getattr(args, "max", 3),
                on=getattr(args, "on", None),
                base_url=getattr(args, "base_url", None),
                model=getattr(args, "model", None),
                timeout=getattr(args, "timeout", None),
                api_key=getattr(args, "api_key", None))
        if a == "missing":
            return recipes_svc.missing_for_meal(
                conn, args.meal,
                add_to_cart=bool(getattr(args, "add_to_cart", False)))
        if a == "add":
            return {"recipe": recipes_svc.add_recipe(
                conn, args.name, getattr(args, "uses", ""))}
        if a == "list":
            items = recipes_svc.list_recipes(conn)
            return {"recipes": items, "count": len(items)}
        raise ValueError(f"Acción de recipe no soportada: {a}")

    if g == "flyer":
        if a == "add":
            if getattr(args, "manual", False):
                return flyers_svc.add_flyer(
                    conn, manual=True,
                    manual_products=getattr(args, "p", []) or [],
                    store=args.store, title=args.title,
                    valid_from=args.valid_from, valid_until=args.valid_until)
            if not args.file:
                raise ValueError(
                    "Indica un archivo .jpg/.png/.pdf o usa --manual --p producto:precio")
            return flyers_svc.add_flyer(
                conn, source_path=args.file, store=args.store,
                title=args.title, valid_from=args.valid_from,
                valid_until=args.valid_until,
                base_url=args.base_url, model=args.model,
                timeout=args.timeout, api_key=args.api_key)
        if a == "list":
            return flyers_svc.list_flyers(conn, on=args.on)
        if a == "show":
            return flyers_svc.show_flyer(conn, args.flyer_id, on=args.on)
        if a == "use":
            return flyers_svc.use_flyer(
                conn, args.flyer_id, args.product,
                add_to_cart=bool(getattr(args, "add_to_cart", False)),
                qty=getattr(args, "qty", 1.0), on=args.on)
        if a == "remove":
            if getattr(args, "undo", False):
                return flyers_svc.restore_flyer(conn, args.flyer_id)
            return flyers_svc.remove_flyer(conn, args.flyer_id)
        if a == "restore":
            return flyers_svc.restore_flyer(conn, args.flyer_id, on=args.on)
        raise ValueError(f"Acción de flyer no soportada: {a}")

    if g == "suggest":
        if a == "plan":
            horizon = 7 if getattr(args, "week", False) else 14
            if getattr(args, "add", False):
                plan = suggest_svc.smart_plan(conn, on=args.on, horizon_days=horizon,
                                              days=args.days)
                return suggest_svc.smart_plan_add(conn, plan, max_items=args.max)
            return suggest_svc.smart_plan(conn, on=args.on, horizon_days=horizon,
                                          days=args.days)
        if a in ("caducidad", "compras"):
            return suggest_svc.caducidad_plan(conn, on=getattr(args, "on", None),
                                              days=getattr(args, "days", None))
        if a == "insights":
            res = suggest_svc.insights(conn, on=args.on,
                                       window_days=args.days)
            if getattr(args, "table", False):
                return RawOutput(suggest_svc.format_insights_table(res))
            return res
        raise ValueError(f"Acción de suggest no soportada: {a}")

    if g == "alerts":
        return alerts_svc.alerts(conn, on=args.on, threshold=args.threshold,
                                 expiry_days=args.expiry_days,
                                 limit=getattr(args, "limit", None))

    if g == "backup":
        return backup_svc.backup_db(conn, args.out, overwrite=args.overwrite)

    if g == "export":
        if args.scope == "all":
            return backup_svc.export_all(conn, out_dir=args.out)
        return backup_svc.export_db(conn, fmt=args.format, out_dir=args.out)

    if g == "family":
        if a == "add":
            return family_svc.add_member(conn, args.chat_id,
                                         name=getattr(args, "name", None))
        if a == "list":
            return family_svc.list_family(conn)
        if a == "remove":
            return family_svc.remove_member(conn, args.chat_id)
        if a == "snippet":
            if getattr(args, "write", False):
                return family_svc.write_snippet(conn)
            return family_svc.show_snippet(conn)
        raise ValueError(f"Acción de family no soportada: {a}")

    if g == "settings":
        if a == "list":
            items = settings_svc.list_settings(conn)
            return {"settings": items, "count": len(items)}
        if a == "get":
            value = settings_svc.get_setting(conn, args.key)
            if value is None:
                raise ValueError(f"Ajuste desconocido: {args.key}")
            return {"key": args.key, "value": value}
        if a == "set":
            return {"setting": settings_svc.set_setting(conn, args.key, args.value)}

    raise ValueError(f"Comando no soportado: {g} {a}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.group == "web":
            path = getattr(args, "db_web", None) or args.db
            try:
                webapp_svc.serve(
                    path, host=getattr(args, "host", "127.0.0.1"),
                    port=int(getattr(args, "port", 8090)))
            except KeyboardInterrupt:
                pass
            return 0
        if args.group in ("doctor", "init", "demo", "llm"):
            emit(run(args, None))
        else:
            conn = db_mod.open_db(args.db)
            try:
                emit(run(args, conn))
            finally:
                conn.close()
    except (ValueError, RuntimeError, OSError) as exc:
        emit({"error": str(exc)})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
