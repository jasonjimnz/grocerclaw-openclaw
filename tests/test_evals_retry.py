"""T39: reintento único del runner ante tool-failures transitorios."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("grocerclaw_evals_run", ROOT / "evals" / "run.py")
ev = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(ev)


def _before():
    return {"stores": {"stores": []}, "cart": {"count": 0}}


def _agent(failures, tools=None, text="ok", status="ok"):
    return {"status": status, "tools": tools or ["exec"],
            "tool_calls": 1, "tool_failures": failures,
            "durationMs": 12, "text": text}


def test_run_case_retries_once_on_transient_tool_failure(monkeypatch):
    calls = []
    outputs = iter([_agent(1, tools=["exec"]), _agent(0, tools=["exec"])])

    def fake_agent(question, timeout, session_key=None):
        calls.append(session_key)
        return next(outputs)

    cli_calls = []

    def fake_cli(*argv):
        cli_calls.append(list(argv))
        return {"removed": True}

    monkeypatch.setattr(ev, "run_agent", fake_agent)
    monkeypatch.setattr(ev, "cli", fake_cli)
    case = {"id": "12_test", "question": "q", "expect_tools": ["exec"],
            "must_match": [], "cleanup_cli": [["stores", "remove", "EvalTest"]]}
    res = ev.run_case(case, 30, _before())
    assert res["passed"] is True
    assert [r["ok"] for r in res["cleanup"]] == [True]  # cleanup final
    assert len(calls) == 2 and calls[0] != calls[1]
    # cleanup previo antes del reintento + cleanup final
    assert cli_calls == [["stores", "remove", "EvalTest"],
                         ["stores", "remove", "EvalTest"]]
    assert "retry" in res
    first = res["retry"]["first_attempt"]
    assert first["tool_failures"] == 1 and first["status"] == "ok"
    assert first["pre_retry_cleanup"][0]["ok"] is True
    assert any("tool failures=1" in r for r in first["reasons"])


def test_run_case_retries_once_and_accepts_recovered_failures_with_evidence(monkeypatch):
    calls = []
    outputs = iter([_agent(1), _agent(2)])

    def fake_agent(question, timeout, session_key=None):
        calls.append(session_key)
        return next(outputs)

    monkeypatch.setattr(ev, "run_agent", fake_agent)
    res = ev.run_case({"id": "x", "question": "q", "expect_tools": ["exec"],
                       "must_match": []}, 30, _before())
    assert len(calls) == 2 and res["retry"]["first_attempt"]["tool_failures"] == 1
    # status ok + exec + sin regex/CLI fallidos → tool_failures recuperados
    assert res["passed"] is True
    assert res["tool_failures"] == 2 and res["recovered_tool_failures"] == 2
    assert any("recuperados" in w for w in res["warnings"])
    assert not res["reasons"]


def test_run_case_tool_failures_still_fail_when_response_or_tools_fail(monkeypatch):
    calls = []
    outputs = iter([_agent(1, text="malo"), _agent(1, text="malo")])

    def fake_agent(question, timeout, session_key=None):
        calls.append(session_key)
        return next(outputs)

    monkeypatch.setattr(ev, "run_agent", fake_agent)
    res = ev.run_case({"id": "x", "question": "q", "expect_tools": ["exec"],
                       "must_match": ["correcto"]}, 30, _before())
    assert res["passed"] is False and len(calls) == 2
    assert any("respuesta no cumple" in r for r in res["reasons"])
    assert any("tool failures=1" in r for r in res["reasons"])
    assert "recovered_tool_failures" not in res


def test_run_case_does_not_retry_clean_success(monkeypatch):
    calls = []

    def fake_agent(question, timeout, session_key=None):
        calls.append(session_key)
        return _agent(0)

    monkeypatch.setattr(ev, "run_agent", fake_agent)
    res = ev.run_case({"id": "x", "question": "q", "expect_tools": ["exec"],
                       "must_match": []}, 30, _before())
    assert res["passed"] is True and len(calls) == 1 and "retry" not in res
