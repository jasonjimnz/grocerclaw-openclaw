"""Lista de compra (`cart`). `cart add` acumula cantidades del mismo producto."""
from __future__ import annotations

import sqlite3

from . import actions
from .core import clean_name, money, one, parse_date, qty, rows, tx
from .stores import canonical_unit, compare_prices, create_store, find_store, normalize_unit


def _select(conn: sqlite3.Connection, where: str = "", args: tuple = ()) -> list[dict]:
    return rows(conn.execute(
        "SELECT c.id, c.product, c.quantity, c.unit, c.price, c.store_id, "
        "s.name AS store, c.purpose, c.created_at "
        "FROM cart c LEFT JOIN stores s ON s.id = c.store_id "
        f"{where} ORDER BY c.id", args))


def _decorate(item: dict) -> dict:
    item["quantity"] = qty(item["quantity"])
    item["price"] = money(item["price"]) if item["price"] is not None else None
    item["line_total"] = money((item["price"] or 0) * item["quantity"])
    return item


def list_items(conn: sqlite3.Connection) -> list[dict]:
    return [_decorate(i) for i in _select(conn)]


def cart_total(items: list[dict] | None = None) -> float:
    items = items if items is not None else []
    return money(sum((i.get("line_total") or 0) for i in items))


def get_item(conn: sqlite3.Connection, item_id: int) -> dict | None:
    found = _select(conn, "WHERE c.id = ?", (item_id,))
    return _decorate(found[0]) if found else None


def add_item(conn: sqlite3.Connection, product: str, quantity: float = 1.0,
             unit: str | None = None, price: float | None = None,
             store: str | None = None, purpose: str | None = None) -> dict:
    """Añade (o acumula) un producto a la lista pendiente.

    Si ya existe una línea del mismo producto (case-insensitive) se suma la
    cantidad y se actualizan precio/tienda/propósito con los datos nuevos.
    """
    name = clean_name(product)
    if not name:
        raise ValueError("El nombre del producto no puede estar vacío")
    qty_value = qty(quantity) if quantity is not None else 1.0
    if qty_value <= 0:
        raise ValueError("La cantidad debe ser mayor que 0")
    if price is not None and float(price) < 0:
        raise ValueError("El precio no puede ser negativo")
    store_obj = create_store(conn, store) if store else None
    price_value = money(price) if price is not None else None
    purpose_value = clean_name(purpose) if purpose else None

    existing = one(conn.execute(
        "SELECT id, quantity, unit, price, store_id, purpose FROM cart "
        "WHERE product = ? COLLATE NOCASE", (name,)))
    with tx(conn):
        if existing:
            new_qty = qty(float(existing["quantity"]) + qty_value)
            new_unit = clean_name(unit) if unit else existing["unit"]
            new_price = price_value if price_value is not None else existing["price"]
            new_store = store_obj["id"] if store_obj else existing["store_id"]
            new_purpose = purpose_value if purpose_value else existing["purpose"]
            conn.execute(
                "UPDATE cart SET quantity = ?, unit = ?, price = ?, store_id = ?, purpose = ? "
                "WHERE id = ?",
                (new_qty, new_unit, new_price, new_store, new_purpose, existing["id"]))
            item_id = existing["id"]
        else:
            cur = conn.execute(
                "INSERT INTO cart(product, quantity, unit, price, store_id, purpose) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (name, qty_value, clean_name(unit) if unit else "ud", price_value,
                 store_obj["id"] if store_obj else None, purpose_value))
            item_id = cur.lastrowid
    item = get_item(conn, int(item_id))  # type: ignore[arg-type]
    assert item is not None
    return item


def clear(conn: sqlite3.Connection) -> int:
    """Vacía la lista guardando antes un snapshot en action_log (undo)."""
    snapshot = rows(conn.execute(
        "SELECT product, quantity, unit, price, store_id, purpose, created_at "
        "FROM cart ORDER BY id"))
    with tx(conn):
        cur = conn.execute("DELETE FROM cart")
        if cur.rowcount > 0:
            actions.record(conn, "cart_clear", {
                "count": cur.rowcount, "items": snapshot})
    return cur.rowcount


def undo_last_clear(conn: sqlite3.Connection) -> dict:
    """Restaura la última lista vaciada con `cart clear`."""
    log = actions.latest(conn, "cart_clear")
    if not log:
        raise ValueError("No hay ninguna lista vaciada que deshacer")
    items = log["payload"].get("items") or []
    with tx(conn):
        for it in items:
            conn.execute(
                "INSERT INTO cart(product, quantity, unit, price, store_id, purpose, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (it["product"], it["quantity"], it["unit"], it["price"],
                 it["store_id"], it["purpose"], it["created_at"]))
        actions.mark_undone(conn, log["id"])
        undo_id = actions.record(conn, "cart_clear_undo", {
            "action_id": log["id"], "restored_items": len(items)})
    restored = list_items(conn)
    return {"undone": True, "action_id": log["id"], "restored_items": len(items),
            "count": len(restored), "items": restored,
            "total": cart_total(restored), "action_log_id": undo_id}


def remove_item(conn: sqlite3.Connection, product: str) -> bool:
    with tx(conn):
        cur = conn.execute("DELETE FROM cart WHERE product = ? COLLATE NOCASE",
                           (clean_name(product),))
    return cur.rowcount > 0


def _price_row(p: dict) -> dict:
    """Resumen de un precio de tienda para `cart plan` (unit_price canónico)."""
    return {
        "store": p["store"], "store_id": p.get("store_id"),
        "product": p["product"], "price": p["price"], "unit": p["unit"],
        "size": p["size"], "unit_price": p["unit_price"],
        "updated_at": p.get("updated_at"),
        "delta_vs_best": p.get("delta_vs_best", 0.0),
        "delta_pct_vs_best": p.get("delta_pct_vs_best", 0.0),
    }


def _parse_visit_order(visit_order) -> list[str] | None:
    """Parsea `--visit-order Lidl,Mercadona,Alcampo` (lista o str) → nombres."""
    if visit_order is None:
        return None
    if isinstance(visit_order, str):
        if not visit_order.strip():
            raise ValueError("visit-order está vacío")
        raw_parts = visit_order.split(",")
    elif isinstance(visit_order, (list, tuple)):
        raw_parts = list(visit_order)
    else:
        raise ValueError("visit-order debe ser una lista de tiendas separadas por comas")
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_parts:
        name = clean_name(str(raw or ""))
        if not name:
            raise ValueError("visit-order contiene una tienda vacía")
        key = name.casefold()
        if key in seen:
            raise ValueError(f"Tienda duplicada en visit-order: {name}")
        seen.add(key)
        out.append(name)
    if not out:
        raise ValueError("visit-order está vacío")
    return out


def _flyer_unit_price(deal: dict, canon: str) -> float | None:
    """Precio de folleto llevado a la unidad canónica del item (o None si no aplica).

    En `flyer_products` la unidad se guarda ya canónica (kg/l/ud). Si coincide
    con la del item se usa tal cual; si el folleto manual no trajo unidad
    explícita (`ud`) y el item es kg/l se asume el precio por unidad del item
    (mismo criterio que T54 suggest plan). Unidad incompatible → None.
    """
    _code, deal_canon, factor = normalize_unit(deal.get("unit") or "ud")
    promo = money(deal.get("promo_price"))
    if deal_canon == canon:
        return money(promo / factor) if factor else promo
    if deal_canon == "ud":
        return promo
    return None


def plan(conn: sqlite3.Connection, store: str | None = None,
         visit_order=None, on: str | None = None) -> dict:
    """Plan multi-tienda del carrito: mejor tienda por item y subtotales.

    - Para cada item busca `prices` de todas las tiendas y elige `best_store`
      por `unit_price` canónico menor (empate → tienda guardada primero,
      `store_id` ascendente); `other_prices` lista el resto con Δ vs mejor.
    - Solo compara precios en la **misma unidad canónica** que el item del
      carrito (kg/l/ud); si no hay precio en esa unidad → `best_store: null,
      reason` (sin inventar conversión). Sin ningún precio: `reason: "sin precio"`.
    - `store="Lidl"` fuerza todas las líneas a esa tienda (precio registrado
      en ella o `reason: "sin precio en Lidl"`), sin mezclar tiendas.
    - `line_total = quantity × factor(unidad carrito) × unit_price` cuando hay
      precio; `by_store` con subtotales y nº de items; `total` = suma de
      subtotales con precio conocido.
    - T60: `visit_order` (`--visit-order Lidl,Mercadona,...`) fija el orden
      manual de `by_store` (las tiendas no listadas van después por subtotal
      descendente); sin `visit_order` el orden es **subtotal descendente**
      (empate determinista por store_id/nombre). `order_source` =
      `"manual"|"subtotal"`. Si hay promos de folleto activas (T54) más
      baratas que el mejor precio normal (misma unidad canónica; null = sin
      precio), el item pasa a `price_source="flyer"` con `flyer_deal` y el
      subtotal de su tienda usa el precio de folleto; `by_store[i]
      ["flyer_deals"]` y top-level `flyer_deals`/`flyer_note` solo si hay.
      **Sin GPS, sin coordenadas, sin direcciones, sin tiempos/distancias ni
      tracking**: solo planificación manual/subtotal.
    """
    parsed_visit_order = _parse_visit_order(visit_order)
    items = list_items(conn)
    forced = None
    if store:
        forced = find_store(conn, store)
        if not forced:
            raise ValueError(f"Tienda no encontrada: {store}")
    today_iso = parse_date(on).isoformat()
    flyer_deals_active: list[dict] = []
    flyer_note: str | None = None
    try:
        from . import flyers as flyers_svc
        flyer_deals_active = flyers_svc.active_deals(conn, on=today_iso)
        flyer_note = flyers_svc.FLYER_NOTE
    except Exception:
        flyer_deals_active = []
    plan_items: list[dict] = []
    for it in items:
        unit_code, canon, factor = normalize_unit(it.get("unit"))
        quantity_canon = float(it["quantity"]) * float(factor)
        comp = compare_prices(conn, it["product"])
        group = next((g for g in comp["groups"]
                      if g["canonical_unit"] == canon), None)
        candidates = group["prices"] if group else []
        best_store: str | None = None
        best: dict | None = None
        unit_price: float | None = None
        other_prices: list[dict] = []
        reason: str | None = None
        unit_mismatch = False
        if forced:
            best_store = forced["name"]
            match = next((p for p in candidates
                          if int(p.get("store_id") or 0) == int(forced["id"])), None)
            if match:
                best = _price_row(match)
                unit_price = float(match["unit_price"])
            else:
                unit_mismatch = bool(comp["groups"]) and group is None
                if unit_mismatch:
                    units_avail = ", ".join(g["canonical_unit"] for g in comp["groups"])
                    reason = f"sin precio en {forced['name']} para {canon} (disponible en {units_avail})"
                else:
                    reason = f"sin precio en {forced['name']}"
            other_prices = [_price_row(p) for p in candidates
                            if int(p.get("store_id") or 0) != int(forced["id"])]
        elif candidates:
            bestp = candidates[0]  # orden: unit_price, store_id (guardada primero)
            best = _price_row(bestp)
            unit_price = float(bestp["unit_price"])
            best_store = bestp["store"]
            other_prices = [_price_row(p) for p in candidates[1:]]
        else:
            if comp["count"] == 0:
                reason = "sin precio"
            else:
                unit_mismatch = True
                units_avail = ", ".join(g["canonical_unit"] for g in comp["groups"])
                reason = f"sin precio en unidad {canon} (disponible en {units_avail})"
        # T60: promo de folleto activa si es más barata (o no hay precio normal)
        chosen_deal = None
        chosen_promo_canon = None
        chosen_store_name = None
        chosen_store_id = None
        if flyer_deals_active:
            try:
                from .suggest import normalize_product_name
            except Exception:
                normalize_product_name = lambda v: str(v or "").strip().casefold()
            item_key = normalize_product_name(it["product"])
            for d in flyer_deals_active:
                if normalize_product_name(d.get("product") or "") != item_key:
                    continue
                promo_canon = _flyer_unit_price(d, canon)
                if promo_canon is None:
                    continue
                deal_store = clean_name(str(d.get("store") or ""))
                if not deal_store:
                    continue
                if forced and deal_store.casefold() != forced["name"].casefold():
                    continue
                if unit_price is not None and not (promo_canon < unit_price - 1e-9):
                    continue
                deal_obj = find_store(conn, deal_store)
                deal_name = deal_obj["name"] if deal_obj else deal_store
                deal_id = deal_obj["id"] if deal_obj else None
                key = (promo_canon, int(d.get("flyer_id") or 0),
                       int(d.get("product_id") or 0))
                if chosen_deal is None or key < (
                        chosen_promo_canon, int(chosen_deal.get("flyer_id") or 0),
                        int(chosen_deal.get("product_id") or 0)):
                    chosen_deal = d
                    chosen_promo_canon = promo_canon
                    chosen_store_name = deal_name
                    chosen_store_id = deal_id
        flyer_deal = None
        price_source = None
        if chosen_deal is not None:
            d = chosen_deal
            note = d.get("note") or d.get("availability_note") or flyer_note
            flyer_deal = {
                "flyer_id": int(d.get("flyer_id") or 0),
                "flyer_title": d.get("flyer_title"),
                "store": chosen_store_name,
                "product": d.get("product"),
                "promo_price": money(d.get("promo_price")),
                "regular_price": (money(d["regular_price"])
                                  if d.get("regular_price") is not None else None),
                "unit": d.get("unit"),
                "quantity_limit": d.get("quantity_limit"),
                "note": note,
                "availability_note": note,
            }
            price_source = "flyer"
            best_store = chosen_store_name
            best_store_id = chosen_store_id
            unit_price = chosen_promo_canon
            best = {
                "store": chosen_store_name, "store_id": chosen_store_id,
                "product": it["product"],
                "price": money(d.get("promo_price")),
                "unit": d.get("unit"), "size": 1.0,
                "unit_price": chosen_promo_canon, "updated_at": None,
                "delta_vs_best": 0.0, "delta_pct_vs_best": 0.0,
            }
            reason = None
        else:
            best_store_id = (forced["id"] if forced else
                             (best.get("store_id") if best else None))
        line_total = (money(quantity_canon * unit_price)
                      if unit_price is not None else None)
        entry = dict(it)
        entry.update({
            "canonical_unit": canon,
            "best_store": best_store,
            "best_store_id": best_store_id,
            "best": best,
            "other_prices": other_prices,
            "planned_unit_price": unit_price,
            "line_total": line_total,
            "reason": reason,
            "unit_mismatch": unit_mismatch,
        })
        if flyer_deal is not None:
            entry["price_source"] = price_source
            entry["flyer_deal"] = flyer_deal
        plan_items.append(entry)

    by_store_map: dict[tuple[int | None, str], dict] = {}
    for it in plan_items:
        if it["best_store"] is None:
            continue
        key = (it.get("best_store_id"), it["best_store"])
        grp = by_store_map.setdefault(key, {
            "store": it["best_store"], "store_id": key[0],
            "items_count": 0, "subtotal": 0.0, "items": []})
        grp["items_count"] += 1
        grp["items"].append(it["product"])
        grp["subtotal"] = money(grp["subtotal"] + (it["line_total"] or 0.0))
        if it.get("flyer_deal"):
            grp.setdefault("flyer_deals", []).append(it["flyer_deal"])
    if parsed_visit_order:
        order_map = {name.casefold(): idx
                     for idx, name in enumerate(parsed_visit_order)}
        def _sort_key(g: dict):
            idx = order_map.get(str(g["store"]).casefold())
            if idx is not None:
                return (0, idx, 0, 0, 0, "")
            return (1, -g["subtotal"], 1 if g["store_id"] is None else 0,
                    g["store_id"] or 0, 0, str(g["store"]).casefold())
    else:
        def _sort_key(g: dict):
            return (-g["subtotal"], 1 if g["store_id"] is None else 0,
                    g["store_id"] or 0, 0, 0, str(g["store"]).casefold())
    by_store = sorted(by_store_map.values(), key=_sort_key)
    total = money(sum(g["subtotal"] for g in by_store))
    all_flyer_deals = [d for g in by_store for d in g.get("flyer_deals", [])]
    result = {
        "forced_store": forced["name"] if forced else None,
        "items": plan_items,
        "count": len(plan_items),
        "by_store": by_store,
        "total": total,
        "order_source": "manual" if parsed_visit_order else "subtotal",
        "visit_order": parsed_visit_order,
        "unpriced_count": sum(1 for i in plan_items if i["planned_unit_price"] is None),
        "unassigned_count": sum(1 for i in plan_items if i["best_store"] is None),
        "unit_mismatch_count": sum(1 for i in plan_items if i["unit_mismatch"]),
    }
    if all_flyer_deals:
        result["flyer_deals"] = all_flyer_deals
        result["flyer_deals_count"] = len(all_flyer_deals)
        result["flyer_note"] = flyer_note or (
            "promo de folleto — disponibilidad no verificada en tienda")
        result["availability_note"] = result["flyer_note"]
    return result
