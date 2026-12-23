"""Tiendas y precios de referencia (`stores`, `prices`)."""
from __future__ import annotations

import math
import sqlite3

from . import actions
from .core import clean_name, money, one, qty, rows, tx

# T34: unidades y factores a unidad canónica (masa→kg, volumen→l, ud).
_UNIT_DEFS: dict[str, tuple[str, str, float]] = {
    "kg": ("kg", "kg", 1.0), "kilo": ("kg", "kg", 1.0),
    "kilos": ("kg", "kg", 1.0), "kgs": ("kg", "kg", 1.0),
    "g": ("g", "kg", 0.001), "gr": ("g", "kg", 0.001),
    "grs": ("g", "kg", 0.001), "gramo": ("g", "kg", 0.001),
    "gramos": ("g", "kg", 0.001),
    "l": ("l", "l", 1.0), "litro": ("l", "l", 1.0),
    "litros": ("l", "l", 1.0), "lt": ("l", "l", 1.0), "lts": ("l", "l", 1.0),
    "ml": ("ml", "l", 0.001), "mililitro": ("ml", "l", 0.001),
    "mililitros": ("ml", "l", 0.001), "mls": ("ml", "l", 0.001),
    "ud": ("ud", "ud", 1.0), "uds": ("ud", "ud", 1.0), "u": ("ud", "ud", 1.0),
    "unidad": ("ud", "ud", 1.0), "unidades": ("ud", "ud", 1.0),
    "pza": ("ud", "ud", 1.0), "pzas": ("ud", "ud", 1.0),
    "pieza": ("ud", "ud", 1.0), "piezas": ("ud", "ud", 1.0),
}


def normalize_unit(unit: str | None) -> tuple[str, str, float]:
    """Normaliza una unidad a (código, canónica, factor). Desconocida → ud (factor 1)."""
    key = clean_name(unit).lower() if unit else ""
    return _UNIT_DEFS.get(key, ("ud", "ud", 1.0))


def canonical_unit(unit: str | None) -> str:
    return normalize_unit(unit)[1]


def compute_unit_price(price: float, unit: str | None = "ud",
                       size: float = 1.0) -> tuple[str, float, float]:
    """Devuelve (unidad normalizada, tamaño válido, €/unidad canónica)."""
    unit_code, _canon, factor = normalize_unit(unit)
    try:
        size_value = float(size)
    except (TypeError, ValueError):
        raise ValueError("El tamaño debe ser un número mayor que 0") from None
    if not math.isfinite(size_value) or size_value <= 0:
        raise ValueError("El tamaño debe ser mayor que 0")
    value = float(price)
    if not math.isfinite(value) or value < 0:
        raise ValueError("El precio no puede ser negativo")
    unit_price = round(value / (size_value * factor), 4)
    return unit_code, size_value, unit_price


def _store_row(conn: sqlite3.Connection, store_id: int) -> dict | None:
    return one(conn.execute(
        "SELECT s.id, s.name, s.notes, s.created_at, "
        "(SELECT COUNT(*) FROM prices p WHERE p.store_id = s.id) AS priced_products "
        "FROM stores s WHERE s.id = ?", (store_id,)))


def get_store(conn: sqlite3.Connection, store_id: int) -> dict | None:
    return _store_row(conn, store_id)


def find_store(conn: sqlite3.Connection, name: str) -> dict | None:
    """Busca tienda por nombre (case-insensitive) o por id numérico."""
    key = clean_name(name)
    if not key:
        return None
    if key.isdigit():
        found = _store_row(conn, int(key))
        if found:
            return found
    r = one(conn.execute(
        "SELECT s.id, s.name, s.notes, s.created_at, "
        "(SELECT COUNT(*) FROM prices p WHERE p.store_id = s.id) AS priced_products "
        "FROM stores s WHERE s.name = ? COLLATE NOCASE", (key,)))
    return r


def list_stores(conn: sqlite3.Connection) -> list[dict]:
    return rows(conn.execute(
        "SELECT s.id, s.name, s.notes, s.created_at, "
        "(SELECT COUNT(*) FROM prices p WHERE p.store_id = s.id) AS priced_products "
        "FROM stores s ORDER BY s.name COLLATE NOCASE"))


def create_store(conn: sqlite3.Connection, name: str, notes: str = "") -> dict:
    """Crea la tienda si no existe (idempotente por nombre, case-insensitive)."""
    key = clean_name(name)
    if not key:
        raise ValueError("El nombre de la tienda no puede estar vacío")
    existing = find_store(conn, key)
    if existing:
        if notes and not existing["notes"]:
            with tx(conn):
                conn.execute("UPDATE stores SET notes = ? WHERE id = ?",
                             (clean_name(notes), existing["id"]))
            return find_store(conn, key) or existing
        return existing
    with tx(conn):
        cur = conn.execute("INSERT INTO stores(name, notes) VALUES (?, ?)",
                           (key, clean_name(notes) if notes else ""))
        store_id = cur.lastrowid
    return get_store(conn, int(store_id))  # type: ignore[arg-type]


def update_store(conn: sqlite3.Connection, name: str,
                 new_name: str | None = None, notes: str | None = None) -> dict | None:
    store = find_store(conn, name)
    if not store:
        return None
    fields: list[str] = []
    args: list[object] = []
    if new_name is not None:
        new_clean = clean_name(new_name)
        if not new_clean:
            raise ValueError("El nombre de la tienda no puede estar vacío")
        other = find_store(conn, new_clean)
        if other and other["id"] != store["id"]:
            raise ValueError(f"Ya existe una tienda llamada '{other['name']}'")
        fields.append("name = ?")
        args.append(new_clean)
    if notes is not None:
        fields.append("notes = ?")
        args.append(clean_name(notes))
    if not fields:
        return store
    with tx(conn):
        conn.execute(f"UPDATE stores SET {', '.join(fields)} WHERE id = ?",
                     (*args, store["id"]))
    return get_store(conn, store["id"])


def remove_store(conn: sqlite3.Connection, name: str) -> bool:
    """Elimina una tienda (cascade precios/historial) guardando snapshot para undo."""
    store = find_store(conn, name)
    if not store:
        return False
    prices = rows(conn.execute(
        "SELECT product, price, unit, size, unit_price, updated_at FROM prices "
        "WHERE store_id = ?", (store["id"],)))
    history = rows(conn.execute(
        "SELECT product, price, unit, size, unit_price, at FROM price_history "
        "WHERE store_id = ? ORDER BY id", (store["id"],)))
    with tx(conn):
        cur = conn.execute("DELETE FROM stores WHERE id = ?", (store["id"],))
        actions.record(conn, "store_remove", {
            "store": store, "prices": prices, "price_history": history})
    return cur.rowcount > 0


def undo_remove_store(conn: sqlite3.Connection, name: str) -> dict:
    """Restaura la última tienda eliminada que coincida con `name` (nombre o id)."""
    key = clean_name(name).casefold()

    def match(payload: dict) -> bool:
        st = payload.get("store") or {}
        return (str(st.get("name", "")).casefold() == key
                or str(st.get("id", "")) == key)

    log = actions.latest(conn, "store_remove", match=match)
    if not log:
        raise ValueError(f"No hay ninguna tienda eliminada que deshacer: {name}")
    payload = log["payload"]
    st = payload.get("store") or {}
    existing = find_store(conn, st.get("name", ""))
    if existing:
        raise ValueError(f"Ya existe una tienda llamada '{existing['name']}'")
    with tx(conn):
        sid = st.get("id")
        id_free = (sid is not None and not conn.execute(
            "SELECT 1 FROM stores WHERE id = ?", (sid,)).fetchone())
        if id_free:
            conn.execute(
                "INSERT INTO stores(id, name, notes, created_at) VALUES (?, ?, ?, ?)",
                (sid, st["name"], st.get("notes", "") or "", st.get("created_at")))
            new_store_id = int(sid)
        else:
            cur = conn.execute(
                "INSERT INTO stores(name, notes, created_at) VALUES (?, ?, ?)",
                (st["name"], st.get("notes", "") or "", st.get("created_at")))
            new_store_id = int(cur.lastrowid)
        for pr in payload.get("prices") or []:
            conn.execute(
                "INSERT INTO prices(store_id, product, price, unit, size, unit_price, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (new_store_id, pr["product"], pr["price"], pr.get("unit", "ud"),
                 pr.get("size", 1), pr.get("unit_price", pr["price"]),
                 pr.get("updated_at")))
        for h in payload.get("price_history") or []:
            conn.execute(
                "INSERT INTO price_history(store_id, product, price, unit, size, unit_price, at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (new_store_id, h["product"], h["price"], h.get("unit", "ud"),
                 h.get("size", 1), h.get("unit_price", h["price"]), h.get("at")))
        actions.mark_undone(conn, log["id"])
        undo_id = actions.record(conn, "store_remove_undo", {
            "action_id": log["id"], "store_id": new_store_id,
            "store_name": st["name"],
            "prices_restored": len(payload.get("prices") or []),
            "price_history_restored": len(payload.get("price_history") or [])})
    restored = get_store(conn, new_store_id)
    return {"undone": True, "action_id": log["id"], "store": restored,
            "prices_restored": len(payload.get("prices") or []),
            "price_history_restored": len(payload.get("price_history") or []),
            "action_log_id": undo_id}


WATCH_OPERATORS = ("lt", "gt")


def _watch_dict(conn: sqlite3.Connection, row: dict) -> dict:
    """Watch público + estado: triggered, último precio y tienda."""
    last_price = row.get("last_price")
    last_store = row.get("last_store")
    if row.get("last_triggered_at") is None:
        # Sin disparo: mostramos el último precio conocido del producto/tienda
        sql = ("SELECT s.name AS store, p.price FROM prices p "
               "JOIN stores s ON s.id = p.store_id "
               "WHERE p.product = ? COLLATE NOCASE")
        args: list[object] = [row["product"]]
        if row.get("store"):
            sql += " AND s.name = ? COLLATE NOCASE"
            args.append(clean_name(row["store"]))
        sql += " ORDER BY p.updated_at DESC, p.store_id ASC LIMIT 1"
        cur = one(conn.execute(sql, tuple(args)))
        if cur:
            last_price = cur["price"]
            last_store = cur["store"]
    return {
        "id": row["id"],
        "product": row["product"],
        "store": row.get("store"),
        "operator": row["operator"],
        "threshold": money(row["threshold"]),
        "active": bool(row["active"]),
        "created_at": row.get("created_at"),
        "last_triggered_at": row.get("last_triggered_at"),
        "triggered": row.get("last_triggered_at") is not None,
        "last_price": money(last_price) if last_price is not None else None,
        "last_store": last_store,
    }


def watch_add(conn: sqlite3.Connection, product: str, operator: str,
              threshold: float, store: str | None = None) -> dict:
    """Crea/actualiza un watch de precio (`--lt`/`--gt`; store opcional)."""
    name = clean_name(product)
    if not name:
        raise ValueError("El nombre del producto no puede estar vacío")
    op = str(operator or "").strip().lower()
    if op in ("<", "lt"):
        op = "lt"
    elif op in (">", "gt"):
        op = "gt"
    if op not in WATCH_OPERATORS:
        raise ValueError("El operador debe ser 'lt' (<) o 'gt' (>)")
    try:
        th = float(threshold)
    except (TypeError, ValueError):
        raise ValueError("El umbral debe ser un número >= 0") from None
    if not math.isfinite(th) or th < 0:
        raise ValueError("El umbral debe ser un número >= 0")
    th = money(th)
    store_scope = None
    if store is not None and clean_name(store):
        existing = find_store(conn, store)
        store_scope = existing["name"] if existing else clean_name(store)
    with tx(conn):
        cur = one(conn.execute(
            "SELECT id FROM price_watches WHERE product = ? COLLATE NOCASE "
            "AND COALESCE(store, '') = COALESCE(?, '') COLLATE NOCASE",
            (name, store_scope)))
        if cur:
            conn.execute(
                "UPDATE price_watches SET operator = ?, threshold = ?, active = 1, "
                "last_triggered_at = NULL, last_price = NULL, last_store = NULL "
                "WHERE id = ?", (op, th, cur["id"]))
            wid = cur["id"]
        else:
            ins = conn.execute(
                "INSERT INTO price_watches(product, store, operator, threshold) "
                "VALUES (?, ?, ?, ?)", (name, store_scope, op, th))
            wid = ins.lastrowid
    row = one(conn.execute("SELECT * FROM price_watches WHERE id = ?", (wid,)))
    assert row is not None
    return _watch_dict(conn, row)


def watch_list(conn: sqlite3.Connection, include_inactive: bool = False) -> list[dict]:
    sql = "SELECT * FROM price_watches"
    if not include_inactive:
        sql += " WHERE active = 1"
    sql += " ORDER BY id"
    return [_watch_dict(conn, r) for r in rows(conn.execute(sql))]


def watch_remove(conn: sqlite3.Connection, product: str,
                 store: str | None = None) -> dict:
    """Elimina el/los watch(s) del producto (opcionalmente de una tienda)."""
    name = clean_name(product)
    if not name:
        raise ValueError("El nombre del producto no puede estar vacío")
    args: list[object] = [name]
    sql = "DELETE FROM price_watches WHERE product = ? COLLATE NOCASE"
    if store is not None and clean_name(store):
        sql += " AND COALESCE(store, '') = ? COLLATE NOCASE"
        args.append(clean_name(store))
    with tx(conn):
        cur = conn.execute(sql, tuple(args))
    if cur.rowcount == 0:
        raise ValueError(f"No hay watch de precio para: {name}"
                         + (f" ({store})" if store else ""))
    return {"removed": int(cur.rowcount), "product": name,
            "store": clean_name(store) if store else None}


def _trigger_price_watches(conn: sqlite3.Connection, product_name: str,
                           store_name: str, price: float, unit_code: str,
                           unit_price: float) -> list[dict]:
    """Evalúa watches activos al actualizar un precio (dentro de la tx)."""
    out: list[dict] = []
    watches = rows(conn.execute(
        "SELECT * FROM price_watches WHERE active = 1 AND product = ? COLLATE NOCASE "
        "ORDER BY id", (product_name,)))
    for w in watches:
        scope = clean_name(w.get("store") or "").casefold()
        if scope and scope != store_name.casefold():
            continue
        th = float(w["threshold"])
        hit = (price < th) if w["operator"] == "lt" else (price > th)
        if not hit:
            continue
        conn.execute(
            "UPDATE price_watches SET last_triggered_at = datetime('now', 'localtime'), "
            "last_price = ?, last_store = ? WHERE id = ?",
            (price, store_name, w["id"]))
        op_txt = "<" if w["operator"] == "lt" else ">"
        message = (f"{product_name} en {store_name}: {price:.2f} € "
                   f"({op_txt} {th:.2f} €)")
        payload = {
            "watch_id": w["id"], "product": product_name, "store": store_name,
            "price": money(price), "unit": unit_code,
            "unit_price": round(float(unit_price), 4), "operator": w["operator"],
            "threshold": th, "watch_store": w.get("store"),
            "severity": "info", "reversible": False, "message": message,
        }
        log_id = actions.record(conn, "price_alert", payload)
        out.append({"watch_id": w["id"], "product": product_name,
                    "store": store_name, "price": money(price),
                    "operator": w["operator"], "threshold": th,
                    "action_log_id": log_id, "message": message})
    return out


def best_value(conn: sqlite3.Connection, product: str | None = None) -> dict:
    """Ranking de mejor valor cross-store por unidad canónica (T49).

    Normaliza por unidad (kg/l/ud vía `unit_price`); si una fila no tiene
    unidad reconocible se compara su precio directo y se avisa
    (`unit_missing`). Para un producto con varias unidades canónicas no
    compara entre sí (`unit_mismatch: true`, grupos por unidad, best del grupo
    con más ofertas).
    """
    prods = rows(conn.execute(
        "SELECT p.store_id, s.name AS store, p.product, p.price, p.unit, p.size, "
        "p.unit_price, p.updated_at FROM prices p "
        "JOIN stores s ON s.id = p.store_id "
        "ORDER BY p.product COLLATE NOCASE, p.store_id"))
    if product is not None:
        key = clean_name(product).casefold()
        if not key:
            raise ValueError("El nombre del producto no puede estar vacío")
        prods = [r for r in prods if str(r["product"]).casefold() == key]
        if not prods:
            raise ValueError(f"No hay precios para: {product}")
    grouped: dict[str, list[dict]] = {}
    display: dict[str, str] = {}
    for r in prods:
        pkey = str(r["product"]).casefold()
        display.setdefault(pkey, r["product"])
        grouped.setdefault(pkey, []).append(r)
    results: list[dict] = []

    def _entry(pkey: str) -> dict:
        warnings: list[str] = []
        by_unit: dict[str, list[dict]] = {}
        updated_max = ""
        for r in grouped[pkey]:
            raw_unit = r.get("unit")
            raw_txt = str(raw_unit).strip().lower() if raw_unit is not None else ""
            missing_unit = (not raw_txt) or (raw_txt not in _UNIT_DEFS)
            if missing_unit:
                # Sin unidad reconocible: comparación directa por precio + aviso
                price_per_unit = money(r["price"])
                canon = "ud"
                by_unit.setdefault("ud", []).append({
                    "store": r["store"], "store_id": r["store_id"],
                    "price": money(r["price"]), "size": float(r["size"] or 1),
                    "unit_raw": None, "unit": canon,
                    "price_per_unit": price_per_unit,
                    "updated_at": r["updated_at"], "unit_missing": True})
                msg = (f"unit_missing: {r['store']} ({r['product']}) sin unidad "
                       "reconocible; se compara precio directo")
                if msg not in warnings:
                    warnings.append(msg)
            else:
                unit_code, canon, factor = normalize_unit(raw_txt)
                up = r.get("unit_price")
                if up is None:
                    up = compute_unit_price(r["price"], unit_code, r["size"] or 1)[2]
                price_per_unit = round(float(up), 4)
                by_unit.setdefault(canon, []).append({
                    "store": r["store"], "store_id": r["store_id"],
                    "price": money(r["price"]), "size": float(r["size"] or 1),
                    "unit_raw": unit_code, "unit": canon,
                    "price_per_unit": price_per_unit,
                    "updated_at": r["updated_at"], "unit_missing": False})
            if r.get("updated_at") and str(r["updated_at"]) > updated_max:
                updated_max = str(r["updated_at"])

        def _rank(offers: list[dict]) -> dict:
            ordered = sorted(offers, key=lambda x: (
                float(x["price_per_unit"]), float(x["price"]), int(x["store_id"])))
            best = ordered[0]
            runner = ordered[1] if len(ordered) > 1 else None

            def _obj(x: dict) -> dict:
                return {"store": x["store"], "unit": x["unit"],
                        "price_per_unit": x["price_per_unit"],
                        "price": x["price"], "size": x["size"]}

            spread = None
            if runner is not None and float(best["price_per_unit"]) > 0:
                spread = round(
                    (float(runner["price_per_unit"]) - float(best["price_per_unit"]))
                    / float(best["price_per_unit"]) * 100.0, 2)
            return {"best": _obj(best),
                    "runner_up": _obj(runner) if runner else None,
                    "spread_pct": spread, "prices": ordered}

        unit_order = sorted(by_unit, key=lambda u: (
            -len(by_unit[u]), {"kg": 0, "l": 1, "ud": 2}.get(u, 9), u))
        multi = len(by_unit) > 1
        if multi:
            warnings.append(
                f"unit_mismatch: '{display[pkey]}' tiene precios en unidades "
                f"distintas ({', '.join(sorted(by_unit))}); no se comparan entre sí")
        primary = unit_order[0]
        ranked_primary = _rank(by_unit[primary])
        groups_out = []
        if multi:
            for u in unit_order:
                rk = _rank(by_unit[u])
                groups_out.append({
                    "unit": u, "count": len(by_unit[u]),
                    "best": rk["best"], "runner_up": rk["runner_up"],
                    "spread_pct": rk["spread_pct"]})
        as_of = updated_max.replace(" ", "T") if updated_max else None
        entry = {
            "product": display[pkey],
            "best": ranked_primary["best"],
            "runner_up": ranked_primary["runner_up"],
            "spread_pct": ranked_primary["spread_pct"],
            "unit": primary,
            "as_of": as_of,
            "unit_mismatch": multi,
            "warnings": warnings,
            "offers_count": len(grouped[pkey]),
        }
        if multi:
            entry["groups"] = groups_out
        return entry

    for pkey in sorted(grouped, key=lambda k: display[k].casefold()):
        results.append(_entry(pkey))
    if product is not None:
        return results[0]
    as_of = max((e["as_of"] for e in results if e.get("as_of")), default=None)
    return {"products": results, "count": len(results), "as_of": as_of}


def format_best_value_table(result: dict) -> str:
    """Tabla legible por defecto para `price compare --best-value`."""
    entries = result.get("products") if "products" in result else [result]
    lines = ["Mejor valor por unidad (cross-store) · as_of "
             f"{result.get('as_of') or 's/d'}"]
    lines.append(f"{'producto':<16} {'unidad':<6} {'mejor':<26} "
                 f"{'runner-up':<26} spread")
    for e in entries:
        best = e.get("best")
        run = e.get("runner_up")
        def _fmt(x):
            if not x:
                return "—"
            return (f"{x['store']} {float(x['price_per_unit']):.2f} €/"
                    f"{x['unit']}")
        spread = e.get("spread_pct")
        spread_txt = f"+{spread:.2f}%" if isinstance(spread, (int, float)) else "—"
        unit = e.get("unit") or "—"
        if e.get("unit_mismatch"):
            unit += "*"
        lines.append(f"{str(e.get('product')):<16} {unit:<6} {_fmt(best):<26} "
                     f"{_fmt(run):<26} {spread_txt}")
        for w in e.get("warnings") or []:
            lines.append(f"  ! {w}")
    return "\n".join(lines)


def set_price(conn: sqlite3.Connection, store_name: str, product: str,
              price: float, unit: str = "ud", size: float = 1.0) -> dict:
    """Fija el precio de un formato: `price` total del envase de `size`×`unit`.

    Guarda también `unit_price` = price/(size×factor) en unidad canónica
    (kg/l/ud). Unidad desconocida → ud sin inventar factor.
    """
    product_name = clean_name(product)
    if not product_name:
        raise ValueError("El nombre del producto no puede estar vacío")
    value = money(price) if float(price) >= 0 else float(price)
    unit_code, size_value, unit_price = compute_unit_price(value, unit, size)
    store = create_store(conn, store_name)
    with tx(conn):
        conn.execute(
            "INSERT INTO prices(store_id, product, price, unit, size, unit_price, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, datetime('now', 'localtime')) "
            "ON CONFLICT(store_id, product) DO UPDATE SET "
            "price = excluded.price, unit = excluded.unit, size = excluded.size, "
            "unit_price = excluded.unit_price, updated_at = excluded.updated_at",
            (store["id"], product_name, value, unit_code, size_value, unit_price))
        # F4: cada actualización deja huella (precio bruto + unitario)
        conn.execute(
            "INSERT INTO price_history(store_id, product, price, unit, size, unit_price, at) "
            "VALUES (?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))",
            (store["id"], product_name, value, unit_code, size_value, unit_price))
        # T49: evaluar watches de precio (dispara action_log price_alert)
        _trigger_price_watches(conn, product_name, store["name"], value,
                               unit_code, unit_price)
    return {"store": store["name"], "product": product_name, "price": value,
            "unit": unit_code, "size": size_value, "unit_price": unit_price}


def get_price(conn: sqlite3.Connection, store_name: str, product: str) -> dict | None:
    store = find_store(conn, store_name)
    if not store:
        return None
    r = one(conn.execute(
        "SELECT p.store_id, s.name AS store, p.product, p.price, p.unit, p.size, p.unit_price, p.updated_at "
        "FROM prices p JOIN stores s ON s.id = p.store_id "
        "WHERE p.store_id = ? AND p.product = ? COLLATE NOCASE",
        (store["id"], clean_name(product))))
    if r:
        _decorate_price(r)
    return r


def list_prices(conn: sqlite3.Connection, product: str | None = None) -> list[dict]:
    cols = ("p.store_id, s.name AS store, p.product, p.price, p.unit, p.size, p.unit_price, p.updated_at ")
    if product:
        cur = conn.execute(
            f"SELECT {cols} FROM prices p JOIN stores s ON s.id = p.store_id "
            "WHERE p.product = ? COLLATE NOCASE ORDER BY p.price ASC, s.name COLLATE NOCASE",
            (clean_name(product),))
    else:
        cur = conn.execute(
            f"SELECT {cols} FROM prices p JOIN stores s ON s.id = p.store_id "
            "ORDER BY p.product COLLATE NOCASE, p.price ASC, s.name COLLATE NOCASE")
    out = rows(cur)
    for r in out:
        _decorate_price(r)
    return out


def _decorate_price(r: dict) -> dict:
    r["price"] = money(r["price"])
    r["unit"] = normalize_unit(r.get("unit"))[0]
    r["size"] = float(r.get("size") or 1)
    up = r.get("unit_price")
    if up is None:
        up = compute_unit_price(r["price"], r["unit"], r["size"])[2]
    r["unit_price"] = round(float(up), 4)
    return r


def best_prices(conn: sqlite3.Connection, product: str, limit: int = 3) -> list[dict]:
    """Mejores precios conocidos de un producto, ordenados por precio."""
    return list_prices(conn, product)[:max(1, int(limit))]


def price_history(conn: sqlite3.Connection, product: str, limit: int = 10,
                  store: str | None = None) -> dict:
    """Historial de precios de un producto (últimos N, más reciente primero).

    Cada entrada guarda el precio bruto (`price`) y el unitario (`unit_price`,
    €/kg, €/l o €/ud) con `unit`/`size`; Δ € y Δ % se calculan sobre el precio
    bruto frente a la entrada anterior de la misma tienda (F4, ``null`` en la
    primera entrada de cada tienda).
    """
    product_name = clean_name(product)
    if not product_name:
        raise ValueError("El nombre del producto no puede estar vacío")
    store_filter = clean_name(store) if store else None
    rows_all = rows(conn.execute(
        "SELECT h.id, h.store_id, s.name AS store, h.product, h.price, "
        "h.unit, h.size, h.unit_price, h.at "
        "FROM price_history h JOIN stores s ON s.id = h.store_id "
        "WHERE h.product = ? COLLATE NOCASE ORDER BY h.id ASC",
        (product_name,)))
    if store_filter:
        key = store_filter.casefold()
        rows_all = [r for r in rows_all if str(r["store"]).casefold() == key]
    last_by_store: dict[int, float] = {}
    enriched: list[dict] = []
    for r in rows_all:
        price = money(r["price"])
        unit_code = normalize_unit(r.get("unit"))[0]
        size_value = float(r.get("size") or 1)
        up = r.get("unit_price")
        unit_price = round(float(up), 4) if up is not None else compute_unit_price(
            price, unit_code, size_value)[2]
        prev = last_by_store.get(r["store_id"])
        delta = money(price - prev) if prev is not None else None
        delta_pct = (round((price - prev) / prev * 100.0, 2)
                     if prev is not None and prev > 0 else None)
        enriched.append({
            "id": r["id"], "store": r["store"], "product": r["product"],
            "price": price, "unit": unit_code, "size": size_value,
            "unit_price": unit_price, "canonical_unit": canonical_unit(unit_code),
            "at": r["at"], "previous_price": money(prev) if prev is not None else None,
            "delta": delta, "delta_pct": delta_pct,
        })
        last_by_store[r["store_id"]] = price
    limited = enriched[-max(1, int(limit)):] if limit else enriched
    history = list(reversed(limited))  # más reciente primero
    return {"product": product_name, "store": store_filter,
            "history": history, "count": len(history)}


def price_changes(conn: sqlite3.Connection, min_pct: float = 0.0) -> list[dict]:
    """Último cambio por tienda×producto con |Δ %| >= min_pct.

    Compara en €/unidad canónica (`unit_price`); si la unidad canónica cambia
    entre entradas no compara (evita avisos falsos ud vs kg); el Δ se expone
    sobre el precio unitario y se incluye `unit` canónica.
    """
    rows_all = rows(conn.execute(
        "SELECT h.id, h.store_id, s.name AS store, h.product, h.price, "
        "h.unit, h.size, h.unit_price, h.at "
        "FROM price_history h JOIN stores s ON s.id = h.store_id ORDER BY h.id ASC"))
    prev_by_key: dict[tuple[int, str], tuple[float, str]] = {}
    changes: dict[tuple[int, str], dict] = {}
    for r in rows_all:
        key = (int(r["store_id"]), str(r["product"]).casefold())
        unit_code = normalize_unit(r.get("unit"))[0]
        canon = canonical_unit(unit_code)
        up = r.get("unit_price")
        if up is None:
            up = compute_unit_price(r["price"], unit_code, r.get("size") or 1)[2]
        price = round(float(up), 4)
        prev_entry = prev_by_key.get(key)
        if prev_entry is not None:
            prev, prev_canon = prev_entry
            if prev_canon == canon and prev > 0:
                delta = round(price - prev, 4)
                pct = round(delta / prev * 100.0, 2)
                if abs(pct) >= float(min_pct):
                    changes[key] = {
                        "store_id": int(r["store_id"]), "store": r["store"],
                        "product": r["product"], "previous_price": round(prev, 4),
                        "price": price, "unit": canon, "delta": delta,
                        "change_pct": pct,
                        "direction": "up" if delta > 0 else ("down" if delta < 0 else "same"),
                        "at": r["at"],
                    }
                else:
                    changes.pop(key, None)
            else:
                changes.pop(key, None)
        prev_by_key[key] = (price, canon)
    out = sorted(changes.values(),
                 key=lambda c: (-abs(c["change_pct"]), c["product"].casefold(),
                                str(c["store"]).casefold()))
    return out


def compare_prices(conn: sqlite3.Connection, product: str) -> dict:
    """Compara precios de un producto por €/unidad canónica.

    - Agrupa por unidad canónica (kg/l/ud); solo compara dentro del mismo
      grupo. Si hay más de una unidad canónica devuelve `unit_mismatch: true`
      con aviso y cada grupo por separado, sin comparar entre unidades.
    - Empate de `unit_price`: gana la tienda guardada primero (`store_id`).
    - Cada precio incluye `delta_vs_best` / `delta_pct_vs_best` frente al
      mejor del grupo y, si hay historial F4 (≥2 entradas) en la misma
      unidad canónica, `previous_price`, `previous_unit_price`,
      `delta_vs_previous` y `delta_pct_vs_previous`.
    """
    product_name = clean_name(product)
    if not product_name:
        raise ValueError("El nombre del producto no puede estar vacío")
    items = list_prices(conn, product_name)
    # Historial por tienda y unidad canónica (para delta vs precio anterior F4)
    hist_by: dict[tuple[int, str], list[dict]] = {}
    for r in rows(conn.execute(
            "SELECT h.store_id, h.price, h.unit, h.size, h.unit_price "
            "FROM price_history h WHERE h.product = ? COLLATE NOCASE "
            "ORDER BY h.id ASC", (product_name,))):
        canon = canonical_unit(r.get("unit"))
        up = r.get("unit_price")
        if up is None:
            up = compute_unit_price(r["price"], r.get("unit"), r.get("size") or 1)[2]
        hist_by.setdefault((int(r["store_id"]), canon), []).append({
            "price": money(r["price"]), "unit_price": round(float(up), 4)})
    grouped: dict[str, list[dict]] = {}
    for it in items:
        canon = canonical_unit(it.get("unit"))
        entry = dict(it)
        entry["canonical_unit"] = canon
        grouped.setdefault(canon, []).append(entry)
    groups: list[dict] = []
    for canon in sorted(grouped):
        arr = sorted(grouped[canon],
                     key=lambda x: (float(x["unit_price"]), float(x["price"]),
                                    int(x.get("store_id") or 0),
                                    str(x["store"]).casefold()))
        best_price = float(arr[0]["unit_price"])
        for idx, x in enumerate(arr):
            x["best"] = idx == 0
            delta_best = round(float(x["unit_price"]) - best_price, 4)
            x["delta_vs_best"] = delta_best
            x["delta_pct_vs_best"] = (round(delta_best / best_price * 100.0, 2)
                                      if best_price > 0 else None)
            hist = hist_by.get((int(x.get("store_id") or 0), canon), [])
            x["previous_price"] = None
            x["previous_unit_price"] = None
            x["delta_vs_previous"] = None
            x["delta_pct_vs_previous"] = None
            if len(hist) >= 2:
                prev = hist[-2]
                prev_up = float(prev["unit_price"])
                delta_prev = round(float(x["unit_price"]) - prev_up, 4)
                x["previous_price"] = prev["price"]
                x["previous_unit_price"] = prev_up
                x["delta_vs_previous"] = delta_prev
                x["delta_pct_vs_previous"] = (round(delta_prev / prev_up * 100.0, 2)
                                              if prev_up > 0 else None)
        best_item = arr[0]
        groups.append({
            "canonical_unit": canon, "comparable": True, "count": len(arr),
            "best": {"store": best_item["store"], "product": best_item["product"],
                     "unit_price": best_item["unit_price"],
                     "price": best_item["price"], "unit": best_item["unit"],
                     "size": best_item["size"]},
            "prices": arr,
        })
    mismatch = len(groups) > 1
    warnings: list[str] = []
    if mismatch:
        units = ", ".join(g["canonical_unit"] for g in groups)
        warnings.append(
            f"unit_mismatch: '{product_name}' tiene precios en unidades canónicas "
            f"distintas ({units}); no se comparan entre sí")
    single = groups[0] if len(groups) == 1 else None
    return {"product": product_name, "groups": groups,
            "comparable": single is not None,
            "unit": single["canonical_unit"] if single else None,
            "best": single["best"] if single else None,
            "unit_mismatch": mismatch, "warnings": warnings,
            "count": len(items)}
