"""T61 (ola 8): iCal de caducidades + digest semanal con gráfico (PIL opcional)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from grocerclaw.services import demo as demo_svc
from grocerclaw.services import digest as digest_svc
from grocerclaw.services import doctor as doctor_svc
from grocerclaw.services import expenses as exp_svc
from grocerclaw.services import inventory as inv_svc


def _setup_inventory(conn):
    inv_svc.set_quantity(conn, "leche", 2, unit="ud", expires_on="2026-12-18")
    inv_svc.set_quantity(conn, "yogur", 1, unit="ud", expires_on="2026-12-15")
    inv_svc.set_quantity(conn, "pan", 1, unit="ud", expires_on="2027-01-05")
    inv_svc.set_quantity(conn, "aceite", 0.5, unit="l")


def _parse_ics(ics: str) -> dict:
    lines = ics.splitlines()
    stack = []
    events = []
    cur = None
    for ln in lines:
        if ln.startswith("BEGIN:"):
            kind = ln.split(":", 1)[1]
            stack.append(kind)
            if kind == "VEVENT":
                cur = {}
        elif ln.startswith("END:"):
            kind = ln.split(":", 1)[1]
            assert stack and stack[-1] == kind, f"desbalanceado END:{kind} {stack}"
            stack.pop()
            if kind == "VEVENT":
                events.append(cur)
                cur = None
        elif cur is not None and ":" in ln:
            k, v = ln.split(":", 1)
            cur[k] = v
    assert not stack, f"BEGIN sin cerrar: {stack}"
    assert "VCALENDAR" in ics
    return {"lines": lines, "events": events}


# --- inv ical --------------------------------------------------------------

def test_ical_valid_uid_dates_summaries_description(conn):
    _setup_inventory(conn)
    res = inv_svc.expiry_ical(conn, days=14, on="2026-12-17")
    assert res["ok"] is True and res["events"] == 2
    assert res["days"] == 14 and res["out"] is None
    assert res["generated_at"]
    ics = res["ics"]
    assert ics.startswith("BEGIN:VCALENDAR\r\n")
    assert ics.endswith("END:VCALENDAR\r\n")
    parsed = _parse_ics(ics)
    events = parsed["events"]
    assert len(events) == 2
    # orden por fecha: yogur caducado (15/12) primero, leche (18/12) después
    yog, leche = events
    assert yog["DTSTART;VALUE=DATE"] == "20261215"
    assert leche["DTSTART;VALUE=DATE"] == "20261218"
    assert yog["SUMMARY"] == "CADUCADO: yogur"
    assert leche["SUMMARY"] == "Consumir/reponer: leche (cayuca 18/12)"
    assert "Cantidad: 1 ud" in yog["DESCRIPTION"]
    assert "severidad: critical" in yog["DESCRIPTION"]
    assert "Cantidad: 2 ud" in leche["DESCRIPTION"]
    assert "severidad: warning" in leche["DESCRIPTION"]
    assert yog["CATEGORIES"] == "REPOSICION,VAL"
    assert leche["CATEGORIES"] == "VAL,REPOSICION"
    assert "VAL" in yog["CATEGORIES"] and "REPOSICION" in yog["CATEGORIES"]
    # UID determinista sha1(product|expiry) + @grocerclaw y único
    exp_yog = hashlib.sha1("yogur|2026-12-15".encode()).hexdigest() + "@grocerclaw"
    exp_lec = hashlib.sha1("leche|2026-12-18".encode()).hexdigest() + "@grocerclaw"
    assert yog["UID"] == exp_yog and leche["UID"] == exp_lec
    assert yog["UID"] != leche["UID"]
    # pan (2027-01-05) fuera de 14 días; aceite sin caducidad
    assert "pan" not in ics and "aceite" not in ics
    # determinista: misma UID en otra llamada
    res2 = inv_svc.expiry_ical(conn, days=14, on="2026-12-17")
    uid_lines = [l for l in res2["ics"].splitlines() if l.startswith("UID:")]
    assert uid_lines == [f"UID:{exp_yog}", f"UID:{exp_lec}"]


def test_ical_empty_valid_and_warning(conn):
    res = inv_svc.expiry_ical(conn, days=14, on="2026-12-17")
    assert res["events"] == 0
    ics = res["ics"]
    assert ics.startswith("BEGIN:VCALENDAR") and "END:VCALENDAR" in ics
    assert "BEGIN:VEVENT" not in ics
    parsed = _parse_ics(ics)
    assert parsed["events"] == []
    assert "Sin caducidades" in res["warning"]


def test_ical_out_respects_path_and_content(conn, tmp_path):
    _setup_inventory(conn)
    out = tmp_path / "sub" / "caducidades.ics"
    res = inv_svc.expiry_ical(conn, days=14, out=out, on="2026-12-17")
    assert out.is_file()
    assert res["out"] == str(out)
    assert out.read_bytes() == res["ics"].encode("utf-8")
    assert _parse_ics(out.read_text(encoding="utf-8"))["events"]
    with pytest.raises(ValueError, match="days"):
        inv_svc.expiry_ical(conn, days=-1, on="2026-12-17")


def test_ical_cli_raw_and_json_and_out(cli, db_path, conn):
    _setup_inventory(conn)
    # --json summary (sin contenido ics)
    code, out = cli("inv", "ical", "--days", "14", "--on", "2026-12-17", "--json")
    assert code == 0 and out["events"] == 2 and out["days"] == 14
    assert out["out"] is None and out["generated_at"]
    assert "ics" not in out
    # stdout crudo del .ics (subproceso; RawOutput no es JSON)
    p = subprocess.run(
        [sys.executable, "-m", "grocerclaw.cli", "--db", str(db_path),
         "inv", "ical", "--days", "14", "--on", "2026-12-17"],
        capture_output=True, text=True)
    assert p.returncode == 0
    assert p.stdout.startswith("BEGIN:VCALENDAR")
    parsed = _parse_ics(p.stdout)
    assert len(parsed["events"]) == 2
    # --out escribe el archivo y --json devuelve out
    target = db_path.parent / "cal.ics"
    code, out2 = cli("inv", "ical", "--days", "14", "--on", "2026-12-17",
                     "--out", str(target), "--json")
    assert code == 0 and out2["out"] == str(target)
    assert target.is_file()
    assert target.read_text(encoding="utf-8").startswith("BEGIN:VCALENDAR")
    # días inválidos → error CLI
    code3, err = cli("inv", "ical", "--days", "-2", "--on", "2026-12-17", "--json")
    assert code3 == 1 and "error" in err


# --- digest chart ----------------------------------------------------------

def _setup_expenses(conn):
    exp_svc.add_expense(conn, 40.0, category="alimentacion",
                        description="compra semana actual",
                        created_at="2026-12-16 10:00:00")   # semana 14-20/12
    exp_svc.add_expense(conn, 20.0, category="alimentacion",
                        description="compra semana anterior",
                        created_at="2026-12-09 10:00:00")   # semana 07-13/12
    undone = exp_svc.add_expense(conn, 999.0, category="alimentacion",
                                 description="compra anulada",
                                 created_at="2026-12-16 11:00:00")
    with conn:
        conn.execute("UPDATE expenses SET status='undone' WHERE id=?",
                     (undone["id"],))


def test_weekly_spend_active_only(conn):
    _setup_expenses(conn)
    series = digest_svc.weekly_spend(conn, on="2026-12-17", weeks=4)
    assert len(series) == 4
    assert [s["week_start"] for s in series] == [
        "2026-11-23", "2026-11-30", "2026-12-07", "2026-12-14"]
    assert [s["total"] for s in series] == [0.0, 0.0, 20.0, 40.0]
    with pytest.raises(ValueError, match="weeks"):
        digest_svc.weekly_spend(conn, on="2026-12-17", weeks=0)


def test_digest_chart_with_pil_png_and_content_unchanged(conn, tmp_path):
    Image = pytest.importorskip("PIL.Image")
    _setup_inventory(conn)
    _setup_expenses(conn)
    base = digest_svc.morning(conn, on="2026-12-17")
    assert base["ical"]["events"] == 2
    assert "chart" in base and base["chart"]["available"] is True
    assert base["chart"]["path"] is None
    assert base["warnings"] == []
    # --chart con path: PNG 720x320, header PNG, colores azul/naranja
    png = tmp_path / "chart" / "t61.png"
    res = digest_svc.morning(conn, on="2026-12-17", chart=True,
                             chart_path=png, weeks=4)
    assert png.is_file()
    raw = png.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    with Image.open(png) as im:
        assert im.size == (720, 320) and im.mode == "RGB"
        colors = im.getcolors(maxcolors=1000000) or []
    counts = {c: n for n, c in colors}
    assert counts.get((59, 130, 246), 0) > 100, "faltan barras azules #3B82F6"
    assert counts.get((245, 158, 11), 0) > 20, "falta línea media naranja #F59E0B"
    # el contenido del digest NO cambia
    assert res["text"] == base["text"]
    assert res["sections"] == base["sections"]
    assert res["count"] == base["count"]
    assert res["ical"] == base["ical"]
    assert res["chart"] == {"available": True, "path": str(png)}
    assert res["warnings"] == []
    # sin --chart no escribe PNG
    no_chart = tmp_path / "no.png"
    out2 = digest_svc.morning(conn, on="2026-12-17", chart=False,
                              chart_path=no_chart)
    assert not no_chart.exists() and out2["chart"]["path"] is None


def test_digest_chart_default_path_env(conn, tmp_path, monkeypatch):
    pytest.importorskip("PIL.Image")
    _setup_expenses(conn)
    auto = tmp_path / "auto_chart.png"
    monkeypatch.setenv("GROCERCLAW_CHART_PATH", str(auto))
    res = digest_svc.morning(conn, on="2026-12-17", chart=True, weeks=2)
    assert auto.is_file()
    assert res["chart"]["available"] is True
    assert res["chart"]["path"] == str(auto)


def test_digest_chart_without_pil_chart_unavailable(conn, tmp_path, monkeypatch):
    def no_pil():
        raise ImportError("PIL no instalado")

    monkeypatch.setattr(digest_svc, "_load_pil", no_pil)
    _setup_inventory(conn)
    _setup_expenses(conn)
    base = digest_svc.morning(conn, on="2026-12-17")
    png = tmp_path / "missing.png"
    res = digest_svc.morning(conn, on="2026-12-17", chart=True,
                             chart_path=png, weeks=4)
    assert not png.exists()
    assert "chart_unavailable" in res["warnings"]
    assert res["chart"]["available"] is False
    assert res["chart"]["path"] is None
    assert res["chart"]["warning"] == "chart_unavailable"
    # el digest sigue funcionando igual
    assert res["text"] == base["text"]
    assert res["sections"] == base["sections"]
    assert res["count"] == base["count"]
    assert res["ical"]["events"] == 2


def test_digest_chart_cli(cli, conn, db_path, tmp_path, monkeypatch):
    pytest.importorskip("PIL.Image")
    _setup_inventory(conn)
    _setup_expenses(conn)
    png = tmp_path / "cli_chart.png"
    code, out = cli("digest", "morning", "--on", "2026-12-17",
                    "--chart", str(png), "--weeks", "4", "--json")
    assert code == 0
    assert out["chart"]["available"] is True
    assert out["chart"]["path"] == str(png)
    assert png.is_file() and png.read_bytes()[:4] == b"\x89PNG"
    assert out["ical"]["events"] == 2
    # --chart sin path usa GROCERCLAW_CHART_PATH
    auto = tmp_path / "auto_cli.png"
    monkeypatch.setenv("GROCERCLAW_CHART_PATH", str(auto))
    code2, out2 = cli("digest", "morning", "--on", "2026-12-17", "--chart", "--json")
    assert code2 == 0 and out2["chart"]["available"] is True
    assert Path(out2["chart"]["path"]) == auto and auto.is_file()
    # weeks inválido
    code3, err = cli("digest", "morning", "--on", "2026-12-17", "--weeks", "0")
    assert code3 == 1 and "error" in err


# --- doctor chart + skill reports ------------------------------------------

def test_doctor_chart_check_and_warning_when_missing(tmp_path, monkeypatch):
    real = doctor_svc.check_chart()
    assert "available" in real and "present" in real
    # simular PIL ausente: warning (nunca failure)
    monkeypatch.setattr(doctor_svc, "check_chart", lambda: {
        "available": False, "present": False, "version": None,
        "error": "ImportError: no PIL"})
    db = tmp_path / "demo.db"
    demo_svc.seed_demo(db)
    skills_empty = tmp_path / "empty-skills"
    skills_empty.mkdir()
    out = doctor_svc.doctor(db, skills_dir=str(skills_empty), llm_url=None)
    assert out["chart"]["available"] is False
    assert any("Pillow" in w or "PIL" in w for w in out["warnings"])
    assert any("chart_unavailable" in w for w in out["warnings"])
    assert not any("Pillow" in f or "PIL" in f for f in out["failures"])


def test_skill_reports_t61_ical_and_chart_confirmation():
    root = Path(__file__).resolve().parents[1]
    skill = (root / "skills" / "reports" / "SKILL.md").read_text()
    for needle in ("inv ical", "digest morning --chart",
                   "--out", "confirmation", "chart_unavailable",
                   "semana:", "media:"):
        assert needle in skill, f"falta {needle!r} en skill reports"
