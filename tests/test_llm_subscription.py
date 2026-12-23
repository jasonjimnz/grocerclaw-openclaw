"""T48 (ola 5b): API key Bearer + `grocerclaw llm test` + low-spec/subscription."""
from __future__ import annotations

import contextlib
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from grocerclaw.cli import main
from grocerclaw.services import demo as demo_svc
from grocerclaw.services import doctor as doctor_svc
from grocerclaw.services import llm_extract as svc

KEY = "sk-test-secret-1234567890"
MODEL = "mock-model"
OCR = ("MERCADONA\n15/12/2026\n"
       "LECHE SEMIDESN 1L 0,95\nPAN 1,20\nTOTAL 2,15 EUR\n")
EXTRACTION = {
    "store": "MERCADONA", "date": "2026-12-15", "currency": "EUR", "total": 2.15,
    "items": [
        {"product": "leche", "qty": 1, "unit": "l", "price": 0.95,
         "category": "alimentacion"},
        {"product": "pan", "qty": 1, "unit": "ud", "price": 1.20,
         "category": "alimentacion"},
    ],
}


def _handler(state):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _auth_ok(self):
            req_key = state.get("require_key")
            return not req_key or self.headers.get("Authorization") == f"Bearer {req_key}"

        def do_GET(self):
            state["requests"].append({
                "method": "GET", "path": self.path,
                "authorization": self.headers.get("Authorization")})
            if self.path == "/v1/models":
                if not self._auth_ok():
                    self._send(401, {"error": {"message": "unauthorized"}})
                    return
                self._send(200, {"object": "list",
                                 "data": [{"id": m} for m in state["models"]]})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            try:
                body = json.loads(raw)
            except ValueError:
                body = {}
            state["requests"].append({
                "method": "POST", "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "body": body, "raw": raw})
            if self.path != "/v1/chat/completions":
                self._send(404, {"error": "not found"})
                return
            if not self._auth_ok():
                self._send(401, {"error": {"message": "unauthorized"}})
                return
            if state.get("reject_response_format") and "response_format" in body:
                self._send(400, {"error": {"message": "response_format unsupported"}})
                return
            self._send(200, {
                "id": "chatcmpl-mock", "model": body.get("model"),
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant",
                                         "content": json.dumps(EXTRACTION)}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 25,
                          "total_tokens": 40},
            })

        def log_message(self, *args):
            pass

    return H


@pytest.fixture
def mock_llm():
    state = {"require_key": None, "models": [MODEL], "requests": [],
             "reject_response_format": False}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/v1", state
    finally:
        srv.shutdown()
        srv.server_close()


def _clean_env(monkeypatch):
    for k in ("GROCERCLAW_LLM_URL", "GROCERCLAW_LLM_MODEL",
              "GROCERCLAW_LLM_API_KEY", "GROCERCLAW_LLM_STRUCTURED"):
        monkeypatch.delenv(k, raising=False)


# --- auth header -----------------------------------------------------------

def test_extract_sends_bearer_header_and_never_leaks_key(mock_llm, monkeypatch):
    _clean_env(monkeypatch)
    url, state = mock_llm
    state["require_key"] = KEY
    res = svc.extract_receipt_text(OCR, base_url=url, model=MODEL, api_key=KEY)
    assert res["source"] == "llm_json_schema" and res["schema_valid"] is True
    assert res["extraction"]["total"] == 2.15 and len(res["extraction"]["items"]) == 2
    assert res["usage"]["total_tokens"] == 40
    posts = [r for r in state["requests"] if r["method"] == "POST"]
    assert len(posts) == 1
    assert posts[0]["authorization"] == f"Bearer {KEY}"
    assert KEY not in posts[0]["raw"], "la key no debe ir en el body"
    # la key nunca aparece en el resultado serializado
    assert KEY not in json.dumps(res, ensure_ascii=False)
    # máscara segura (helper público)
    masked = svc.mask_api_key(KEY)
    assert masked.startswith(KEY[:7]) and "…" in masked and f"({len(KEY)} chars)" in masked
    assert KEY not in masked


def test_extract_uses_env_api_key_and_without_key_omits_header(mock_llm, monkeypatch):
    _clean_env(monkeypatch)
    url, state = mock_llm
    state["require_key"] = KEY
    monkeypatch.setenv("GROCERCLAW_LLM_API_KEY", KEY)
    res = svc.extract_receipt_text(OCR, base_url=url, model=MODEL)
    assert res["source"] == "llm_json_schema"
    post = [r for r in state["requests"] if r["method"] == "POST"][-1]
    assert post["authorization"] == f"Bearer {KEY}"
    # servidor sin auth + sin key → header Authorization ausente (vLLM local)
    state["require_key"] = None
    monkeypatch.delenv("GROCERCLAW_LLM_API_KEY", raising=False)
    state["requests"].clear()
    res2 = svc.extract_receipt_text(OCR, base_url=url, model=MODEL)
    assert res2["source"] == "llm_json_schema"
    post2 = [r for r in state["requests"] if r["method"] == "POST"][-1]
    assert post2["authorization"] is None


def test_text_fallback_removes_response_format_and_vllm_kwargs(mock_llm, monkeypatch):
    _clean_env(monkeypatch)
    url, state = mock_llm
    state["require_key"] = KEY
    state["reject_response_format"] = True
    res = svc.extract_receipt_text(OCR, base_url=url, model=MODEL, api_key=KEY,
                                   text_fallback=True)
    assert res["source"] == "llm_json_text" and res["schema_valid"] is True
    posts = [r for r in state["requests"] if r["method"] == "POST"]
    assert len(posts) == 2
    assert "response_format" in posts[0]["body"]
    assert "response_format" not in posts[1]["body"]
    assert "chat_template_kwargs" not in posts[1]["body"]
    assert KEY not in json.dumps(res, ensure_ascii=False)


# --- llm test --------------------------------------------------------------

def test_llm_test_ok_with_bearer_masks_key(mock_llm, monkeypatch):
    _clean_env(monkeypatch)
    url, state = mock_llm
    state["require_key"] = KEY
    out = svc.llm_test(base_url=url, model=MODEL, api_key=KEY)
    assert out["verdict"] == "ok" and out["action"] is None
    assert out["base_url"] == url and out["model"] == MODEL
    assert out["models_count"] == 1 and out["model_present"] is True
    assert out["auth"]["mode"] == "bearer"
    assert out["auth"]["api_key_masked"] == svc.mask_api_key(KEY)
    assert out["auth"]["api_key_masked"] != KEY
    assert KEY not in json.dumps(out, ensure_ascii=False)
    get_reqs = [r for r in state["requests"] if r["method"] == "GET"]
    assert get_reqs[0]["authorization"] == f"Bearer {KEY}"
    assert out["sample"] is None


def test_llm_test_no_key_verdicts(mock_llm, monkeypatch):
    _clean_env(monkeypatch)
    url, state = mock_llm
    # sin endpoint configurado → no_key con env exacto accionable
    out = svc.llm_test()
    assert out["verdict"] == "no_key"
    assert "GROCERCLAW_LLM_URL" in out["action"]
    assert out["auth"] == {"mode": "none", "api_key_masked": None}
    # endpoint que exige key y no hay key → no_key
    state["require_key"] = KEY
    out2 = svc.llm_test(base_url=url, model=MODEL)
    assert out2["verdict"] == "no_key"
    assert "GROCERCLAW_LLM_API_KEY" in out2["action"]
    # key incorrecta → auth_failed
    out3 = svc.llm_test(base_url=url, model=MODEL, api_key="sk-wrong-key-000000")
    assert out3["verdict"] == "auth_failed"
    assert "GROCERCLAW_LLM_API_KEY" in out3["action"]
    assert "sk-wrong-key-000000" not in json.dumps(out3, ensure_ascii=False)


def test_llm_test_model_missing_and_unreachable(mock_llm, monkeypatch):
    _clean_env(monkeypatch)
    url, state = mock_llm
    state["models"] = ["other-model", "second-model"]
    out = svc.llm_test(base_url=url, model=MODEL)
    assert out["verdict"] == "model_missing"
    assert out["model_present"] is False and out["models_count"] == 2
    assert "GROCERCLAW_LLM_MODEL" in out["action"]
    assert "other-model" in out["action"]
    # unreachable (puerto cerrado; timeout 1)
    out2 = svc.llm_test(base_url="http://127.0.0.1:1/v1", model=MODEL)
    assert out2["verdict"] == "unreachable"
    assert "GROCERCLAW_LLM_URL" in out2["action"]


def test_llm_test_sample_ok_tokens_latency(mock_llm, monkeypatch):
    _clean_env(monkeypatch)
    url, state = mock_llm
    state["require_key"] = KEY
    out = svc.llm_test(sample=True, base_url=url, model=MODEL, api_key=KEY)
    assert out["verdict"] == "ok"
    sample = out["sample"]
    assert sample["source"] == "llm_json_schema" and sample["schema_valid"] is True
    assert sample["items_count"] == 2 and sample["total"] == 2.15
    assert sample["items"] == ["leche", "pan"]
    assert sample["tokens"] == {"prompt_tokens": 15, "completion_tokens": 25,
                                "total_tokens": 40}
    assert isinstance(sample["latency_ms"], int) and sample["latency_ms"] >= 0
    assert isinstance(out["latency_ms"], int) and out["latency_ms"] >= 0
    posts = [r for r in state["requests"] if r["method"] == "POST"]
    assert len(posts) == 1
    assert posts[0]["authorization"] == f"Bearer {KEY}"
    assert "LECHE SEMIDESN" in json.dumps(posts[0]["body"], ensure_ascii=False)
    assert KEY not in json.dumps(out, ensure_ascii=False)


def test_llm_test_sample_uses_json_text_fallback(mock_llm, monkeypatch):
    _clean_env(monkeypatch)
    url, state = mock_llm
    state["require_key"] = KEY
    state["reject_response_format"] = True
    out = svc.llm_test(sample=True, base_url=url, model=MODEL, api_key=KEY)
    assert out["verdict"] == "ok"
    assert out["sample"]["source"] == "llm_json_text"
    assert out["sample"]["items_count"] == 2
    assert out["sample"]["tokens"]["total_tokens"] == 40
    assert out["auth"]["api_key_masked"] == svc.mask_api_key(KEY)
    assert KEY not in json.dumps(out, ensure_ascii=False)


# --- doctor / CLI integration ---------------------------------------------

def test_doctor_llm_uses_bearer_and_masks_key(mock_llm, tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    url, state = mock_llm
    state["require_key"] = KEY
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    db = tmp_path / "demo.db"
    demo_svc.seed_demo(db)
    skills = tmp_path / "empty-skills"
    skills.mkdir()
    out = doctor_svc.doctor(db, skills_dir=str(skills), llm_url=url, api_key=KEY)
    llm = out["llm_endpoint"]
    assert llm["configured"] is True and llm["ok"] is True
    assert llm["auth"]["mode"] == "bearer"
    assert llm["auth"]["api_key_masked"] == svc.mask_api_key(KEY)
    assert KEY not in json.dumps(out, ensure_ascii=False)
    assert any(r["authorization"] == f"Bearer {KEY}" for r in state["requests"])
    # sin key frente al mismo endpoint → 401 → failure accionable y sin leak
    out2 = doctor_svc.doctor(db, skills_dir=str(skills), llm_url=url)
    assert out2["llm_endpoint"]["ok"] is False and out2["verdict"] == "needs_setup"
    assert any("LLM no responde" in f for f in out2["failures"])
    assert KEY not in json.dumps(out2, ensure_ascii=False)


def test_cli_llm_test_no_key_and_mock_ok(mock_llm, tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(["llm", "test", "--json"])
    out = json.loads(buf.getvalue().strip())
    assert code == 0 and out["verdict"] == "no_key"
    assert not (tmp_path / "data").exists(), "llm test no debe crear la DB"
    url, state = mock_llm
    state["require_key"] = KEY
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(["llm", "test", "--json", "--base-url", url,
                     "--model", MODEL, "--api-key", KEY])
    raw = buf.getvalue().strip()
    out2 = json.loads(raw)
    assert code == 0 and out2["verdict"] == "ok" and out2["model_present"] is True
    assert KEY not in raw
    assert svc.mask_api_key(KEY) in raw
