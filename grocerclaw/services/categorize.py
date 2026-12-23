"""Auto-categorización de gastos (T28 / G1): reglas + memoria de último uso.

``categorize(description, products=None, store=None, db=None, on=None)``
devuelve ``(category, source)`` de forma determinista:

1. **Reglas explícitas de producto** (`settings["category_products"]`, editables
   con `category set/unset <producto> <categoría>`) → `source="rules"`.
2. **Reglas por palabra** (tabla curada `BASE_RULES` en código; se puede
   sobrescribir entera con el setting `category_rules`, JSON
   `{"categoria": ["palabra", ...]}`) → `source="rules"`.
3. **Memoria de último uso**: si algún gasto activo anterior con el mismo
   producto normalizado (minúsculas, sin acentos, singular/plural simple) tiene
   categoría, se reutiliza la del uso más reciente → `source="learned"`.
4. Fallback: `("alimentacion", "default")`.

Solo groceries, sin dependencias externas. No reescribe gastos existentes:
aprende de los gastos nuevos (los gastos con `description` y `category` son la
memoria). `store` y `on` se aceptan en la firma para futuras reglas/contexto.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata

from .core import clean_name, rows, tx

DEFAULT_CATEGORY = "alimentacion"
RULES_SETTING = "category_rules"          # override editable de la tabla base
PRODUCTS_SETTING = "category_products"    # reglas explícitas producto → categoría

# Tabla base curada (semántica groceries). Sobrescribible en settings.
BASE_RULES: dict[str, list[str]] = {
    "lacteos": [
        "leche", "yogur", "queso", "mantequilla", "nata", "requeson", "kefir",
        "batido", "actimel", "cuajada", "mantequilla",
    ],
    "bebida": [
        "agua", "cerveza", "vino", "zumo", "refresco", "coca cola", "cocacola",
        "cola", "aquarius", "fanta", "pepsi", "tonica", "gaseosa", "cafe", "te",
        "infusion", "sidra", "champan", "bifrutas", "isotonic",
    ],
    "carnicos": [
        "pollo", "ternera", "cerdo", "jamon", "chorizo", "salchicha", "bacon",
        "carne", "filete", "hamburguesa", "pavo", "lomo", "costilla", "embutido",
        "salchichon", "morcilla", "albondiga",
    ],
    "pescado": [
        "pescado", "merluza", "salmon", "atun", "gamba", "calamar", "mejillon",
        "bacalao", "sardina", "boqueron", "lubina", "dorada",
    ],
    "huerto": [
        "tomate", "lechuga", "cebolla", "patata", "zanahoria", "pimiento", "ajo",
        "calabacin", "berenjena", "pepino", "brocoli", "coliflor", "espinaca",
        "acelga", "puerro", "champinon", "seta", "tomate cherry", "aguacate",
    ],
    "fruta": [
        "manzana", "platano", "naranja", "pera", "uva", "fresa", "limon", "melon",
        "sandia", "kiwi", "melocoton", "cereza", "mandarina", "pina",
    ],
    "horneados": [
        "pan", "panecillo", "baguette", "bollo", "croissant", "magdalena",
        "galleta", "roscon", "napolitana", "empanada", "tarta", "pastel",
        "bizcocho", "tostada",
    ],
    "despensa": [
        "arroz", "pasta", "espagueti", "macarron", "fideo", "aceite", "sal",
        "azucar", "harina", "lenteja", "garbanzo", "alubia", "conserva",
        "legumbre", "cereal", "avena", "vinagre", "tomate frito",
    ],
    "congelados": [
        "congelado", "helado", "pizza", "nugget", "croqueta", "palito",
    ],
    "snacks": [
        "patatas fritas", "picos", "fruto seco", "chocolate", "chuche",
        "gominola", "palomita", "aperitivo", "oliva",
    ],
    "higiene": [
        "gel", "champu", "jabon", "dentifrico", "pasta de dientes", "cepillo",
        "papel higienico", "detergente", "suavizante", "lejia", "fregasuelos",
        "limpiador", "limpieza", "compresa", "panal", "desodorante", "toallita",
        "maquinilla", "esponja dental",
    ],
    "hogar": [
        "bombilla", "papel cocina", "servilleta", "bolsa basura", "pila", "algodon",
        "cerilla", "vela", "esponja", "bayeta", "friegasuelos", "mantel",
    ],
    "farmacia": [
        "paracetamol", "ibuprofeno", "venda", "tiritas", "crema", "protector solar",
        "vitamina", "suero",
    ],
    "mascotas": [
        "pienso", "arena gato", "comida perro", "gato", "perro",
    ],
}


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _norm(text: str) -> str:
    """Minúsculas, sin acentos, espacios colapsados, solo letras/números/espacios."""
    s = _strip_accents(str(text or "").lower())
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return " ".join(s.split())


def _product_keys(name: str) -> set[str]:
    """Variantes simples singular/plural de un nombre normalizado."""
    base = _norm(name)
    if not base:
        return set()
    variants = {base}
    toks = base.split()
    last = toks[-1]
    forms = {last}
    if len(last) > 3 and last.endswith("s"):
        forms.add(last[:-1])
    if len(last) > 4 and last.endswith("es"):
        forms.add(last[:-2])
    for form in forms:
        variants.add(" ".join(toks[:-1] + [form]))
    return variants


# Jerarquía de categorías (T31): madre → subcategorías. El detalle fino sigue
# siendo la subcategoría que devuelve `categorize()`; objetivos/informes/alertas
# agregan a nivel de madre. Sobrescribible en settings `category_tree`.
CATEGORY_TREE: dict[str, list[str]] = {
    "alimentacion": [
        "alimentacion", "lacteos", "bebida", "bebidas", "carnicos", "carnico",
        "pescado", "huerto", "fruta", "horneados", "despensa", "congelados",
        "snacks",
    ],
    "higiene": ["higiene", "farmacia", "drogueria"],
    "hogar": ["hogar", "mascotas"],
    "otro": ["otro", "ocio", "general"],
}
CATEGORY_TREE_SETTING = "category_tree"


def _norm_cat(value) -> str:
    return _norm(str(value or ""))


def category_tree(conn: sqlite3.Connection | None = None) -> dict[str, list[str]]:
    """Árbol madre→subcategorías activo (setting `category_tree` o base)."""
    data = _setting_json(conn, CATEGORY_TREE_SETTING) if conn is not None else None
    if isinstance(data, dict) and data:
        tree: dict[str, list[str]] = {}
        for mother, children in data.items():
            m = _norm_cat(mother)
            if not m:
                continue
            if isinstance(children, str):
                children = [children]
            if not isinstance(children, list):
                continue
            kids: list[str] = [m]
            for child in children:
                k = _norm_cat(child)
                if k and k not in kids:
                    kids.append(k)
            tree[m] = kids
        if tree:
            return tree
    out: dict[str, list[str]] = {}
    for mother, kids in CATEGORY_TREE.items():
        m = _norm_cat(mother)
        vals = [m]
        for child in kids:
            k = _norm_cat(child)
            if k and k not in vals:
                vals.append(k)
        out[m] = vals
    return out


def parent_of(category: str | None,
              conn: sqlite3.Connection | None = None) -> str | None:
    """Categoría madre de `category` (None → None; desconocida → ella misma)."""
    cat = _norm_cat(category)
    if not cat:
        return None
    tree = category_tree(conn)
    if cat in tree:
        return cat
    for mother, children in tree.items():
        if cat in children:
            return mother
    return cat


def children_of(category: str | None,
                conn: sqlite3.Connection | None = None) -> set[str]:
    """Subcategorías (incluida la madre) que pertenecen a la madre de `category`."""
    cat = _norm_cat(category)
    if not cat:
        return set()
    tree = category_tree(conn)
    mother = parent_of(cat, conn)
    assert mother is not None
    return set(tree.get(mother, [mother]))


def normalize_product(name: str) -> str:
    """Clave canónica de producto: minúsculas, sin acentos, plural simple fuera."""
    base = _norm(name)
    if not base:
        return ""
    toks = base.split()
    last = toks[-1]
    if len(last) > 3 and last.endswith("s"):
        last = last[:-1]
    return " ".join(toks[:-1] + [last])


def _tokens(text: str) -> list[str]:
    """Tokens normalizados (minúsculas, sin acentos, sin puntuación)."""
    return _norm(text).split()


def _token_eq(a: str, b: str) -> bool:
    """Igualdad de token con singular/plural simple (yogures == yogur, patatas == patata)."""
    return a == b or bool(_product_keys(a) & _product_keys(b))


def _contains_phrase(tokens: list[str], phrase_tokens: list[str]) -> bool:
    if not phrase_tokens or len(phrase_tokens) > len(tokens):
        return False
    n = len(phrase_tokens)
    for i in range(len(tokens) - n + 1):
        if all(_token_eq(tokens[i + j], phrase_tokens[j]) for j in range(n)):
            return True
    return False


def _setting_json(conn: sqlite3.Connection, key: str):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row[0])
    except (TypeError, json.JSONDecodeError):
        return None


def keyword_rules(conn: sqlite3.Connection | None) -> dict[str, list[str]]:
    """Reglas por palabra activas: setting `category_rules` o BASE_RULES."""
    if conn is not None:
        override = _setting_json(conn, RULES_SETTING)
        if isinstance(override, dict) and override:
            clean: dict[str, list[str]] = {}
            for cat, kws in override.items():
                if not isinstance(cat, str) or not cat.strip():
                    continue
                if isinstance(kws, str):
                    kws = [kws]
                if isinstance(kws, list):
                    words = [clean_name(str(w)).lower() for w in kws if str(w).strip()]
                    if words:
                        clean[clean_name(cat).lower()] = words
            if clean:
                return clean
    return {cat: list(words) for cat, words in BASE_RULES.items()}


def explicit_product_rules(conn: sqlite3.Connection | None) -> dict[str, str]:
    data = _setting_json(conn, PRODUCTS_SETTING) if conn is not None else None
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    for prod, cat in data.items():
        p = normalize_product(str(prod))
        c = clean_name(str(cat)).lower()
        if p and c:
            out[p] = c
    return out


def _match_explicit(conn: sqlite3.Connection, names: list[str]) -> str | None:
    rules = explicit_product_rules(conn)
    if not rules:
        return None
    for name in names:
        keys = _product_keys(name)
        for rkey, cat in rules.items():
            if rkey in keys or (_product_keys(rkey) & keys):
                return cat
    return None


def _match_keywords(conn: sqlite3.Connection, text: str) -> str | None:
    """Gana la frase más larga (p. ej. «patatas fritas» > «patata»)."""
    toks = _tokens(text)
    if not toks:
        return None
    best_cat = None
    best_len = 0
    for cat, keywords in keyword_rules(conn).items():
        for kw in keywords:
            kw_toks = _tokens(kw)
            if kw_toks and _contains_phrase(toks, kw_toks) and len(kw_toks) > best_len:
                best_cat = cat
                best_len = len(kw_toks)
    return best_cat


def _memory_rows(conn: sqlite3.Connection) -> list[dict]:
    return rows(conn.execute(
        "SELECT description, category, created_at, id FROM expenses "
        "WHERE status = 'active' AND description IS NOT NULL "
        "AND TRIM(description) <> '' ORDER BY created_at ASC, id ASC"))


def learned_memory(conn: sqlite3.Connection) -> list[dict]:
    """Memoria agregada producto→categoría (última categoría + nº de usos)."""
    agg: dict[str, dict] = {}
    for row in _memory_rows(conn):
        desc = clean_name(row["description"] or "")
        cat = clean_name(row["category"] or "").lower()
        if not desc or not cat:
            continue
        key = normalize_product(desc)
        if not key:
            continue
        entry = agg.get(key)
        if entry is None:
            entry = {"product": key, "category": cat, "uses": 0,
                     "last_used": row["created_at"], "_order": row["id"],
                     "categories": {}}
            agg[key] = entry
        entry["uses"] += 1
        entry["category"] = cat  # último uso (orden ascendente)
        entry["last_used"] = row["created_at"]
        entry["_order"] = row["id"]
    out = []
    for entry in agg.values():
        entry.pop("_order", None)
        entry.pop("categories", None)
        out.append(entry)
    out.sort(key=lambda e: e["product"])
    return out


def _memory_lookup(conn: sqlite3.Connection, names: list[str]) -> str | None:
    # índice variante → (orden, categoría); nos quedamos con el uso más reciente
    index: dict[str, tuple[int, str]] = {}
    for row in _memory_rows(conn):
        desc = clean_name(row["description"] or "")
        cat = clean_name(row["category"] or "").lower()
        if not desc or not cat:
            continue
        order = int(row["id"])
        for key in _product_keys(desc):
            prev = index.get(key)
            if prev is None or order >= prev[0]:
                index[key] = (order, cat)
    best: tuple[int, str] | None = None
    for name in names:
        for key in _product_keys(name):
            hit = index.get(key)
            if hit and (best is None or hit[0] > best[0]):
                best = hit
    return best[1] if best else None


def categorize(description: str | None = None, products=None, store: str | None = None,
               db: sqlite3.Connection | None = None, on: str | None = None) -> tuple[str, str]:
    """Devuelve ``(categoria, source)``; ver docstring del módulo."""
    names: list[str] = []
    if description and str(description).strip():
        names.append(str(description))
    if products:
        if isinstance(products, str):
            if products.strip():
                names.append(products)
        else:
            names.extend(str(p) for p in products if str(p).strip())
    text = " ".join(names)
    if not text.strip():
        return DEFAULT_CATEGORY, "default"
    # a) reglas explícitas de producto (usuario) y reglas por palabra
    if db is not None:
        explicit = _match_explicit(db, names)
        if explicit:
            return explicit, "rules"
    kw_cat = _match_keywords(db, text)
    if kw_cat:
        return kw_cat, "rules"
    # b) memoria de último uso
    if db is not None:
        learned = _memory_lookup(db, names)
        if learned:
            return learned, "learned"
    # c) fallback
    return DEFAULT_CATEGORY, "default"


def set_product_rule(conn: sqlite3.Connection, product: str, category: str) -> dict:
    """Crea/actualiza una regla explícita producto → categoría (editable)."""
    clean_prod = clean_name(product)
    clean_cat = clean_name(category).lower()
    if not clean_prod:
        raise ValueError("El producto no puede estar vacío")
    if not clean_cat:
        raise ValueError("La categoría no puede estar vacía")
    key = normalize_product(clean_prod)
    rules = explicit_product_rules(conn)
    # si existía una variante equivalente (p. ej. tomates vs tomate), reemplazarla
    for existing in list(rules):
        if existing == key or (_product_keys(existing) & _product_keys(clean_prod)):
            rules.pop(existing, None)
    rules[key] = clean_cat
    with tx(conn):
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (PRODUCTS_SETTING, json.dumps(rules, ensure_ascii=False, sort_keys=True)))
    return {"product": key, "category": clean_cat,
            "explicit_rules": explicit_product_rules(conn)}


def unset_product_rule(conn: sqlite3.Connection, product: str) -> dict:
    """Elimina la regla explícita de un producto (idempotente)."""
    clean_prod = clean_name(product)
    if not clean_prod:
        raise ValueError("El producto no puede estar vacío")
    rules = explicit_product_rules(conn)
    keys = _product_keys(clean_prod)
    removed = []
    for existing in list(rules):
        if existing in keys or (_product_keys(existing) & keys):
            removed.append(existing)
            rules.pop(existing, None)
    with tx(conn):
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (PRODUCTS_SETTING, json.dumps(rules, ensure_ascii=False, sort_keys=True)))
    return {"product": normalize_product(clean_prod), "removed": bool(removed),
            "removed_keys": removed, "explicit_rules": explicit_product_rules(conn)}


def list_categories(conn: sqlite3.Connection) -> dict:
    """Memoria aprendida (producto→categoría con usos) + reglas explícitas."""
    learned = learned_memory(conn)
    for entry in learned:
        entry["parent"] = parent_of(entry["category"], conn)
    return {
        "learned": learned,
        "count": len(learned),
        "explicit_rules": explicit_product_rules(conn),
        "category_tree": category_tree(conn),
        "rules_source": ("settings"
                         if isinstance(_setting_json(conn, RULES_SETTING), dict)
                         and _setting_json(conn, RULES_SETTING) else "base"),
        "default_category": DEFAULT_CATEGORY,
    }
