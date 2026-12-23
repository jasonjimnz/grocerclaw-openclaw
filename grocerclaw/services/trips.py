"""Viajes de compra (`trips`): `finish_trip` = cart → gasto + inventario."""
from __future__ import annotations

import sqlite3

from . import cart as cart_svc
from .core import clean_name, money, one, parse_date, qty, rows, tx
from .expenses import add_expense
from .inventory import adjust as adjust_inventory
from .stores import create_store, find_store, normalize_unit


def _trip_row(conn: sqlite3.Connection, trip_id: int) -> dict | None:
    r = one(conn.execute(
        "SELECT t.id, t.store_id, s.name AS store, t.finished_at, t.total "
        "FROM trips t LEFT JOIN stores s ON s.id = t.store_id WHERE t.id = ?",
        (trip_id,)))
    if r:
        r["total"] = money(r["total"])
    return r


def finish_trip(conn: sqlite3.Connection, store: str | None = None,
                category: str = "alimentacion",
                date: str | None = None) -> dict:
    """Convierte la lista pendiente en una compra.

    - crea el viaje (`trips` + `trip_items`),
    - vacía la lista (`cart`),
    - suma las cantidades al inventario,
    - registra un gasto con origen `cart`.
    - ``date`` (YYYY-MM-DD, T38): fija `finished_at` del viaje y el
      `created_at` del gasto (mediodía) para fixtures deterministas.
    """
    date_iso = parse_date(date).isoformat() if date else None
    finished_override = f"{date_iso} 12:00:00" if date_iso else None
    items = cart_svc.list_items(conn)
    if not items:
        return {"status": "empty", "message": "La lista de compra está vacía",
                "trip": None, "items": [], "expense": None, "inventory": []}

    store_obj = None
    if store:
        store_obj = create_store(conn, store)
    else:
        counts: dict[int, int] = {}
        for it in items:
            if it.get("store_id"):
                counts[int(it["store_id"])] = counts.get(int(it["store_id"]), 0) + 1
        if counts:
            top_id = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            store_obj = find_store(conn, str(top_id))

    total = money(sum((it["line_total"] or 0) for it in items))

    with tx(conn):
        cur = conn.execute(
            "INSERT INTO trips(store_id, finished_at, total) "
            "VALUES (?, COALESCE(?, datetime('now', 'localtime')), ?)",
            (store_obj["id"] if store_obj else None, finished_override, total))
        trip_id = int(cur.lastrowid)  # type: ignore[arg-type]
        for it in items:
            conn.execute(
                "INSERT INTO trip_items(trip_id, product, quantity, unit, price, purpose) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (trip_id, it["product"], it["quantity"], it["unit"],
                 it["price"] if it["price"] is not None else 0, it["purpose"]))
        conn.execute("DELETE FROM cart")

    inventory_out = []
    for it in items:
        updated = adjust_inventory(conn, it["product"], float(it["quantity"]), unit=it["unit"])
        inventory_out.append({"product": updated["product"], "quantity": updated["quantity"],
                              "unit": updated["unit"]})
    expense = None
    if total > 0:
        expense = add_expense(conn, total, store=store_obj["name"] if store_obj else None,
                              category=category, source="cart",
                              created_at=finished_override)
    trip = _trip_row(conn, trip_id)
    return {
        "status": "ok",
        "trip": trip,
        "items": items,
        "items_count": len(items),
        "expense": expense,
        "inventory": inventory_out,
    }


def create_trips(conn: sqlite3.Connection, plan: bool = False,
                 category: str = "alimentacion",
                 store: str | None = None) -> dict:
    """Crea viaje(s) desde el carrito (`trip create --from cart [--plan]`).

    - Sin `--plan`: comportamiento `finish_trip` (un viaje; tienda indicada o
      inferida del carrito).
    - Con `--plan`: **UN viaje por tienda** (`best_store` del `cart plan`),
      con su `store_id`, subtotal y gasto propio si >0; los items sin precio
      registrado (`best_store: null`) van a un viaje adicional `store: null`
      para no perderlos (decisión T33). Actualiza inventario y vacía el
      carrito; nunca mezcla tiendas en un mismo viaje.
    - `store` fuerza el plan a esa tienda (p. ej. «todo en Lidl»).
    """
    items = cart_svc.list_items(conn)
    if not items:
        return {"status": "empty", "message": "La lista de compra está vacía",
                "plan": bool(plan), "trips": [], "trips_count": 0,
                "items_count": 0, "expense": None, "expenses": [],
                "inventory": [], "total": 0.0}
    if not plan:
        res = finish_trip(conn, store=store, category=category)
        if res["status"] == "empty":
            return {"status": "empty", "message": res.get("message"),
                    "plan": False, "trips": [], "trips_count": 0,
                    "items_count": 0, "expense": None, "expenses": [],
                    "inventory": [], "total": 0.0}
        trip = dict(res["trip"])
        trip["items_count"] = res["items_count"]
        trip["items"] = res["items"]
        trip["expense"] = res["expense"]
        expenses = [res["expense"]] if res["expense"] else []
        return {"status": "ok", "plan": False, "forced_store": store,
                "trips": [trip], "trips_count": 1,
                "items_count": res["items_count"], "expense": res["expense"],
                "expenses": expenses, "inventory": res["inventory"],
                "total": res["trip"]["total"]}
    planned = cart_svc.plan(conn, store=store)
    groups: dict[tuple[int | None, str | None], list[dict]] = {}
    for pit in planned["items"]:
        key = (pit.get("best_store_id"), pit.get("best_store"))
        groups.setdefault(key, []).append(pit)
    ordered = sorted(groups.items(),
                     key=lambda kv: (kv[0][0] is None, kv[0][0] or 0,
                                     (kv[0][1] or "").casefold()))
    trips_out: list[dict] = []
    expenses_out: list[dict] = []
    inventory_out: list[dict] = []
    total_all = 0.0
    for (store_id, store_name), pitems in ordered:
        trip_items: list[dict] = []
        trip_total = 0.0
        for it in pitems:
            _unit_code, _canon, factor = normalize_unit(it.get("unit"))
            planned_up = it.get("planned_unit_price")
            if planned_up is not None:
                price_cart_unit = round(float(planned_up) * float(factor), 6)
                line_total = float(it.get("line_total") or 0.0)
            else:
                price_cart_unit = float(it.get("price") or 0.0)
                line_total = money(price_cart_unit * float(it["quantity"]))
            trip_total = money(trip_total + line_total)
            trip_items.append({
                "product": it["product"], "quantity": it["quantity"],
                "unit": it["unit"], "price": price_cart_unit,
                "purpose": it.get("purpose")})
        with tx(conn):
            cur = conn.execute(
                "INSERT INTO trips(store_id, finished_at, total) "
                "VALUES (?, datetime('now', 'localtime'), ?)",
                (store_id, trip_total))
            trip_id = int(cur.lastrowid)  # type: ignore[arg-type]
            for ti in trip_items:
                conn.execute(
                    "INSERT INTO trip_items(trip_id, product, quantity, unit, price, purpose) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (trip_id, ti["product"], ti["quantity"], ti["unit"],
                     ti["price"], ti["purpose"]))
        for it in pitems:
            updated = adjust_inventory(conn, it["product"], float(it["quantity"]),
                                       unit=it["unit"])
            inventory_out.append({"product": updated["product"],
                                  "quantity": updated["quantity"],
                                  "unit": updated["unit"]})
        expense = None
        if trip_total > 0:
            expense = add_expense(conn, trip_total, store=store_name,
                                  category=category, source="cart")
            expenses_out.append(expense)
        trip = _trip_row(conn, trip_id)
        trip["items_count"] = len(trip_items)
        trip["items"] = trip_items
        trip["expense"] = expense
        trips_out.append(trip)
        total_all = money(total_all + trip_total)
    with tx(conn):
        conn.execute("DELETE FROM cart")
    return {"status": "ok", "plan": True,
            "forced_store": planned["forced_store"], "trips": trips_out,
            "trips_count": len(trips_out), "items_count": len(planned["items"]),
            "expense": expenses_out[0] if expenses_out else None,
            "expenses": expenses_out, "inventory": inventory_out,
            "total": total_all, "by_store": planned["by_store"]}


def plan_visit(conn: sqlite3.Connection, visit_order=None,
               store: str | None = None, on: str | None = None) -> dict:
    """T60: plan de visita multi-tienda (SOLO planificación, sin seguimiento).

    A partir de la cesta/plan actual (`cart.plan`) devuelve:
      `{stores: [{store, items, subtotal, visit_no, ...}], total,
        order_source: "manual"|"subtotal", ...}`
    - `visit_order` (`--visit-order Lidl,Mercadona,...`) o por defecto orden
      por subtotal descendente (delegado a `cart.plan`).
    - `visit_no` es 1..N en orden de visita; `items` = nombres de producto
      (igual que `cart.plan.by_store`) y `items_detail` = detalle con cantidad/
      precio/línea.
    - **Solo lectura**: no crea filas en `trips`/`trip_items`, no vacía la
      cesta, no toca inventario/gastos.
    - **Sin GPS/geolocalización/tracking**: no hay coordenadas, direcciones,
      tiempos, distancias ni rutas; no se añaden columnas ni se consultan APIs
      de mapas. El orden lo decide el usuario o el subtotal.
    """
    planned = cart_svc.plan(conn, store=store, visit_order=visit_order,
                            on=on)
    stores_out: list[dict] = []
    for idx, grp in enumerate(planned["by_store"], 1):
        detail_items: list[dict] = []
        for it in planned["items"]:
            if it.get("best_store") is None:
                continue
            if it.get("best_store") != grp["store"]:
                continue
            if it.get("best_store_id") != grp.get("store_id"):
                continue
            di = {
                "product": it["product"],
                "qty": it["quantity"],
                "quantity": it["quantity"],
                "unit": it["unit"],
                "price": it.get("planned_unit_price"),
                "line_total": it.get("line_total"),
                "price_source": ("flyer" if it.get("flyer_deal")
                                 else ("regular"
                                       if it.get("planned_unit_price") is not None
                                       else None)),
            }
            if it.get("flyer_deal"):
                di["flyer_deal"] = it["flyer_deal"]
            detail_items.append(di)
        entry = {
            "store": grp["store"],
            "store_id": grp.get("store_id"),
            "items": list(grp.get("items") or []),
            "items_count": grp.get("items_count", len(grp.get("items") or [])),
            "items_detail": detail_items,
            "subtotal": grp["subtotal"],
            "visit_no": idx,
        }
        if grp.get("flyer_deals"):
            entry["flyer_deals"] = grp["flyer_deals"]
        stores_out.append(entry)
    unassigned = [it["product"] for it in planned["items"]
                  if it.get("best_store") is None]
    out = {
        "stores": stores_out,
        "stores_count": len(stores_out),
        "total": planned["total"],
        "order_source": planned["order_source"],
        "visit_order": planned.get("visit_order"),
        "plan_only": True,
        "forced_store": planned.get("forced_store"),
        "items_count": planned.get("count", len(planned["items"])),
        "unassigned_count": planned.get("unassigned_count", len(unassigned)),
        "unassigned_items": unassigned,
        "unpriced_count": planned.get("unpriced_count", 0),
    }
    if planned.get("flyer_deals"):
        out["flyer_deals"] = planned["flyer_deals"]
        out["flyer_deals_count"] = planned.get("flyer_deals_count",
                                               len(planned["flyer_deals"]))
        out["flyer_note"] = planned.get("flyer_note")
        out["availability_note"] = planned.get("availability_note")
    return out


# Alias corto para quien llame `trips.plan(...)`.
plan = plan_visit


def list_trips(conn: sqlite3.Connection, limit: int = 30) -> list[dict]:
    out = rows(conn.execute(
        "SELECT t.id, t.store_id, s.name AS store, t.finished_at, t.total, "
        "(SELECT COUNT(*) FROM trip_items ti WHERE ti.trip_id = t.id) AS items_count "
        "FROM trips t LEFT JOIN stores s ON s.id = t.store_id "
        "ORDER BY t.id DESC LIMIT ?", (max(1, int(limit)),)))
    for r in out:
        r["total"] = money(r["total"])
    return out


def get_trip(conn: sqlite3.Connection, trip_id: int) -> dict | None:
    trip = _trip_row(conn, trip_id)
    if not trip:
        return None
    trip["items"] = rows(conn.execute(
        "SELECT product, quantity, unit, price, purpose FROM trip_items "
        "WHERE trip_id = ? ORDER BY id", (trip_id,)))
    for it in trip["items"]:
        it["quantity"] = qty(it["quantity"])
        it["price"] = money(it["price"])
    return trip
