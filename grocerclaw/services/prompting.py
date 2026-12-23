"""Ciclo 2 — shared prompt/language helpers (prompts in English, runtime ES/EN).

Contract (DESIGN.md §8):
- Every LLM prompt is written in English.
- Prompts that produce user-visible prose carry `LANGUAGE_DIRECTIVE`.
- Extraction prompts carry `PRESERVE_NAMES_DIRECTIVE` (product/brand/store
  names are data and are never translated).
- The runtime follows the incoming message language (Spanish or English)
  through `GROCERCLAW_LANG` / explicit `lang` parameters; the SQLite schema
  and the CLI operations are unchanged (language is a prompt layer, not data).
"""
from __future__ import annotations

import os
import re

LANGUAGE_DIRECTIVE = (
    "Respond in the user's language (Spanish or English), matching the "
    "incoming message. Never mix languages in one reply. Do not translate "
    "product names, brand names, store names or user-provided strings."
)
PRESERVE_NAMES_DIRECTIVE = (
    "Preserve product names exactly as written (do not translate)."
)
LANG_ENV = "GROCERCLAW_LANG"
SUPPORTED_LANGS = ("es", "en")

_ES_STOP = set("""
de la el en que y los las un una para con del al es por como mas pero si ya
cuando donde este esta estos estas ese esa eso lo le su sus tus mis te tu
nosotros usar usa ejecuta devuelve responde muestra pregunta confirma antes
tras solo cada desde hasta entre sobre tambien tampoco nunca siempre eres
hablas tienes puedes debes recuerda indica avisa datos recibo producto
productos precio precios tienda tiendas lista compra gastos objetivo
objetivos alertas inventario caduca caducan proximos reglas obligatorias
unicamente valido sin markdown texto fuera contrato exacto importe unidad
unidades cantidad cantidades segun usuarios usuario mensaje entrante idioma
espanol ingles traducir nombres marcas cuanto cuanta cuantos cuantas ha
hemos han hay tengo tiene tenemos hoy semana semanal mes mensual ano gracias
hola buenas dias favor cual cuales dime dame hazme prepara resumen informe
receta recetas presupuesto gastado gasto gaste compre comprado anade anadir
agrega cesta ayer manana lunes martes miercoles jueves viernes sabado domingo
enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre
diciembre quiero necesito estoy soy esta estan estos estas
""".split())
_EN_STOP = set("""
the and to of in is are for with you your this that it on be as not or from
by at an will must do does did use using return only when if then than them
they their there here what which who how all any can into have was were but
so yes language respond user message incoming never mix one reply translate
product products names brand brands store stores string strings preserve
exactly written recipe recipes inventory missing uses servings note rules
mandatory quantity price prices receipt contract exact valid json markdown
outside text schema question answer database tables table columns types
allowed query select limit active results result more spent spend bought buy
much many my we our should could would please thanks thank hi hello good
morning today now week weekly month monthly year summary report list cart
shopping added add show give tell extract data count number
""".split())


def language_scores(text: str | None) -> tuple[int, int]:
    """Return `(spanish_stopwords, english_stopwords)` counts for `text`."""
    low = " " + re.sub(r"[^a-zA-ZáéíóúüñÁÉÍÓÚÜÑ ]+", " ", str(text or "")) + " "
    low = (low.lower().replace("á", "a").replace("é", "e").replace("í", "i")
              .replace("ó", "o").replace("ú", "u").replace("ü", "u")
              .replace("ñ", "n"))
    toks = low.split()
    return (sum(1 for t in toks if t in _ES_STOP),
            sum(1 for t in toks if t in _EN_STOP))


def detect_language(text: str | None) -> str:
    """Deterministic ES/EN detector for short messages (`es` or `en`)."""
    es, en = language_scores(text)
    if es == 0 and en == 0:
        return "es"  # neutral/short (numbers, product names): keep prior default
    # Spanish-only characters are a strong signal even when stopwords are few.
    if re.search(r"[¿¡ñáéíóúü]", str(text or ""), re.IGNORECASE) and es >= en:
        return "es"
    return "en" if en > es else "es"


def normalize_lang(value: str | None) -> str | None:
    """Return 'es'/'en' for a supported language hint, else None."""
    if value is None:
        return None
    txt = str(value).strip().lower()
    if not txt or txt == "auto":
        return None
    if txt.startswith("es"):
        return "es"
    if txt.startswith("en"):
        return "en"
    return None


def resolve_lang(lang: str | None = None, default: str = "es") -> str:
    """Explicit `lang` > env GROCERCLAW_LANG > default ('es')."""
    for raw in (lang, os.environ.get(LANG_ENV)):
        got = normalize_lang(raw)
        if got:
            return got
    fallback = normalize_lang(default)
    return fallback or "es"


def lang_name(lang: str) -> str:
    return "English" if normalize_lang(lang) == "en" else "Spanish"


def language_hint(lang: str | None) -> str:
    """Optional sentence naming the user's language for prompt context."""
    got = normalize_lang(lang)
    if not got:
        return ""
    return f" The user's language is {lang_name(got)}."
