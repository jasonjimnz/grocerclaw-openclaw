"""Sugerencias «compra antes de que caduque» (T30) — deterministas, sin LLM.

``caducidad_plan(conn, on=None, days=None)`` devuelve el plan de caducidades:
items con ``expires_on`` dentro de la ventana (default setting ``expiry_days``
= 7 días, incluye ya caducados), con una sugerencia determinista de consumo /
compra y agrupación de items que caducan juntos (mismo día ±1).

Solo groceries: la sugerencia es de consumo/compra, no recetas.
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta

from .core import parse_date, qty
from .settings import float_setting


def suggestion_for(days_left: int) -> str:
    """Texto determinista de sugerencia según los días que quedan."""
    if days_left < 0:
        return f"caducó hace {-days_left} día(s): deséchalo y repón si hace falta"
    if days_left <= 2:
        return "consume hoy/mañana (compra repuesto)"
    if days_left <= 5:
        return "usa en los próximos 2-3 días"
    return "prioriza en la próxima compra"


def _short(iso_date: str) -> str:
    d = parse_date(iso_date)
    return f"{d.day:02d}/{d.month:02d}"


def group_expiring(items: list[dict]) -> list[dict]:
    """Agrupa items por fecha de caducidad (mismo día ±1) en orden determinista.

    ``items`` debe traer ``product``, ``expires_on`` y ``days_left``.
    """
    ordered = sorted(items, key=lambda i: (parse_date(i["expires_on"]),
                                           str(i["product"]).casefold()))
    groups: list[dict] = []
    bucket: list[dict] = []
    anchor = None
    for it in ordered:
        d = parse_date(it["expires_on"])
        if bucket and anchor is not None and abs((d - anchor).days) > 1:
            groups.append(_make_group(bucket))
            bucket, anchor = [], None
        if anchor is None:
            anchor = d
        bucket.append(it)
    if bucket:
        groups.append(_make_group(bucket))
    return groups


def _make_group(items: list[dict]) -> dict:
    first = items[0]
    date_iso = first["expires_on"]
    days_left = min(int(i["days_left"]) for i in items)
    products = sorted({str(i["product"]) for i in items}, key=str.casefold)
    joined = " + ".join(products)
    suggestion = (f"Para el {_short(date_iso)}: {joined} — "
                  f"{suggestion_for(days_left)}")
    return {
        "expires_on": date_iso,
        "days_left": days_left,
        "products": products,
        "suggestion": suggestion,
        "items": len(items),
    }


def caducidad_plan(conn: sqlite3.Connection, on: str | None = None,
                   days: int | None = None) -> dict:
    """Plan de caducidades: items, sugerencia por item y grupos (±1 día)."""
    today = parse_date(on)
    window = int(float_setting(conn, "expiry_days")) if days is None else int(days)
    cutoff = today + timedelta(days=window)
    rows = conn.execute(
        "SELECT product, quantity, unit, expires_on FROM inventory "
        "WHERE expires_on IS NOT NULL AND date(expires_on) <= date(?) "
        "ORDER BY date(expires_on) ASC, product COLLATE NOCASE", (cutoff.isoformat(),)).fetchall()
    items: list[dict] = []
    for r in rows:
        exp = parse_date(r[3])
        days_left = (exp - today).days
        items.append({
            "product": r[0],
            "qty": qty(r[1]),
            "unit": r[2],
            "expires_on": exp.isoformat(),
            "days_left": days_left,
            "suggestion": suggestion_for(days_left),
        })
    groups = group_expiring(items)
    return {
        "date": today.isoformat(),
        "window_days": window,
        "items": items,
        "count": len(items),
        "groups": groups,
    }


# --- T41/G5: lista de compra SMART ----------------------------------------

import json
import unicodedata
from collections import Counter

from . import cart as cart_svc
from .core import clean_name, money, rows
from .stores import canonical_unit, normalize_unit


def _nkey(value: str) -> str:
    """Clave normalizada de producto: minúsculas y sin acentos (convención objetivos)."""
    decomposed = unicodedata.normalize("NFKD", clean_name(str(value or "")).casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _parse_day(value) -> str | None:
    if not value:
        return None
    try:
        return parse_date(str(value).split(" ")[0]).isoformat()
    except ValueError:
        return None


def _purchase_events(conn: sqlite3.Connection) -> list[dict]:
    """Eventos de compra (fecha, producto, qty, unit) de trips, recibos y gastos.

    - `trip_items` + `trips.finished_at` (fecha del viaje).
    - Items de `receipts.parsed_json` (solo recibos aplicados; `receipts.date`
      o `created_at`).
    - `expenses` con `description` (producto) y status activo: manual/cart, y
      recibos legacy sin `parsed_json`; se excluyen los que duplican un item
      del `parsed_json` de su mismo recibo.
    """
    events: list[dict] = []
    for r in conn.execute(
            "SELECT date(t.finished_at) AS d, ti.product, ti.quantity, ti.unit "
            "FROM trip_items ti JOIN trips t ON t.id = ti.trip_id"):
        if r["d"] and r["product"]:
            events.append({"date": r["d"], "product": r["product"],
                           "qty": float(r["quantity"] or 0), "unit": r["unit"] or "ud",
                           "src": "trip"})
    parsed_by_receipt: dict[int, set[str]] = {}
    for r in conn.execute(
            "SELECT id, date, created_at, parsed_json FROM receipts "
            "WHERE applied = 1 AND parsed_json IS NOT NULL"):
        try:
            data = json.loads(r["parsed_json"])
        except (TypeError, ValueError):
            continue
        items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(items, list):
            continue
        day = _parse_day(r["date"] or r["created_at"])
        keys = parsed_by_receipt.setdefault(int(r["id"]), set())
        for it in items:
            if not isinstance(it, dict):
                continue
            product = clean_name(it.get("product") or "")
            if not product or not day:
                continue
            keys.add(_nkey(product))
            events.append({"date": day, "product": product,
                           "qty": float(it.get("qty", it.get("quantity", 1)) or 0),
                           "unit": clean_name(it.get("unit") or "ud") or "ud",
                           "src": "receipt"})
    for r in conn.execute(
            "SELECT e.description, e.created_at, e.receipt_id, r.date, r.parsed_json "
            "FROM expenses e LEFT JOIN receipts r ON r.id = e.receipt_id "
            "WHERE e.status = 'active' AND e.description IS NOT NULL "
            "AND trim(e.description) != '' ORDER BY e.id"):
        product = clean_name(r["description"])
        key = _nkey(product)
        if r["receipt_id"] is not None:
            if r["parsed_json"] and key in parsed_by_receipt.get(int(r["receipt_id"]), set()):
                continue  # ya contado desde parsed_json del recibo
        day = _parse_day(r["date"] or r["created_at"])
        if not day:
            continue
        events.append({"date": day, "product": product, "qty": 1.0,
                       "unit": "ud", "src": "expense"})
    return events


def _price_for(conn: sqlite3.Connection, product_key: str, item_unit: str,
               on_iso: str) -> dict | None:
    """Mejor precio/tienda para un producto (misma unidad canónica).

    Entre precios con `updated_at` < 30 días respecto a `on`, el más barato por
    `unit_price` (empate → `price`, `store_id`). Si no hay frescos, la fila más
    reciente (empate → más barata). Sin referencia compatible → None.
    """
    today = parse_date(on_iso)
    want_canon = canonical_unit(item_unit)
    rows_all = []
    for r in conn.execute(
            "SELECT s.name AS store, p.store_id, p.product, p.price, p.unit, "
            "p.size, p.unit_price, p.updated_at FROM prices p "
            "JOIN stores s ON s.id = p.store_id ORDER BY p.store_id"):
        if _nkey(r["product"]) != product_key:
            continue
        if canonical_unit(r["unit"]) != want_canon:
            continue
        up = r["unit_price"]
        if up is None:
            unit_code, canon, factor = normalize_unit(r["unit"])
            up = round(float(r["price"]) / (float(r["size"] or 1) * factor), 4)
        day = _parse_day(r["updated_at"])
        rows_all.append({
            "store": r["store"], "store_id": int(r["store_id"]),
            "product": r["product"], "price": money(r["price"]),
            "unit": r["unit"], "unit_price": round(float(up), 4),
            "updated_at": r["updated_at"], "day": day,
            "age_days": (today - parse_date(day)).days if day else None,
        })
    if not rows_all:
        return None
    cutoff = today - timedelta(days=30)
    fresh = [p for p in rows_all
             if p["day"] is not None and parse_date(p["day"]) >= cutoff]
    if fresh:
        best = min(fresh, key=lambda p: (p["unit_price"], p["price"], p["store_id"]))
        best = dict(best)
        best["price_fresh"] = True
        best["candidates"] = len(fresh)
        return best
    # sin precios frescos: la más reciente (empate → más barata)
    max_day = max((p["day"] or "") for p in rows_all)
    recent = [p for p in rows_all if (p["day"] or "") == max_day]
    best = min(recent, key=lambda p: (p["unit_price"], p["price"], p["store_id"]))
    best = dict(best)
    best["price_fresh"] = False
    best["candidates"] = len(recent)
    return best


def _smart_product_category(conn: sqlite3.Connection, product: str) -> tuple[str, str]:
    """(categoría, madre) local determinista para un producto de inventario/gasto."""
    from .categorize import categorize as _categorize, parent_of
    cat, _src = _categorize(description=product, products=[product], db=conn)
    cat = clean_name(cat or "").lower() or "alimentacion"
    return cat, (parent_of(cat, conn) or cat)


def smart_plan(conn: sqlite3.Connection, on: str | None = None,
               horizon_days: int = 14, top: int | None = None,
               days: int | None = None) -> dict:
    """Lista de compra SMART (G5): caducidad + frecuencia real + mejor precio.

    - **Caducidad**: inventario con `expires_on` y `days_left <= threshold`
      (`days` o setting `smart_expiry_days`=3); `expired: true` si ya caducó.
      `reason="expiry"`, `qty` = cantidad en inventario (>=1).
    - **Frecuencia**: productos con >=2 fechas de compra distintas (viajes,
      recibos, gastos con producto) → `avg_interval` (media de días entre
      compras) y `days_since_last`; si `days_since_last >= 0.9×avg_interval` y
      el próximo vencimiento esperado cae dentro de `horizon_days` →
      `reason="routine"` «reponer (compra habitual)»; `qty` = media de cantidad
      por compra en la unidad habitual.
    - **Precio/tienda**: `prices` en la misma unidad canónica; el más barato
      con `updated_at` < 30 días (si no hay frescos, el más reciente);
      `est_price` = `unit_price`, `total_est = qty × factor × est_price`; sin
      referencia → `est_store`/`est_price` null y `why="sin precio de referencia"`.
    - Dedupe por producto normalizado (caducidad gana a frecuencia); orden:
      caducidad (days_left asc) → frecuencia (ratio desc); `top` limita.
    """
    today = parse_date(on)
    today_iso = today.isoformat()
    if days is not None:
        window = int(days)
    else:
        window = int(float_setting(conn, "smart_expiry_days"))
    horizon = max(0, int(horizon_days))
    items: list[dict] = []
    seen: set[str] = set()

    # 1) Caducidad
    for r in conn.execute(
            "SELECT product, quantity, unit, expires_on FROM inventory "
            "WHERE expires_on IS NOT NULL ORDER BY date(expires_on) ASC, product COLLATE NOCASE"):
        exp = parse_date(r["expires_on"])
        days_left = (exp - today).days
        if days_left > window:
            continue
        key = _nkey(r["product"])
        if key in seen:
            continue
        seen.add(key)
        q = float(r["quantity"] or 0)
        unit = r["unit"] or "ud"
        buy_qty = q if q > 0 else 1.0
        price = _price_for(conn, key, unit, today_iso)
        _u, _c, factor = normalize_unit(unit)
        total_est = (money(buy_qty * factor * price["unit_price"])
                     if price else None)
        items.append({
            "product": r["product"],
            "qty": qty(buy_qty),
            "unit": unit,
            "reason": "expiry",
            "suggestion": "reponer si se acaba",
            "expires_on": exp.isoformat(),
            "days_left": days_left,
            "expired": days_left < 0,
            "days_since_last": None,
            "avg_interval": None,
            "purchases": 0,
            "est_store": price["store"] if price else None,
            "est_price": price["unit_price"] if price else None,
            "est_unit": canonical_unit(unit) if price else None,
            "price_fresh": price["price_fresh"] if price else None,
            "price_updated_at": price["updated_at"] if price else None,
            "total_est": total_est,
            "why": None if price else "sin precio de referencia",
        })

    # Historial de compras (común a low_stock/restock/routine)
    events = _purchase_events(conn)
    by_key: dict[str, list[dict]] = {}
    for ev in events:
        if ev["qty"] <= 0:
            continue
        by_key.setdefault(_nkey(ev["product"]), []).append(ev)

    # Inventario indexado por clave normalizada (low_stock/restock)
    inv_rows = [dict(r) for r in conn.execute(
        "SELECT product, quantity, unit, threshold, expires_on FROM inventory "
        "ORDER BY product COLLATE NOCASE")]
    inv_by_key: dict[str, dict] = {}
    for r in inv_rows:
        k = _nkey(r["product"])
        entry = inv_by_key.setdefault(k, {"qty": 0.0, "thresholds": []})
        entry["qty"] += max(float(r["quantity"] or 0), 0.0)
        entry["thresholds"].append(r["threshold"])
    cat_cache: dict[str, tuple[str, str]] = {}

    def _cat_for(product: str) -> tuple[str, str]:
        k = _nkey(product)
        if k not in cat_cache:
            cat_cache[k] = _smart_product_category(conn, product)
        return cat_cache[k]

    # 1b) T57: low_stock no-alimentación sin caducidad (stock <= umbral)
    global_threshold = float_setting(conn, "low_stock_threshold")
    low_stock_items: list[dict] = []
    for r in inv_rows:
        if r.get("expires_on") is not None:
            continue
        key = _nkey(r["product"])
        if key in seen:
            continue
        cat, mother = _cat_for(r["product"])
        if mother == "alimentacion":
            continue
        explicit = r.get("threshold") is not None
        thr = float(r["threshold"]) if explicit else float(global_threshold)
        if thr <= 0:  # umbral 0 = nunca avisa
            continue
        q = max(float(r["quantity"] or 0), 0.0)
        if q > thr:
            continue
        seen.add(key)
        unit = r["unit"] or "ud"
        buy_qty = max(1.0, qty(thr - q))
        price = _price_for(conn, key, unit, today_iso)
        _u, _c, factor = normalize_unit(unit)
        total_est = (money(buy_qty * factor * price["unit_price"])
                     if price else None)
        item = {
            "product": r["product"],
            "qty": qty(buy_qty),
            "unit": unit,
            "reason": "low_stock",
            "suggestion": "reponer (stock bajo)",
            "expires_on": None,
            "days_left": None,
            "expired": False,
            "days_since_last": None,
            "avg_interval": None,
            "purchases": len(by_key.get(key, [])),
            "est_store": price["store"] if price else None,
            "est_price": price["unit_price"] if price else None,
            "est_unit": canonical_unit(unit) if price else None,
            "price_fresh": price["price_fresh"] if price else None,
            "price_updated_at": price["updated_at"] if price else None,
            "total_est": total_est,
            "why": None if price else "sin precio de referencia",
            "category": cat,
            "stock_qty": qty(q),
            "threshold": thr,
            "threshold_source": "product" if explicit else "global",
            "severity": "critical" if q <= 0 else "warning",
        }
        low_stock_items.append(item)
        items.append(item)
    low_stock_items.sort(key=lambda i: (
        0 if i["stock_qty"] <= 0 else 1, i["stock_qty"],
        str(i["product"]).casefold()))
    low_keys = {_nkey(i["product"]) for i in low_stock_items}

    # 1c) T57: restock no-alimentación sin stock en inventario con historial
    restock_items: list[dict] = []
    for key in sorted(by_key):
        if key in seen:
            continue
        evs = by_key[key]
        evs_asc = sorted(evs, key=lambda e: (e["date"], str(e.get("src") or "")))
        product = evs_asc[-1]["product"]
        cat, mother = _cat_for(product)
        if mother == "alimentacion":
            continue
        inv_entry = inv_by_key.get(key)
        if inv_entry is not None and inv_entry["qty"] > 0:
            continue  # tiene stock (aunque sea > umbral); no es restock
        recent = sorted(evs, key=lambda e: (e["date"], str(e.get("src") or "")),
                        reverse=True)[:3]
        qs = [float(e["qty"]) for e in recent if float(e["qty"] or 0) > 0]
        if qs:
            buy_qty = round(sum(qs) / len(qs), 3)
            qty_source = "avg_last_3"
        else:
            buy_qty = 1.0
            qty_source = "default_1"
        if buy_qty <= 0:
            buy_qty = 1.0
        counts = Counter(e["unit"] for e in evs_asc)
        max_count = max(counts.values())
        top_units = [u for u, n in counts.items() if n == max_count]
        latest_unit = evs_asc[-1]["unit"]
        unit = latest_unit if latest_unit in top_units else sorted(top_units)[0]
        price = _price_for(conn, key, unit, today_iso)
        _u, _c, factor = normalize_unit(unit)
        total_est = (money(buy_qty * factor * price["unit_price"])
                     if price else None)
        last_date = parse_date(evs_asc[-1]["date"])
        dates = sorted({e["date"] for e in evs if e["date"] <= today_iso})
        item = {
            "product": product,
            "qty": qty(buy_qty),
            "unit": unit,
            "reason": "restock",
            "suggestion": "reponer (sin stock)",
            "expires_on": None,
            "days_left": None,
            "expired": False,
            "days_since_last": max((today - last_date).days, 0),
            "last_purchase": last_date.isoformat(),
            "avg_interval": None,
            "purchases": len(dates),
            "restock_qty_source": qty_source,
            "est_store": price["store"] if price else None,
            "est_price": price["unit_price"] if price else None,
            "est_unit": canonical_unit(unit) if price else None,
            "price_fresh": price["price_fresh"] if price else None,
            "price_updated_at": price["updated_at"] if price else None,
            "total_est": total_est,
            "why": None if price else "sin precio de referencia",
            "category": cat,
            "stock_qty": 0.0,
        }
        restock_items.append(item)
        items.append(item)
        seen.add(key)
    restock_items.sort(key=lambda i: (str(i["product"]).casefold(),
                                      i["product"]))

    # 2) Frecuencia de compra (routine) — sobre lo no cubierto
    routine: list[tuple[float, str, dict]] = []
    for key, evs in by_key.items():
        if key in seen:
            continue
        dates = sorted({e["date"] for e in evs if e["date"] <= today_iso})
        if len(dates) < 2:
            continue
        parsed_dates = [parse_date(d) for d in dates]
        gaps = [(parsed_dates[i + 1] - parsed_dates[i]).days
                for i in range(len(parsed_dates) - 1)]
        gaps = [g for g in gaps if g > 0]
        if not gaps:
            continue
        avg_interval = round(sum(gaps) / len(gaps), 2)
        if avg_interval <= 0:
            continue
        last = parsed_dates[-1]
        days_since = (today - last).days
        if days_since < 0:
            continue
        if days_since < 0.9 * avg_interval:
            continue
        due_in = avg_interval - days_since
        if due_in > horizon:
            continue
        # unidad habitual (moda; empate → la del evento más reciente)
        evs_sorted = sorted(evs, key=lambda e: e["date"])
        counts = Counter(e["unit"] for e in evs_sorted)
        max_count = max(counts.values())
        top_units = [u for u, n in counts.items() if n == max_count]
        latest_unit = evs_sorted[-1]["unit"]
        unit = latest_unit if latest_unit in top_units else sorted(top_units)[0]
        # cantidad media por fecha de compra (solo eventos de esa unidad; por fecha se suma)
        per_date: dict[str, float] = {}
        for e in evs_sorted:
            if e["unit"] != unit:
                continue
            per_date[e["date"]] = per_date.get(e["date"], 0.0) + e["qty"]
        vals = [v for v in per_date.values() if v > 0]
        buy_qty = round(sum(vals) / len(vals), 3) if vals else 1.0
        product = evs_sorted[-1]["product"]
        price = _price_for(conn, key, unit, today_iso)
        _u, _c, factor = normalize_unit(unit)
        total_est = (money(buy_qty * factor * price["unit_price"])
                     if price else None)
        ratio = days_since / avg_interval if avg_interval else 0.0
        item = {
            "product": product,
            "qty": qty(buy_qty),
            "unit": unit,
            "reason": "routine",
            "suggestion": "reponer (compra habitual)",
            "expires_on": None,
            "days_left": None,
            "expired": False,
            "days_since_last": days_since,
            "last_purchase": last.isoformat(),
            "avg_interval": avg_interval,
            "next_expected_in_days": round(due_in, 2),
            "purchases": len(dates),
            "est_store": price["store"] if price else None,
            "est_price": price["unit_price"] if price else None,
            "est_unit": canonical_unit(unit) if price else None,
            "price_fresh": price["price_fresh"] if price else None,
            "price_updated_at": price["updated_at"] if price else None,
            "total_est": total_est,
            "why": None if price else "sin precio de referencia",
        }
        routine.append((-ratio, key, item))
        seen.add(key)
    routine_items = [it for _r, _k, it in sorted(routine, key=lambda x: (x[0], x[1]))]
    items.extend(routine_items)

    # orden final: caducidad → low_stock → frecuencia → restock
    exp_items = [i for i in items if i["reason"] == "expiry"]
    exp_items.sort(key=lambda i: (i["days_left"], str(i["product"]).casefold()))
    ordered = (exp_items + low_stock_items + routine_items + restock_items)
    if top is not None and int(top) >= 0:
        ordered = ordered[:int(top)]

    # T54: promos de folleto activas (disponibilidad NO verificada)
    flyer_deals_applied = 0
    try:
        from . import flyers as flyers_svc
        flyers_svc.refresh_statuses(conn, on=today_iso)
        deals = flyers_svc.active_deals(conn, on=today_iso)
    except Exception:
        flyers_svc = None  # type: ignore[assignment]
        deals = []
    if deals and ordered:
        by_key: dict[str, list[dict]] = {}
        for d in deals:
            by_key.setdefault(normalize_product_name(d["product"]), []).append(d)
        for it in ordered:
            key = normalize_product_name(it["product"])
            cands = by_key.get(key) or []
            if not cands:
                continue
            current = it.get("est_price")
            best_deal = None
            for d in cands:
                promo = float(d["promo_price"])
                if current is None or promo < float(current) - 1e-9:
                    if (best_deal is None
                            or (promo, int(d["product_id"]), int(d["flyer_id"]))
                            < (float(best_deal["promo_price"]),
                               int(best_deal["product_id"]),
                               int(best_deal["flyer_id"]))):
                        best_deal = d
            if best_deal is None:
                continue
            promo = money(best_deal["promo_price"])
            _u, _canon, factor = normalize_unit(it.get("unit") or "ud")
            note = (flyers_svc.FLYER_NOTE if flyers_svc else
                    "promo de folleto — disponibilidad no verificada en tienda")
            it["flyer_deal"] = {
                "flyer_id": int(best_deal["flyer_id"]),
                "flyer_title": best_deal.get("flyer_title"),
                "store": best_deal.get("store"),
                "product": best_deal.get("product"),
                "promo_price": promo,
                "regular_price": best_deal.get("regular_price"),
                "unit": best_deal.get("unit"),
                "quantity_limit": best_deal.get("quantity_limit"),
                "note": note,
                "availability_note": note,
            }
            it["price_source"] = "flyer"
            it["est_store"] = best_deal.get("store")
            it["est_price"] = promo
            it["est_unit"] = best_deal.get("unit") or it.get("est_unit")
            it["total_est"] = money(float(it.get("qty") or 0) * factor * promo)
            it["why"] = None
            flyer_deals_applied += 1

    total_est = money(sum(i["total_est"] or 0 for i in ordered))
    # subtotales por tienda estimada
    store_map: dict[str, dict] = {}
    for it in ordered:
        if not it["est_store"]:
            continue
        g = store_map.setdefault(it["est_store"], {
            "store": it["est_store"], "count": 0, "total_est": 0.0, "items": []})
        g["count"] += 1
        g["items"].append(it["product"])
        g["total_est"] = money(g["total_est"] + (it["total_est"] or 0.0))
    by_store = sorted(store_map.values(),
                      key=lambda g: (-g["total_est"], str(g["store"]).casefold()))
    result = {
        "date": today_iso,
        "horizon_days": horizon,
        "expiry_window_days": window,
        "window_days": window,
        "items": ordered,
        "count": len(ordered),
        "unpriced_count": sum(1 for i in ordered if i["est_price"] is None),
        "total_est": total_est,
        "by_store": by_store,
        "plan_only": True,
    }
    if flyer_deals_applied:
        result["flyer_deals_count"] = flyer_deals_applied
        result["flyer_note"] = (
            flyers_svc.FLYER_NOTE if flyers_svc else
            "promo de folleto — disponibilidad no verificada en tienda")
        result["availability_note"] = result["flyer_note"]
    return result


def smart_plan_add(conn: sqlite3.Connection, plan: dict | None = None,
                   max_items: int | None = None,
                   on: str | None = None, horizon_days: int = 14,
                   days: int | None = None) -> dict:
    """Añade el plan smart al carrito reutilizando `cart.add` (dedupe/acumula).

    Si no se pasa `plan`, lo calcula. `max_items` limita cuántos items se
    añaden (en el orden del plan). Devuelve lo añadido y el estado del carrito.
    """
    if plan is None:
        plan = smart_plan(conn, on=on, horizon_days=horizon_days, days=days)
    items = plan.get("items") or []
    if max_items is not None and int(max_items) >= 0:
        items = items[:int(max_items)]
    added: list[dict] = []
    for it in items:
        purpose = "caducidad" if it.get("reason") == "expiry" else "rutina"
        cart_item = cart_svc.add_item(
            conn, it["product"], quantity=it["qty"], unit=it["unit"],
            price=it.get("est_price"), store=it.get("est_store"),
            purpose=purpose)
        add_entry = {"product": it["product"], "qty": it["qty"],
                     "unit": it["unit"], "reason": it.get("reason"),
                     "store": it.get("est_store"),
                     "price": it.get("est_price"),
                     "cart_id": cart_item["id"]}
        if it.get("flyer_deal"):
            add_entry["flyer_deal"] = it["flyer_deal"]
            add_entry["availability_note"] = it["flyer_deal"].get("note")
        added.append(add_entry)
    cart_items = cart_svc.list_items(conn)
    out = {
        "plan_date": plan.get("date"),
        "plan_count": plan.get("count", len(plan.get("items") or [])),
        "added": added,
        "added_count": len(added),
        "cart_count": len(cart_items),
        "cart_total": cart_svc.cart_total(cart_items),
        "cart": cart_items,
    }
    if any(a.get("flyer_deal") for a in added):
        out["flyer_note"] = plan.get("flyer_note") or (
            "promo de folleto — disponibilidad no verificada en tienda")
        out["availability_note"] = out["flyer_note"]
    return out


# --- T50: insights accionables (recurrencia + proactividad) ----------------

import math
import re
import statistics

from .settings import float_setting as _float_setting

_UNIT_TAIL = (
    r"(?:kgs?|kilos?|grs?|gramos?|g|ml|cl|lts?|litros?|l|uds?|unidades?|"
    r"unidad|packs?|botes?|bricks?|botellas?|bolsas?|cajas?)"
)


def normalize_product_name(value: str) -> str:
    """Normaliza nombre de producto para agrupar: minúsculas, sin acentos y
    sin cantidades/unidades al final («Tomate 1 kg» → «tomate»).

    No hardcodea productos: solo normaliza el texto (NFKD, minúsculas,
    espacios, unidades finales como kg/g/l/ml/ud/uds/pack...).
    """
    s = _nkey(value)
    s = re.sub(r"[\(\)\[\]\{\}]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .,;:-")
    pats = [
        rf"\s*(?:de\s+)?[x×]?\s*\d+(?:[.,]\d+)?\s*{_UNIT_TAIL}$",
        rf"\s*(?:de\s+)?{_UNIT_TAIL}$",
    ]
    for _ in range(4):
        before = s
        for pat in pats:
            s = re.sub(pat, "", s)
        s = re.sub(r"\s+", " ", s).strip(" .,;:-")
        if s == before:
            break
    return s


def _fmt_num(value: float) -> str:
    txt = f"{qty(value):.3f}".rstrip("0").rstrip(".")
    return (txt or "0").replace(".", ",")


def _eur_es(value: float) -> str:
    return f"{money(value):.2f}".replace(".", ",") + " €"


def _brief_event(e: dict) -> dict:
    return {
        "date": e["date"],
        "product": e.get("product"),
        "amount": e.get("amount"),
        "store": e.get("store"),
        "qty": qty(e.get("qty", 1.0)),
        "unit": e.get("unit") or "ud",
        "source": e.get("source"),
    }


def _purchase_history(conn: sqlite3.Connection, since: str, until: str) -> list[dict]:
    """Historial de compras (recibos aplicados + viajes + gastos con producto).

    Devuelve eventos con date/product/qty/unit/store/amount/source dentro de
    [since, until] (fechas ISO). Evita duplicar el gasto descriptivo de un
    recibo cuyo `parsed_json` ya aporta el item.
    """
    store_names = {int(r["id"]): r["name"] for r in rows(conn.execute(
        "SELECT id, name FROM stores"))}
    receipt_store: dict[int, str | None] = {}
    for r in rows(conn.execute(
            "SELECT receipt_id, store_id FROM expenses "
            "WHERE receipt_id IS NOT NULL AND store_id IS NOT NULL ORDER BY id")):
        rid = int(r["receipt_id"])
        if rid not in receipt_store:
            receipt_store[rid] = store_names.get(int(r["store_id"]))
    events: list[dict] = []
    parsed_by_receipt: dict[int, set[str]] = {}

    def _in_window(day: str | None) -> bool:
        return bool(day and since <= day <= until)

    # 1) Items de recibos aplicados (importes de línea si están; si no qty×price)
    for r in rows(conn.execute(
            "SELECT id, date, created_at, parsed_json FROM receipts "
            "WHERE applied = 1 AND parsed_json IS NOT NULL ORDER BY id")):
        try:
            data = json.loads(r["parsed_json"])
        except (TypeError, ValueError):
            continue
        items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(items, list):
            continue
        day = _parse_day(r["date"] or r["created_at"])
        rid = int(r["id"])
        keys = parsed_by_receipt.setdefault(rid, set())
        for it in items:
            if not isinstance(it, dict):
                continue
            product = clean_name(it.get("product") or "")
            if not product:
                continue
            keys.add(normalize_product_name(product))
            if not _in_window(day):
                continue
            q = it.get("qty", it.get("quantity", 1))
            try:
                q = float(q)
            except (TypeError, ValueError):
                q = 1.0
            if q <= 0:
                q = 1.0
            unit = clean_name(it.get("unit") or "ud") or "ud"
            amount = None
            for key in ("line_total", "amount", "total"):
                if it.get(key) is not None:
                    try:
                        amount = money(float(it[key]))
                        break
                    except (TypeError, ValueError):
                        pass
            if amount is None and it.get("price") is not None:
                try:
                    amount = money(q * float(it["price"]))
                except (TypeError, ValueError):
                    amount = None
            events.append({
                "date": day, "product": product, "qty": q, "unit": unit,
                "store": receipt_store.get(rid), "amount": amount,
                "source": f"receipt:{rid}",
            })

    # 2) Viajes finalizados (trip_items)
    for r in rows(conn.execute(
            "SELECT t.id AS trip_id, t.finished_at, t.store_id, ti.product, "
            "ti.quantity, ti.unit, ti.price FROM trip_items ti "
            "JOIN trips t ON t.id = ti.trip_id ORDER BY t.id, ti.id")):
        day = _parse_day(r["finished_at"])
        product = clean_name(r["product"] or "")
        if not product or not _in_window(day):
            continue
        try:
            q = float(r["quantity"] or 0)
            p = float(r["price"] or 0)
        except (TypeError, ValueError):
            q, p = 0.0, 0.0
        if q <= 0:
            q = 1.0
        events.append({
            "date": day, "product": product, "qty": q,
            "unit": clean_name(r["unit"] or "ud") or "ud",
            "store": store_names.get(int(r["store_id"])) if r["store_id"] else None,
            "amount": money(q * p) if p > 0 else None,
            "source": f"trip:{int(r['trip_id'])}",
        })

    # 3) Gastos activos con descripción (manuales; si no duplican receipt item)
    for r in rows(conn.execute(
            "SELECT e.id, e.description, e.created_at, e.amount, e.receipt_id, "
            "e.store_id, r.date AS receipt_date FROM expenses e "
            "LEFT JOIN receipts r ON r.id = e.receipt_id "
            "WHERE e.status = 'active' AND e.description IS NOT NULL "
            "AND trim(e.description) != '' ORDER BY e.id")):
        product = clean_name(r["description"])
        if not product:
            continue
        rid = int(r["receipt_id"]) if r["receipt_id"] is not None else None
        if rid is not None and normalize_product_name(product) in parsed_by_receipt.get(rid, set()):
            continue
        day = _parse_day(r["receipt_date"] or r["created_at"])
        if not _in_window(day):
            continue
        events.append({
            "date": day, "product": product, "qty": 1.0, "unit": "ud",
            "store": store_names.get(int(r["store_id"])) if r["store_id"] else None,
            "amount": money(r["amount"]),
            "source": f"expense:{int(r['id'])}",
        })
    events.sort(key=lambda e: (e["date"], str(e.get("source") or ""),
                               normalize_product_name(e["product"])))
    return events


def _insight_id(kind: str, key: str) -> str:
    slug = re.sub(r"\s+", "-", key.strip())
    return f"{kind}:{slug}"


def _insight(kind: str, product: str, key: str, evidence: dict,
             action: str, severity: str) -> dict:
    return {
        "id": _insight_id(kind, key),
        "kind": kind,
        "product": product,
        "evidence": evidence,
        "action": " ".join(str(action).splitlines()).strip(),
        "severity": severity,
        "reversible": True,
    }


def _inventory_index(conn: sqlite3.Connection) -> dict[str, dict]:
    """Inventario agrupado por nombre normalizado (suma cantidades)."""
    idx: dict[str, dict] = {}
    for r in rows(conn.execute(
            "SELECT product, quantity, unit, threshold FROM inventory ORDER BY product COLLATE NOCASE")):
        name = clean_name(r["product"] or "")
        key = normalize_product_name(name)
        if not key:
            continue
        entry = idx.get(key)
        if entry is None:
            idx[key] = {
                "product": name, "quantity": float(r["quantity"] or 0),
                "unit": r["unit"] or "ud",
                "thresholds": [r["threshold"]],
            }
        else:
            entry["quantity"] += float(r["quantity"] or 0)
            entry["thresholds"].append(r["threshold"])
    return idx


def _detect_recurring_due(grouped: dict[str, list[dict]], today,
                         today_iso: str) -> list[dict]:
    out: list[dict] = []
    for key in sorted(grouped):
        evs = [e for e in grouped[key] if e["date"] <= today_iso]
        if not evs:
            continue
        evs_sorted = sorted(evs, key=lambda e: (e["date"], str(e.get("source") or "")))
        dates = sorted({e["date"] for e in evs_sorted})
        if len(dates) < 3:
            continue
        parsed = [parse_date(d) for d in dates]
        gaps = [(parsed[i + 1] - parsed[i]).days
                for i in range(len(parsed) - 1)]
        if not gaps or any(g <= 0 for g in gaps):
            continue
        mean = sum(gaps) / len(gaps)
        dev = statistics.pstdev(gaps) / mean if mean > 0 else 1.0
        if mean <= 0 or dev >= 0.5:  # desviación < 50 %
            continue
        last = parsed[-1]
        days_since = (today - last).days
        if days_since < mean:
            continue  # aún no toca
        display = key
        purchases = [_brief_event(e) for e in evs_sorted if e["date"] in dates]
        avg_txt = _fmt_num(round(mean, 2))
        action = (f"Compraste {display} cada ~{avg_txt} días; la última hace "
                  f"{days_since} días → añadir a la cesta")
        severity = "warn" if days_since >= 1.5 * mean else "info"
        evidence = {
            "dates": dates,
            "purchases": purchases,
            "observations": len(dates),
            "interval_days": gaps,
            "avg_interval_days": round(mean, 2),
            "deviation_pct": round(dev * 100.0, 2),
            "last_purchase": last.isoformat(),
            "days_since_last": days_since,
        }
        out.append(_insight("recurring_due", display, key, evidence,
                            action, severity))
    return out


def _detect_threshold_suggest(conn: sqlite3.Connection, grouped: dict[str, list[dict]],
                              inv_idx: dict[str, dict]) -> list[dict]:
    out: list[dict] = []
    global_threshold = _float_setting(conn, "low_stock_threshold")
    for key in sorted(grouped):
        inv = inv_idx.get(key)
        if not inv:
            continue
        explicit = [float(t) for t in inv.get("thresholds", []) if t is not None]
        if explicit:
            current = max(explicit)
            source = "product"
        else:
            current = float(global_threshold)
            source = "global"
        if inv["quantity"] <= current:
            continue  # stock actual ya en/bajo umbral → no aplica
        inv_canon = canonical_unit(inv["unit"])
        evs = sorted(grouped[key], key=lambda e: (e["date"], str(e.get("source") or "")))
        evs_unit = [e for e in evs if canonical_unit(e.get("unit") or "ud") == inv_canon]
        if not evs_unit:
            continue
        # ventana deslizante de 14 días con >=3 compras (fechas inclusive)
        best_window: list[dict] = []
        for i, e in enumerate(evs_unit):
            start = parse_date(e["date"])
            end = (start + timedelta(days=14)).isoformat()
            window = [x for x in evs_unit if e["date"] <= x["date"] <= end]
            if len(window) < 3:
                continue
            if (len(window) > len(best_window)
                    or (len(window) == len(best_window)
                        and window and best_window
                        and window[0]["date"] >= best_window[0]["date"])):
                best_window = window
        if len(best_window) < 3:
            continue
        qties = []
        for x in best_window:
            try:
                q = float(x.get("qty") or 0)
            except (TypeError, ValueError):
                q = 0.0
            qties.append(q if q > 0 else 1.0)
        total_q = sum(qties)
        avg_q = total_q / len(qties)
        proposed = max(1, math.ceil(avg_q * 1.5))
        if proposed <= current:
            continue
        display = key
        dates = [x["date"] for x in best_window]
        action = (f"Quizá el umbral de {display} debería ser {proposed:g} "
                  f"{inv['unit']} (compras {len(best_window)} veces en 14 días "
                  f"y el stock no baja del umbral actual)")
        evidence = {
            "dates": dates,
            "purchases": [_brief_event(x) for x in best_window],
            "window_days": 14,
            "purchase_count": len(best_window),
            "total_qty": qty(total_q),
            "avg_qty": round(avg_q, 2),
            "unit": inv["unit"],
            "inventory_qty": qty(inv["quantity"]),
            "current_threshold": current,
            "threshold_source": source,
            "proposed_threshold": proposed,
        }
        out.append(_insight("threshold_suggest", display, key, evidence,
                            action, "info"))
    return out


def _detect_price_watch_suggest(conn: sqlite3.Connection) -> list[dict]:
    active_watch_keys: set[str] = set()
    for r in rows(conn.execute(
            "SELECT product FROM price_watches WHERE active = 1")):
        k = normalize_product_name(r["product"])
        if k:
            active_watch_keys.add(k)
    # historial de precios por producto normalizado → ofertas por tienda
    by_key: dict[str, dict[str, dict]] = {}
    display: dict[str, str] = {}
    for r in rows(conn.execute(
            "SELECT s.name AS store, p.store_id, p.product, p.price, p.unit, "
            "p.size, p.unit_price, p.updated_at FROM prices p "
            "JOIN stores s ON s.id = p.store_id ORDER BY p.store_id")):
        key = normalize_product_name(r["product"])
        if not key:
            continue
        unit_code, canon, factor = normalize_unit(r["unit"] or "")
        up = r["unit_price"]
        if up is None:
            up = round(float(r["price"]) / (float(r["size"] or 1) * factor), 4)
        offer = {
            "store": r["store"], "store_id": int(r["store_id"]),
            "price": money(r["price"]), "unit": canon,
            "unit_price": round(float(up), 4), "updated_at": r["updated_at"],
        }
        group = by_key.setdefault(key, {})
        display.setdefault(key, r["product"])
        # si un producto tuviera precios en varias unidades, agrupa por unidad
        # dominante más abajo; aquí guardamos por (canon, tienda) en lista
        group.setdefault(canon, []).append(offer)
    # normalizamos estructura: por producto, elegir unidad canónica dominante
    out: list[dict] = []
    for key in sorted(by_key):
        if key in active_watch_keys:
            continue
        units: dict[str, list[dict]] = {}
        raw = by_key[key]
        # by_key[key] tiene formato {canon: [offers...]} por el setdefault previo
        for canon, val in raw.items():  # type: ignore[union-attr]
            if isinstance(val, list):
                units[canon] = val
        if not units:
            continue
        canon = sorted(units, key=lambda u: (
            -len(units[u]), {"kg": 0, "l": 1, "ud": 2}.get(u, 9), u))[0]
        offers = units[canon]
        if len(offers) < 2:
            continue
        prices = [float(o["unit_price"]) for o in offers]
        lo, hi = min(prices), max(prices)
        if lo <= 0:
            continue
        spread = round((hi - lo) / lo * 100.0, 2)
        if spread <= 15.0:
            continue
        ordered = sorted(offers, key=lambda o: (
            float(o["unit_price"]), float(o["price"]), int(o["store_id"])))
        best = ordered[0]
        as_of_raw = max((o.get("updated_at") or "") for o in offers)
        as_of = as_of_raw.replace(" ", "T") if as_of_raw else None
        ph_rows = sum(1 for r in rows(conn.execute(
            "SELECT product FROM price_history"))
            if normalize_product_name(r["product"]) == key)
        prod = key
        action = (f"Crea un price watch para {prod} (mejor valor actual: "
                  f"{best['store']}, {_eur_es(best['unit_price'])}/{canon}; "
                  f"rango {_fmt_num(lo)}–{_eur_es(hi)}/{canon}, "
                  f"+{_fmt_num(spread)} %)")
        evidence = {
            "dates": [o.get("updated_at") for o in offers],
            "prices": [{k2: o[k2] for k2 in ("store", "price", "unit",
                                            "unit_price", "updated_at")}
                       for o in ordered],
            "spread_pct": spread,
            "min_unit_price": round(lo, 4),
            "max_unit_price": round(hi, 4),
            "best": {"store": best["store"], "unit": canon,
                     "price_per_unit": best["unit_price"]},
            "as_of": as_of,
            "price_history_rows": ph_rows,
        }
        out.append(_insight("price_watch_suggest", prod, key, evidence,
                            action, "info"))
    return out


def _detect_goal_drift(conn: sqlite3.Connection, on: str) -> list[dict]:
    from . import goals as goals_svc
    out: list[dict] = []
    for goal in goals_svc.list_goals(conn):
        if goal.get("period") != "month":
            continue
        prog = goals_svc.goal_progress(conn, goal, on=on)
        fc = prog.get("forecast") or {}
        if fc.get("forecast_status") != "over":
            continue
        if fc.get("source") == "insufficient":
            continue
        projected = fc.get("projected_month_total")
        if projected is None:
            continue
        name = goal["name"]
        key = normalize_product_name(name)
        action = (f'Objetivo "{name}" en riesgo: proyectado ~{_eur_es(projected)} '
                  f'vs {_eur_es(goal["target_amount"])} ({_fmt_num(fc.get("projected_pct") or 0)} %) '
                  f'→ revisa grocerclaw goal projection')
        evidence = {
            "dates": [fc.get("period_start"), fc.get("period_end"), on],
            "goal": name,
            "category": goal.get("category"),
            "period_start": fc.get("period_start"),
            "period_end": fc.get("period_end"),
            "on": on,
            "target_amount": money(goal["target_amount"]),
            "spent": money(prog["spent"]),
            "last7_total": fc.get("last7_total"),
            "pace_avg_7d": fc.get("pace_avg_7d"),
            "projected_month_total": projected,
            "projected_pct": fc.get("projected_pct"),
            "forecast_status": fc.get("forecast_status"),
            "source": fc.get("source"),
            "days_left": fc.get("days_left"),
        }
        out.append(_insight("goal_drift", name, key, evidence, action, "warn"))
    return out


def insights(conn: sqlite3.Connection, on: str | None = None,
             window_days: int = 90) -> dict:
    """Insights accionables SOLO-PROPUESTA (T50; nunca aplican cambios).

    Detecta sobre los últimos `window_days` (~90) días:
    - `recurring_due`: ≥3 compras (fechas distintas), desviación de
      intervalos <50 % y ya toca reponer.
    - `threshold_suggest`: ≥3 compras en una ventana de 14 días y stock
      actual por encima del umbral (nunca bajo) → umbral propuesto.
    - `price_watch_suggest`: ≥2 tiendas en la misma unidad canónica,
      dispersión >15 % y sin watch activo.
    - `goal_drift`: objetivo mensual con proyección > objetivo (datos
      suficientes) → puntero a `goal projection`.
    Cada insight: {id, kind, product, evidence, action, severity,
    reversible}. Orden determinista: warn antes que info, luego id.
    """
    today = parse_date(on)
    today_iso = today.isoformat()
    window = max(1, int(window_days))
    since = (today - timedelta(days=window)).isoformat()
    events = _purchase_history(conn, since, today_iso)
    grouped: dict[str, list[dict]] = {}
    for ev in events:
        key = normalize_product_name(ev["product"])
        if not key:
            continue
        grouped.setdefault(key, []).append(ev)
    inv_idx = _inventory_index(conn)
    items: list[dict] = []
    items.extend(_detect_recurring_due(grouped, today, today_iso))
    items.extend(_detect_threshold_suggest(conn, grouped, inv_idx))
    items.extend(_detect_price_watch_suggest(conn))
    items.extend(_detect_goal_drift(conn, today_iso))
    by_id: dict[str, dict] = {}
    for it in items:
        by_id.setdefault(it["id"], it)
    ordered = sorted(by_id.values(), key=lambda i: (
        {"warn": 0, "info": 1}.get(i["severity"], 2), i["id"]))
    by_kind: dict[str, int] = {}
    for it in ordered:
        by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1
    return {
        "date": today_iso,
        "window_days": window,
        "insights": ordered,
        "count": len(ordered),
        "by_kind": by_kind,
        "read_only": True,
        "applied": False,
        "proposals_only": True,
    }


def format_insights_table(result: dict) -> str:
    """Tabla legible de `suggest insights --table` (propuestas, sin aplicar)."""
    lines = [f"Insights ({result.get('date')}, últimos {result.get('window_days')} días) "
             f"· {result.get('count', 0)} propuesta(s) · solo lectura"]
    if not result.get("insights"):
        lines.append("Sin insights detectados con los datos actuales.")
        return "\n".join(lines)
    lines.append(f"{'severidad':<7} {'tipo':<20} {'producto':<18} acción")
    for it in result.get("insights", []):
        action = str(it.get("action") or "")
        if len(action) > 110:
            action = action[:109].rstrip() + "…"
        lines.append(f"{it.get('severity',''):<7} {it.get('kind',''):<20} "
                     f"{str(it.get('product',''))[:18]:<18} {action}")
    lines.append("Propuestas: NO se aplica ningún cambio sin confirmación del usuario.")
    return "\n".join(lines)
