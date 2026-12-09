"""Regression tests for issues found in code review."""

from types import SimpleNamespace as NS

import pandas as pd

from app.agent import llm
from app.agent.runner import run_turn
from app.analysis.dashboard import build_dashboard
from app.config import Settings
from app.core.ingest import ingest_csv
from app.core.session import Session, SessionStore
from app.export import to_html
from tests.test_llm_loop import FakeClient, text_msg, tool_msg


def test_store_never_evicts_the_session_being_read(settings):
    store = SessionStore(settings.model_copy(update={"max_sessions": 2}))
    a = store.create()
    b = store.create()
    assert store.get(a.id) is a and store.get(b.id) is b
    c = store.create()  # the cap is enforced on create only, evicting the least recently used (a)
    assert store.get(c.id) is c and store.get(b.id) is b
    assert len(store) == 2


def test_cache_respects_literal_case(settings):
    s = Session(settings)
    ingest_csv(s, "t.csv", b"name,v\nACME,1\nAcme,2\n")
    assert s.query("SELECT v FROM t WHERE name='ACME'").rows == [[1]]
    assert s.query("SELECT v FROM t WHERE name='Acme'").rows == [[2]]


def test_frame_has_no_silent_row_cap(settings):
    s = Session(settings)
    ingest_csv(s, "big.csv", ("x\n" + "\n".join(str(i) for i in range(250_001))).encode())
    assert len(s.frame("SELECT * FROM big")) == 250_001


def test_query_timeout(settings):
    s = Session(settings.model_copy(update={"sql_timeout_s": 0.2}))
    ingest_csv(s, "t.csv", b"x\n1\n")
    try:
        s.query("SELECT COUNT(*) FROM range(100000000000) a")
        raise AssertionError("expected timeout")
    except Exception as exc:  # QueryError
        assert "time limit" in str(exc)


def test_column_dedup_never_collides(settings):
    s = Session(settings)
    res = ingest_csv(s, "c.csv", b"x,x_2,X\n1,2,3\n")
    assert res.ok, res.error
    assert len({c.name for c in s.tables["c"].columns}) == 3


def test_html_export_escapes_script_breakout(settings):
    s = Session(settings)
    s.turns.append(NS(question="q", answer="a", artifacts=[{"type": "chart", "data": {
        "type": "bar", "title": "</script><img src=x onerror=alert(1)>", "x": "k", "y": ["v"],
        "data": [{"k": "</script>", "v": 1}]}}]))
    html = to_html(s)
    script = html.split("const specs = ", 1)[1].split(";\n", 1)[0]
    assert "</script>" not in script


def test_dashboard_with_negative_metric_does_not_fail(settings):
    s = Session(settings)
    df = pd.DataFrame({"region": list("ABCD") * 10, "segment": list("XY") * 20,
                       "profit": [-5.0, 3.0, -2.0, 1.0] * 10})
    ingest_csv(s, "p.csv", df.to_csv(index=False).encode())
    dash = build_dashboard(s, s.tables["p"])
    assert all(c["type"] != "pie" or all(d["total_profit"] >= 0 for d in c["data"]) for c in dash["charts"])


def _llm_settings():
    return Settings(anthropic_api_key="k", offline_mode=False, log_level="WARNING")


def test_disconnect_mid_tool_keeps_history_valid(monkeypatch, session):
    fake = FakeClient([tool_msg("run_sql", {"sql": "SELECT 1 AS a", "purpose": "x"}), text_msg("ok")])
    monkeypatch.setattr(llm, "_client", fake)
    gen = run_turn(session, "q", _llm_settings())
    for ev in gen:
        if ev.type == "step" and ev.data.get("kind") == "tool_call":
            break
    gen.close()  # client went away while the tool was running
    last = session.messages[-1]
    assert last["role"] == "user" and last["content"][0]["type"] == "tool_result"
    assert session.turn_lock.acquire(blocking=False)  # lock released
    session.turn_lock.release()


def test_error_after_partial_output_does_not_mix_in_offline_answer(monkeypatch, session):
    import anthropic
    import httpx2

    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.BadRequestError("prompt is too long", response=httpx2.Response(400, request=req), body=None)
    fake = FakeClient([tool_msg("run_sql", {"sql": "SELECT 1 AS a", "purpose": "x"}), err])
    monkeypatch.setattr(llm, "_client", fake)
    events = list(run_turn(session, "q", _llm_settings()))
    assert not any(e.type == "notice" for e in events)
    assert any(e.type == "error" and e.data["code"] == "llm_interrupted" for e in events)
    assert events[-1].data["mode"] == "llm"


def test_unknown_api_get_is_404_not_spa(client):
    r = client.get("/api/nope")
    assert r.status_code == 404


def test_followups_parser_is_tolerant():
    from app.agent.runner import split_followups

    for line in ("FOLLOWUPS: a | b | c", "**Followups**: a | b | c", "Follow-ups: a | b | c"):
        text, items = split_followups(f"Answer.\n\n{line}")
        assert text == "Answer." and items == ["a", "b", "c"], line


def test_anomaly_tool_gives_model_real_ids(session):
    import json

    from app.agent.tools import execute_tool

    out = execute_tool(session, "detect_anomalies", {"table": "card_transactions", "column": "amount",
                                                     "mode": "rows", "group_by": "merchant_category"})
    items = json.loads(out.content)["items"]
    assert items[0]["txn_id"] == "T80002" and "row" not in items[0]
    ui = next(e for e in out.events if e.type == "anomalies").data["items"][0]
    assert ui["id"] == "T80002"  # UI payload unchanged
