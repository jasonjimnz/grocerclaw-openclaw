"""Alertas proactivas: stock bajo, caducidad próxima y presupuesto/objetivos."""
from __future__ import annotations

import sqlite3
from datetime import timedelta

from . import goals as goals_svc
from .core import money, parse_date, qty, rows
from .categorize import normalize_product, _product_keys
from .settings import bool_setting, float_setting, int_setting
from .suggest import insights as list_insights
from .suggest import suggestion_for
from .stores import best_prices, price_changes


_SEVERITY_RANK = {"critical": 0, "warning": 1, "info": 2}


def _stores_catalog(conn: sqlite3.Connection) -> dict[str, dict]:
    """Mapa clave normalizada de producto → {stores: [...], best_price: {...}}."""
    catalog: dict[str, dict] = {}
    for r in rows(conn.execute(
            "SELECT s.name AS store, p.product, p.price FROM prices p "
            "JOIN stores s ON s.id = p.store_id ORDER BY s.name COLLATE NOCASE")):
        stores = set()
        for key in _product_keys(r["product"]):
            entry = catalog.setdefault(key, {"stores": set(), "best_price": None})
            entry["stores"].add(r["store"])
            price = money(r["price"])
            bp = entry["best_price"]
            if bp is None or price < bp["price"]:
                entry["best_price"] = {"store": r["store"], "price": price}
    for entry in catalog.values():
        entry["stores"] = sorted(entry["stores"], key=str.casefold)
    return catalog


def low_stock(conn: sqlite3.Connection, threshold: float | None = None,
              show_info: bool | None = None) -> list[dict]:
    """Stock bajo con severidad, agrupación y orden (T29).

    - ``critical``: qty == 0 (agotado; 0 o menos).
    - ``warning``: 0 < qty <= ``low_stock_threshold``.
    - ``info``: qty > umbral (hay stock; «comprar pronto»), solo se incluye si
      ``low_stock_show_info`` está activo (default false).

    Agrupa filas de inventario con el mismo nombre normalizado (sin acentos,
    singular/plural simple) en una sola alerta con ``stores`` (tiendas donde
    hay precio de referencia) y ``best_price``. Orden: critical → warning →
    info, y dentro de cada severidad por cantidad ascendente y producto.
    """
    limit = float_setting(conn, "low_stock_threshold") if threshold is None else float(threshold)
    include_info = bool_setting(conn, "low_stock_show_info") if show_info is None else bool(show_info)
    catalog = _stores_catalog(conn)
    groups: dict[str, dict] = {}
    for r in rows(conn.execute(
            "SELECT product, quantity, unit, threshold FROM inventory "
            "ORDER BY product COLLATE NOCASE")):
        name = r["product"]
        key = normalize_product(name) or str(name).casefold()
        q = qty(r["quantity"])
        entry = groups.get(key)
        if entry is None:
            entry = {"product": name, "quantity": q, "unit": r["unit"],
                     "products": [name],
                     "thresholds": [r.get("threshold")]}
            groups[key] = entry
        else:
            entry["quantity"] = qty(entry["quantity"] + q)
            entry["thresholds"].append(r.get("threshold"))
            if name not in entry["products"]:
                entry["products"].append(name)
    out: list[dict] = []
    for key, g in groups.items():
        quantity = g["quantity"]
        explicit = [float(t) for t in g.get("thresholds", []) if t is not None]
        if explicit:
            eff_limit = max(explicit)
            threshold_source = "product"
            if eff_limit == 0:
                continue  # T35: umbral 0 = nunca avisa (ni agotado)
        else:
            eff_limit = limit
            threshold_source = "global"
        if quantity <= 0:
            severity = "critical"
        elif quantity <= eff_limit:
            severity = "warning"
        else:
            severity = "info"
        if severity == "info" and not include_info:
            continue
        meta = catalog.get(key)
        if meta is None:
            # busca por variantes de los nombres agrupados
            for alt in _product_keys(g["product"]):
                if alt in catalog:
                    meta = catalog[alt]
                    break
        stores = list(meta["stores"]) if meta else []
        best_price = meta["best_price"] if meta else None
        if severity == "critical":
            message = f"Se acabó {g['product']} (0 {g['unit']})"
        elif severity == "warning":
            message = f"Queda poco {g['product']}: {quantity} {g['unit']} (umbral {eff_limit})"
        else:
            message = f"Stock de {g['product']}: {quantity} {g['unit']} (comprar pronto si se va a necesitar)"
        if best_price:
            message += f"; en {best_price['store']} cuesta {best_price['price']:.2f} €"
        out.append({
            "type": "low_stock",
            "severity": severity,
            "product": g["product"],
            "quantity": quantity,
            "unit": g["unit"],
            "threshold": eff_limit,
            "threshold_source": threshold_source,
            "stores": stores,
            "best_price": best_price,
            "message": message,
        })
    out.sort(key=lambda a: (_SEVERITY_RANK[a["severity"]], a["quantity"],
                            str(a["product"]).casefold()))
    return out


def expiring(conn: sqlite3.Connection, on: str | None = None,
             expiry_days: int | None = None) -> list[dict]:
    days = int(float_setting(conn, "expiry_days")) if expiry_days is None else int(expiry_days)
    today = parse_date(on)
    cutoff = (today + timedelta(days=days)).isoformat()
    out: list[dict] = []
    for r in rows(conn.execute(
            "SELECT product, quantity, unit, expires_on FROM inventory "
            "WHERE expires_on IS NOT NULL AND date(expires_on) <= date(?) "
            "ORDER BY date(expires_on) ASC, product COLLATE NOCASE", (cutoff,))):
        exp = parse_date(r["expires_on"])
        delta = (exp - today).days
        severity = "critical" if delta < 0 else "warning"
        if delta < 0:
            message = f"{r['product']} caducó hace {-delta} días ({r['expires_on']})"
        elif delta == 0:
            message = f"{r['product']} caduca hoy ({r['expires_on']})"
        else:
            message = f"{r['product']} caduca en {delta} días ({r['expires_on']})"
        out.append({
            "type": "expiring",
            "severity": severity,
            "product": r["product"],
            "quantity": qty(r["quantity"]),
            "unit": r["unit"],
            "expires_on": r["expires_on"],
            "days_left": delta,
            "suggestion": suggestion_for(delta),
            "message": message,
        })
    return out


def budget(conn: sqlite3.Connection, on: str | None = None) -> list[dict]:
    """Alertas de presupuesto/objetivos con umbrales configurables (F1).

    - ``budget_warn_pct`` (default 75): aviso (severity ``warning``).
    - ``budget_crit_pct`` (default 90): crítico (severity ``critical``).
    - superado (>100 %): crítico con mensaje de exceso.
    """
    warn_pct = float_setting(conn, "budget_warn_pct")
    crit_pct = float_setting(conn, "budget_crit_pct")
    out: list[dict] = []
    for g in goals_svc.status(conn, on):
        pct = float(g["pct"])
        exceeded = g["status"] == "exceeded" or pct > 100.0
        if exceeded:
            severity = "critical"
            over = money(g["spent"] - g["target_amount"])
            message = (f"Objetivo '{g['name']}' superado: {g['spent']:.2f} € de "
                       f"{g['target_amount']:.2f} € (+{over:.2f} €, {pct}%)")
        elif pct >= crit_pct:
            severity = "critical"
            message = (f"Objetivo '{g['name']}' al {pct}% (umbral crítico {crit_pct:g}%): "
                       f"{g['spent']:.2f} € de {g['target_amount']:.2f} € "
                       f"(quedan {g['remaining']:.2f} €)")
        elif pct >= warn_pct:
            severity = "warning"
            message = (f"Objetivo '{g['name']}' al {pct}% (umbral aviso {warn_pct:g}%): "
                       f"{g['spent']:.2f} € de {g['target_amount']:.2f} € "
                       f"(quedan {g['remaining']:.2f} €)")
        else:
            continue
        item = {
            "type": "budget",
            "severity": severity,
            "goal": g["name"],
            "period": g["period"],
            "category": g["category"],
            "parent": g.get("parent"),
            "breakdown": g.get("breakdown", []),
            "spent": g["spent"],
            "target_amount": g["target_amount"],
            "remaining": g["remaining"],
            "pct": pct,
            "status": g["status"],
            "message": message,
            "warn_pct": warn_pct,
            "crit_pct": crit_pct,
        }
        if g["period"] == "month":
            item["left_to_spend"] = g.get("left_to_spend")
            item["pace_daily"] = g.get("pace_daily")
            item["days_left"] = g.get("days_left")
        out.append(item)
    return out


def _frequent_products(conn: sqlite3.Connection) -> set[str]:
    """Productos frecuentes: presentes en inventario o en la lista actual."""
    names = {str(r["product"]).casefold() for r in rows(conn.execute(
        "SELECT product FROM inventory"))}
    names |= {str(r["product"]).casefold() for r in rows(conn.execute(
        "SELECT product FROM cart"))}
    return names


def price_change(conn: sqlite3.Connection,
                 pct: float | None = None) -> list[dict]:
    """Alertas de cambio de precio en productos frecuentes (F4).

    Umbral configurable con el setting ``price_alert_pct`` (default 10):
    avisa si el último precio de una tienda subió o bajó al menos ese %.
    """
    threshold = float_setting(conn, "price_alert_pct") if pct is None else float(pct)
    frequent = _frequent_products(conn)
    out: list[dict] = []
    for c in price_changes(conn, min_pct=threshold):
        if str(c["product"]).casefold() not in frequent:
            continue
        up = c["direction"] == "up"
        verb = "subió" if up else "bajó"
        pct_abs = abs(c["change_pct"])
        message = (f"El precio de {c['product']} en {c['store']} {verb} un "
                   f"{pct_abs}% ({c['previous_price']:.2f} € → {c['price']:.2f} €)")
        out.append({
            "type": "price_change",
            "severity": "warning" if up else "info",
            "product": c["product"],
            "store": c["store"],
            "previous_price": c["previous_price"],
            "price": c["price"],
            "delta": c["delta"],
            "change_pct": c["change_pct"],
            "direction": c["direction"],
            "at": c["at"],
            "message": message,
        })
    return out


def price_alerts(conn: sqlite3.Connection) -> list[dict]:
    """Alertas de `price watch` disparadas (T49): watches activos con
    `last_triggered_at` (info, reversible=false)."""
    out: list[dict] = []
    for r in rows(conn.execute(
            "SELECT * FROM price_watches WHERE active = 1 "
            "AND last_triggered_at IS NOT NULL ORDER BY id")):
        price = r.get("last_price")
        store = r.get("last_store") or r.get("store")
        op_txt = "<" if r["operator"] == "lt" else ">"
        th = money(r["threshold"])
        msg = (f"Alerta de precio: {r['product']} en {store} a "
               f"{money(price):.2f} € ({op_txt} {th:.2f} €)")
        out.append({
            "type": "price_alert",
            "severity": "info",
            "product": r["product"],
            "store": store,
            "watch_store": r.get("store"),
            "operator": r["operator"],
            "threshold": th,
            "price": money(price) if price is not None else None,
            "triggered_at": r["last_triggered_at"],
            "watch_id": r["id"],
            "reversible": False,
            "message": msg,
        })
    return out


def alerts(conn: sqlite3.Connection, on: str | None = None,
           threshold: float | None = None,
           expiry_days: int | None = None,
           limit: int | None = None) -> dict:
    """Alertas activas. ``low_stock`` se limita a ``limit`` filas (default:
    setting ``low_stock_limit``=10; 0 = sin límite) y se informa de ``omitted``.
    """
    stock_all = low_stock(conn, threshold)
    limit_val = int_setting(conn, "low_stock_limit", 10) if limit is None else int(limit)
    if limit_val > 0:
        stock = stock_all[:limit_val]
    else:
        stock = stock_all
    omitted = max(0, len(stock_all) - len(stock))
    sev_counts = {"critical": 0, "warning": 0, "info": 0}
    for a in stock_all:
        sev_counts[a["severity"]] = sev_counts.get(a["severity"], 0) + 1
    exp = expiring(conn, on, expiry_days)
    bud = budget(conn, on)
    prices = price_change(conn)
    pa = price_alerts(conn)
    # T51: riesgo de objetivo mensual según `goal projection`
    proj = goals_svc.projection(conn, on=on)
    goal_drifts = []
    for p in proj.get("goals", []):
        if p.get("variance_pct", 0) <= 0:
            continue
        goal_drifts.append({
            "type": "goal_drift",
            "kind": "goal_drift",
            "severity": "warn",
            "goal": p["name"],
            "goal_name": p["name"],
            "product": p["name"],
            "projected": p["projected"],
            "current": p["current"],
            "goal_amount": p["goal"],
            "target_amount": p["goal"],
            "variance": p["variance"],
            "variance_pct": p["variance_pct"],
            "pace_weekly": p["pace_weekly"],
            "confidence": p["confidence"],
            "pace_basis": p["pace_basis"],
            "as_of": p["as_of"],
            "message": (f"Objetivo '{p['name']}' se proyecta a "
                        f"{p['projected']:.2f} € vs {p['goal']:.2f} € "
                        f"({'+' if p['variance_pct'] > 0 else ''}{p['variance_pct']}%)"),
        })
    ins_res = list_insights(conn, on=on)
    ins = []
    for it in ins_res["insights"]:
        ins.append({
            "type": "insight",
            "kind": "insight",
            "insight_kind": it["kind"],
            "id": it["id"],
            "severity": it["severity"],
            "product": it["product"],
            "evidence": it["evidence"],
            "action": it["action"],
            "reversible": it["reversible"],
            "message": it["action"],
        })
    items = stock + exp + bud + prices + pa + goal_drifts + ins
    return {
        "date": parse_date(on).isoformat(),
        "alerts": items,
        "count": len(items),
        "counts": {"low_stock": len(stock), "expiring": len(exp),
                   "budget": len(bud), "price_change": len(prices),
                   "price_alert": len(pa), "goal_drift": len(goal_drifts),
                   "insight": len(ins)},
        "omitted": omitted,
        "low_stock_total": len(stock_all),
        "low_stock_by_severity": sev_counts,
        "low_stock_limit": limit_val,
        "low_stock_show_info": bool_setting(conn, "low_stock_show_info"),
    }
