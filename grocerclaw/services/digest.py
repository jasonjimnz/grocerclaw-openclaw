"""Digest matinal proactivo (T24): un solo mensaje con el estado del hogar.

Secciones (solo se incluyen si tienen datos; nunca se pinta «—»):
1. ``budget``    — presupuesto mensual global (F1): gastado, restante, ritmo/día.
2. ``expiring``  — items que caducan en <7 días (con fecha y días restantes).
3. ``week``      — gasto de la semana en curso y Δ vs semana anterior (F3).
4. ``low_stock`` — top-3 de stock bajo (y total de productos en stock bajo).

Solo groceries (sin suscripciones/recurrentes: fuera de scope). El digest es
**informativo**: no ejecuta acciones. Cada línea del texto mide <300
caracteres; el mensaje completo va en ``text``.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import timedelta
from pathlib import Path

from . import alerts as alerts_svc
from . import flyers as flyers_svc
from . import goals as goals_svc
from . import inventory as inventory_svc
from . import llm_cost as llm_cost_svc
from . import recipes as recipes_svc
from . import reports as reports_svc
from . import suggest as suggest_svc
from .core import money, parse_date, qty, week_bounds

MAX_SECTION_CHARS = 300
MONTHS_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
             "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def _eur(value: float) -> str:
    return f"{money(value):.2f}".replace(".", ",") + " €"


def _num(value: float) -> str:
    txt = f"{qty(value):.3f}".rstrip("0").rstrip(".")
    return (txt or "0").replace(".", ",")


def _pct(value: float | None) -> str:
    if value is None:
        return "s/d"
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " %"


def _short_date(iso_date: str) -> str:
    d = parse_date(iso_date)
    return f"{d.day:02d}/{d.month:02d}"


def _clip(line: str) -> str:
    """Recorta una sección a <300 caracteres (con …) sin partir a lo bruto."""
    if len(line) < MAX_SECTION_CHARS:
        return line
    cut = line[:MAX_SECTION_CHARS - 2].rstrip()
    if " · " in cut:
        cut = cut.rsplit(" · ", 1)[0]
    return cut + " …"


def _days_text(days: int) -> str:
    if days < 0:
        return f"caducó hace {-days} días"
    if days == 0:
        return "caduca hoy"
    if days == 1:
        return "caduca mañana"
    return f"caduca en {days} días"


def _load_pil():
    """Import perezoso de PIL (Pillow) para que el digest funcione sin ella."""
    from PIL import Image, ImageDraw, ImageFont
    return Image, ImageDraw, ImageFont


def _pil_available() -> bool:
    try:
        _load_pil()
        return True
    except Exception:
        return False


def _default_chart_path() -> Path:
    env = (os.environ.get("GROCERCLAW_CHART_PATH") or "").strip()
    if env:
        return Path(env).expanduser()
    return Path.home() / ".grocerclaw" / "digest_chart.png"


def weekly_spend(conn: sqlite3.Connection, on: str | None = None,
                 weeks: int = 8) -> list[dict]:
    """Gasto semanal activo (últimas N semanas, orden cronológico).

    Usa la fecha de compra efectiva (`reports.EXPENSE_DATE`, igual que
    informes/anomalías); incluye la semana en curso (lunes-domingo de `on`) y
    las N-1 anteriores. Solo `expenses.status='active'`.
    """
    try:
        n_weeks = int(weeks)
    except (TypeError, ValueError):
        raise ValueError("weeks debe ser un entero >= 1") from None
    if n_weeks < 1:
        raise ValueError("weeks debe ser >= 1")
    today = parse_date(on)
    ws_str, _we_str = week_bounds(today)
    cur_start = parse_date(ws_str)
    series: list[dict] = []
    for i in range(n_weeks - 1, -1, -1):
        ws = cur_start - timedelta(days=7 * i)
        we = ws + timedelta(days=6)
        row = conn.execute(
            "SELECT COALESCE(SUM(e.amount), 0) FROM expenses e "
            "WHERE e.status = 'active' AND "
            f"{reports_svc.EXPENSE_DATE} BETWEEN date(?) AND date(?)",
            (ws.isoformat(), we.isoformat())).fetchone()
        total = money(row[0] if row else 0.0)
        series.append({
            "week_start": ws.isoformat(),
            "week_end": we.isoformat(),
            "label": ws.strftime("%d/%m"),
            "total": total,
        })
    return series


def _chart_font(ImageFont, size: int, bold: bool = False):
    """DejaVuSans si existe; si no, la fuente por defecto de PIL."""
    names = (["DejaVuSans-Bold.ttf", "DejaVuSans.ttf"] if bold
             else ["DejaVuSans.ttf"])
    paths = [n for n in names]
    for n in names:
        paths.append(f"/usr/share/fonts/truetype/dejavu/{n}")
        paths.append(f"/usr/share/fonts/dejavu/{n}")
    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def _render_chart(series: list[dict], path: Path, mean: float) -> None:
    """PNG 720×320: barras azul #3B82F6 + media naranja #F59E0B."""
    Image, ImageDraw, ImageFont = _load_pil()
    width, height = 720, 320
    bg = (248, 250, 252)
    text_color = (31, 41, 55)
    blue = (59, 130, 246)      # #3B82F6
    orange = (245, 158, 11)    # #F59E0B
    grid = (226, 232, 240)
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    title_font = _chart_font(ImageFont, 16, bold=True)
    font = _chart_font(ImageFont, 14)
    small = _chart_font(ImageFont, 11)
    last_week = series[-1]["week_start"] if series else ""
    title = f"Gasto semanal · semana: {last_week} ({len(series)} sem)"
    mean_txt = f"media: {mean:.2f} €/sem"
    if title_font is not None:
        draw.text((20, 12), title, fill=text_color, font=title_font)
    else:
        draw.text((20, 12), title, fill=text_color)
    if font is not None:
        draw.text((20, 36), mean_txt, fill=orange, font=font)
    else:
        draw.text((20, 36), mean_txt, fill=orange)
    left, right, top, bottom = 52, width - 24, 74, height - 44
    max_val = max([float(s["total"]) for s in series] + [float(mean), 1.0])
    # marco/eje
    draw.rectangle([left, top, right, bottom], outline=grid)
    n = len(series) or 1
    slot = (right - left) / n
    bar_w = max(6.0, slot * 0.58)
    for i, s in enumerate(series):
        cx = left + slot * (i + 0.5)
        x0 = int(round(cx - bar_w / 2))
        x1 = int(round(cx + bar_w / 2))
        h = int(round((float(s["total"]) / max_val) * (bottom - top)))
        y0 = bottom - h
        if x1 <= x0:
            x1 = x0 + 1
        if h <= 0:
            y0 = bottom - 1
        draw.rectangle([x0, y0, x1, bottom], fill=blue)
        label = str(s.get("label") or "")
        if small is not None:
            draw.text((x0, bottom + 8), label, fill=text_color, font=small)
        else:
            draw.text((x0, bottom + 8), label, fill=text_color)
    # línea de media (naranja, discontinua)
    y_mean = bottom - int(round((float(mean) / max_val) * (bottom - top)))
    x = left
    while x < right:
        x2 = min(x + 12, right)
        draw.line([(x, y_mean), (x2, y_mean)], fill=orange, width=3)
        x += 20
    legend = f"media: {mean:.2f} €/sem"
    if small is not None:
        draw.text((right - 138, max(top, y_mean - 20)), legend,
                  fill=orange, font=small)
    else:
        draw.text((right - 138, max(top, y_mean - 20)), legend, fill=orange)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")


def morning(conn: sqlite3.Connection, on: str | None = None, top: int = 3,
            chart: bool = False, chart_path: str | Path | None = None,
            weeks: int = 8, ical_path: str | Path | None = None) -> dict:
    """Construye el digest matinal del día `on` (default hoy).

    T61: `--chart [PNG]` añade gráfico semanal (PIL opcional) sin cambiar el
    contenido (`text`/`sections`/`count`) y añade `ical`/`chart`/`warnings` a
    la salida JSON. Sin PIL → warning `chart_unavailable` y digest igual.
    """
    today = parse_date(on)
    try:
        n_weeks = int(weeks)
    except (TypeError, ValueError):
        raise ValueError("weeks debe ser un entero >= 1") from None
    if n_weeks < 1:
        raise ValueError("weeks debe ser >= 1")
    top = max(1, int(top or 3))
    sections: list[str] = []
    lines: list[str] = []
    out: dict = {"date": today.isoformat()}

    # 1) Presupuesto mensual global (F1)
    goal = goals_svc.global_monthly_goal(conn)
    if goal:
        prog = goals_svc.goal_progress(conn, goal, on=today)
        month_name = MONTHS_ES[today.month - 1]
        budget = {
            "goal": prog["name"],
            "parent": prog.get("parent"),
            "breakdown": prog.get("breakdown", []),
            "month": today.strftime("%Y-%m"),
            "target_amount": prog["target_amount"],
            "spent": prog["spent"],
            "left_to_spend": prog["left_to_spend"],
            "pace_daily": prog["pace_daily"],
            "days_left": prog["days_left"],
            "pct": prog["pct"],
            "status": prog["status"],
            "forecast": prog.get("forecast"),
        }
        out["budget"] = budget
        sections.append("budget")
        line = (f"📊 Presupuesto {prog['name']} ({month_name}): gastado "
                f"{_eur(prog['spent'])} de {_eur(prog['target_amount'])} "
                f"({_pct(prog['pct'])}) · queda {_eur(prog['left_to_spend'])} · "
                f"ritmo {_eur(prog['pace_daily'])}/día ({prog['days_left']} días)")
        lines.append(_clip(line))
        fc = prog.get("forecast")
        if fc:
            if fc.get("forecast_status") == "insufficient":
                lines.append(_clip("📈 Proyección: sin datos suficientes todavía"))
            else:
                fuente = ("ritmo 7 días" if fc.get("source") == "pace_7d"
                          else "ritmo F1, sin gasto 7 días")
                label = {"ok": "OK", "at_risk": "ARRIESGADO", "over": "SUPERADO",
                         "insufficient": "SIN DATOS"}.get(fc.get("forecast_status"), "?")
                lines.append(_clip(
                    f"📈 Proyección: ~{_eur(fc['projected_month_total'])} "
                    f"({fuente}) → {label}"))

    # 1b) Riesgo de objetivo mensual (T51 goal projection) — solo variance>0
    proj = goals_svc.projection(conn, on=today)
    risks = [p for p in proj.get("goals", []) if p.get("variance_pct", 0) > 0]
    if risks:
        out["goal_risk"] = {
            "items": risks,
            "count": len(risks),
            "month": proj.get("month"),
            "as_of": proj.get("as_of"),
        }
        sections.append("goal_risk")
        for p in risks:
            var_txt = ("+" if p["variance_pct"] > 0 else "") + _pct(p["variance_pct"])
            lines.append(_clip(
                f"⚠️ Riesgo objetivo {p['name']}: proyectado {_eur(p['projected'])} "
                f"vs {_eur(p['goal'])} ({var_txt}; confianza {p['confidence']})"))

    # 2) Caducidades próximas (< 7 días, incluye ya caducados)
    exp_all = alerts_svc.expiring(conn, on=today, expiry_days=7)
    exp_soon = [a for a in exp_all if a["days_left"] < 7]
    if exp_soon:
        items = []
        lines.append(_clip("⏳ Caducan pronto:"))
        for a in exp_soon:
            sug = a.get("suggestion") or ""
            items.append({
                "product": a["product"], "quantity": a["quantity"],
                "unit": a["unit"], "expires_on": a["expires_on"],
                "days_left": a["days_left"], "severity": a["severity"],
                "suggestion": sug,
            })
            days_txt = _days_text(a["days_left"])
            line = (f"   • {a['product']} ({_num(a['quantity'])} {a['unit']}, "
                    f"{days_txt} · {_short_date(a['expires_on'])})")
            if sug:
                line += f": {sug}"
            lines.append(_clip(line))
        out["expiring"] = {"items": items, "count": len(items)}
        sections.append("expiring")

    # 3) Gasto de la semana y Δ vs semana anterior (F3, fecha de compra)
    week_full = reports_svc.report_week(conn, on=today, top=1)
    comp = week_full["comparison"]
    if week_full["total"] > 0 or comp["previous_total"] > 0:
        week = {
            "since": week_full["since"], "until": week_full["until"],
            "total": week_full["total"], "count": week_full["count"],
            "previous_total": comp["previous_total"],
            "previous_count": comp["previous_count"],
            "delta": comp["delta"], "delta_pct": comp["delta_pct"],
            "direction": comp["direction"],
        }
        out["week"] = week
        sections.append("week")
        delta_txt = ("+" if comp["delta"] > 0 else "") + _eur(comp["delta"])
        if comp["delta_pct"] is None:
            cmp_txt = "sin gasto la semana anterior"
        else:
            sign = "+" if comp["delta_pct"] > 0 else ""
            cmp_txt = (f"vs semana anterior {_eur(comp['previous_total'])} "
                       f"({delta_txt}, {sign}{_pct(comp['delta_pct'])})")
        line = (f"🛒 Semana {_short_date(week_full['since'])}–"
                f"{_short_date(week_full['until'])}: {_eur(week_full['total'])} "
                f"({week_full['count']} gastos) · {cmp_txt}")
        lines.append(_clip(line))

    # 4) Top-N de stock bajo (critical primero) + conteo por severidad
    low = alerts_svc.low_stock(conn)
    if low:
        chosen = low[:top]
        sev = {"critical": 0, "warning": 0, "info": 0}
        for a in low:
            sev[a["severity"]] = sev.get(a["severity"], 0) + 1
        items = [{"product": a["product"], "quantity": a["quantity"],
                  "unit": a["unit"], "severity": a["severity"]}
                 for a in chosen]
        out["low_stock"] = {"items": items, "count": len(items),
                            "total_count": len(low), "top": top,
                            "by_severity": sev}
        sections.append("low_stock")
        parts = [f"{a['product']} {_num(a['quantity'])} {a['unit']}" for a in chosen]
        extra = f" · +{len(low) - len(chosen)} más" if len(low) > len(chosen) else ""
        sev_txt = f" · {sev['critical']} crít / {sev['warning']} avisos"
        if sev.get("info"):
            sev_txt += f" / {sev['info']} info"
        line = (f"📦 Stock bajo ({len(chosen)} de {len(low)}{sev_txt}): "
                + " · ".join(parts) + extra)
        lines.append(_clip(line))

    # 4b) Alertas de precio disparadas (T49 price watch)
    pa = alerts_svc.price_alerts(conn)
    if pa:
        out["price_alerts"] = {"items": pa, "count": len(pa)}
        sections.append("price_alerts")
        for a in pa[:top]:
            op_txt = "<" if a["operator"] == "lt" else ">"
            lines.append(_clip(
                f"🏷️ Precio {a['product']} en {a['store']}: "
                f"{_eur(a['price'])} ({op_txt} {_eur(a['threshold'])})"))

    # 4c) Insights accionables (T50): top 3 por severity (warn antes que info)
    ins_all = suggest_svc.insights(conn, on=today)
    if ins_all["insights"]:
        chosen_ins = ins_all["insights"][:3]
        out["insights"] = {
            "items": chosen_ins,
            "count": len(chosen_ins),
            "total_count": ins_all["count"],
            "by_kind": ins_all["by_kind"],
        }
        sections.append("insights")
        for it in chosen_ins:
            lines.append(_clip(f"💡 {it['action']}"))

    # 4d) Anomalías por categoría (T51 report anomalies) — solo flags
    anom = reports_svc.report_anomalies(conn, on=today)
    if anom["anomalies"]:
        out["anomalies"] = {
            "items": anom["anomalies"],
            "count": anom["count"],
            "weeks": anom["weeks"],
            "this_week": anom["this_week"],
            "baseline": anom["baseline"],
        }
        sections.append("anomalies")
        for a in anom["anomalies"][:top]:
            if a["delta_pct"] is None:
                detail = (f"sin gasto en {anom['weeks']} semanas previas "
                          f"(media {_eur(a['baseline_avg'])})")
            else:
                sign = "+" if a["delta_pct"] > 0 else ""
                detail = (f"media {anom['weeks']} sem. {_eur(a['baseline_avg'])} "
                          f"({sign}{_pct(a['delta_pct'])})")
            lines.append(_clip(
                f"🔎 Anomalía {a['category']}: {_eur(a['this_week'])} esta semana · "
                f"{detail}"))

    # 4e) Cap de coste LLM mensual (T53) — informativo, solo si se supera
    cost = llm_cost_svc.report_cost(conn, on=today)
    cap = cost.get("cap") or {}
    if cap.get("exceeded"):
        spent = cost.get("cost_usd")
        cap_val = cap.get("max_cost_monthly")
        msg = (f"Cap LLM mensual superado en {cost['month']}: "
               f"{spent:.6g} $ > {cap_val:.6g} $ (informativo; no corta el servicio)")
        out["llm_cost"] = {
            "month": cost["month"],
            "calls": cost["calls"],
            "tokens_in": cost["tokens_in"],
            "tokens_out": cost["tokens_out"],
            "cost_usd": spent,
            "cap": cap,
            "informative": True,
            "message": msg,
        }
        sections.append("llm_cost")
        lines.append(_clip(f"💸 {msg}"))

    # 4f) Promos de folleto activas (T54) — top 3 por precio; nota SIEMPRE
    deals = flyers_svc.active_deals(conn, on=today)
    if deals:
        top_promos = sorted(deals, key=lambda d: (
            float(d["promo_price"]), str(d["product"]).casefold(),
            int(d["flyer_id"]), int(d["product_id"])))[:3]
        items = [{
            "flyer_id": int(d["flyer_id"]),
            "flyer_title": d.get("flyer_title"),
            "store": d.get("store"),
            "product": d["product"],
            "unit": d.get("unit"),
            "promo_price": money(d["promo_price"]),
            "regular_price": d.get("regular_price"),
            "quantity_limit": d.get("quantity_limit"),
            "note": flyers_svc.FLYER_NOTE,
            "availability_note": flyers_svc.FLYER_NOTE,
        } for d in top_promos]
        out["flyer_promos"] = {
            "items": items, "count": len(deals),
            "top": len(items), "note": flyers_svc.FLYER_NOTE,
        }
        sections.append("flyer_promos")
        parts = [f"{p['product']} {_eur(p['promo_price'])} ({p['store']})"
                 for p in items]
        lines.append(_clip(
            f"🏷️ Folleto ({flyers_svc.FLYER_NOTE}): " + " · ".join(parts)))

    # 4g) Recetas sugeridas (T58) — solo si hay LLM; top 1 + nº missing
    rec_res = recipes_svc.suggest_recipes(conn, max_recipes=1, on=today,
                                          lang="es")
    if rec_res.get("ok") and rec_res.get("recipes"):
        top_recipe = rec_res["recipes"][0]
        out["recipes"] = {
            "recipe": top_recipe,
            "items": rec_res["recipes"],
            "count": 1,
            "missing_count": len(top_recipe.get("missing") or []),
            "inventory_count": rec_res.get("inventory_count"),
            "model": rec_res.get("model"),
        }
        sections.append("recipes")
        line = (f"🍽️ Receta sugerida: {top_recipe['name']} "
                f"(faltan {len(top_recipe.get('missing') or [])})")
        if top_recipe.get("missing"):
            line += ": " + ", ".join(m["product"] for m in top_recipe["missing"][:5])
        lines.append(_clip(line))

    # 5) Lista smart de compra (T41): solo si hay >=3 sugerencias
    plan = suggest_svc.smart_plan(conn, on=today, horizon_days=14)
    if plan["count"] >= 3:
        out["smart_plan"] = {
            "count": plan["count"], "total_est": plan["total_est"],
            "items": [i["product"] for i in plan["items"]],
            "by_store": plan["by_store"],
        }
        if plan.get("flyer_deals_count"):
            out["smart_plan"]["flyer_deals_count"] = plan["flyer_deals_count"]
            out["smart_plan"]["flyer_note"] = plan.get("flyer_note")
        sections.append("smart_plan")
        line = (f"🛒 Semana de compra: {plan['count']} items, "
                f"~{_eur(plan['total_est'])} estimados")
        if plan.get("flyer_deals_count"):
            line += f" · {plan['flyer_note']}"
        lines.append(_clip(line))

    out["sections"] = sections
    out["count"] = len(sections)
    out["text"] = "\n".join(lines)

    # T61: iCal de caducidades (resumen; no altera el contenido del digest)
    warning_list: list[str] = []
    ical_info: dict = {}
    if ical_path is not None:
        ical_res = inventory_svc.expiry_ical(conn, days=14, out=ical_path,
                                             on=today.isoformat())
        ical_info = {"events": ical_res["events"], "path": ical_res["out"]}
        if ical_res.get("warning"):
            warning_list.append(ical_res["warning"])
    else:
        ical_info = {"events": len(inventory_svc.expiry_events(
            conn, days=14, on=today.isoformat()))}
    out["ical"] = ical_info

    # T61: gráfico semanal opcional (PIL); si falta PIL → chart_unavailable
    if chart:
        try:
            _load_pil()
        except Exception:
            chart_info = {"available": False, "path": None,
                          "warning": "chart_unavailable"}
            warning_list.append("chart_unavailable")
        else:
            path = Path(chart_path).expanduser() if chart_path else _default_chart_path()
            series = weekly_spend(conn, on=today.isoformat(), weeks=n_weeks)
            mean = money(sum(s["total"] for s in series) / len(series))
            _render_chart(series, path, mean)
            chart_info = {"available": True, "path": str(path)}
    else:
        chart_info = {"available": _pil_available(), "path": None}
    out["chart"] = chart_info
    out["warnings"] = warning_list
    return out
