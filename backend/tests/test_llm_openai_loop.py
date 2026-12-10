"""The OpenAI-compatible (Groq) agent loop, tested against a scripted fake client."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import httpx2 as httpx  # the HTTP library the openai SDK depends on
import openai
import pytest

from app.agent import llm_openai
from app.agent.llm_openai import condensed_history
from app.agent.runner import run_turn
from app.config import Settings


def chunk(content=None, reasoning=None, tool_calls=None, finish=None, usage=None):
    delta = NS(content=content, reasoning=reasoning, tool_calls=tool_calls, model_extra={})
    return NS(choices=[NS(delta=delta, finish_reason=finish)], usage=usage, model_extra={})


def text_turn(text, reasoning=None):
    chunks = [chunk(reasoning=reasoning)] if reasoning else []
    chunks += [chunk(content=text[: len(text) // 2]), chunk(content=text[len(text) // 2:]),
               chunk(finish="stop", usage=NS(prompt_tokens=100, completion_tokens=20))]
    return chunks


def tool_turn(name, args, call_id="call_1"):
    raw = json.dumps(args)
    return [
        chunk(tool_calls=[NS(index=0, id=call_id, function=NS(name=name, arguments=raw[:10]))]),
        chunk(tool_calls=[NS(index=0, id=None, function=NS(name=None, arguments=raw[10:]))]),
        chunk(finish="tool_calls"),
    ]


class FakeOpenAI:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kw):
        self.calls.append({**kw, "messages": [dict(m) for m in kw["messages"]]})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return iter(item)


@pytest.fixture
def groq_settings():
    return Settings(llm_provider="groq", groq_api_key="gsk_test", anthropic_api_key=None,
                    offline_mode=False, log_level="WARNING", llm_max_tool_iterations=3)


def install(monkeypatch, script):
    fake = FakeOpenAI(script)
    monkeypatch.setattr(llm_openai, "get_client", lambda s: fake)
    return fake


def _err(cls, status, msg):
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return cls(msg, response=httpx.Response(status, request=req), body=None)


def test_settings_pick_groq_defaults(groq_settings):
    assert groq_settings.llm_enabled and groq_settings.model == "openai/gpt-oss-120b"
    assert groq_settings.base_url == "https://api.groq.com/openai/v1"


def test_tool_loop_with_streamed_arguments(monkeypatch, session, groq_settings):
    fake = install(monkeypatch, [
        tool_turn("run_sql", {"sql": "SELECT region, SUM(revenue) AS r FROM sales_orders GROUP BY 1 ORDER BY 2 DESC",
                              "purpose": "Revenue by region"}),
        text_turn("**North** leads.\n\nFOLLOWUPS: a | b | c", reasoning="Need revenue by region."),
    ])
    events = list(run_turn(session, "Which region has the highest revenue?", groq_settings))
    types = [e.type for e in events]
    assert "sql" in types and "chart" in types and "thinking" in types  # chart via auto-chart backstop
    done = events[-1].data
    assert done["mode"] == "llm" and done["answer"].startswith("**North**") and done["followups"] == ["a", "b", "c"]
    first = fake.calls[0]
    assert first["model"] == "openai/gpt-oss-120b" and first["reasoning_effort"] == "medium"
    assert first["messages"][0]["role"] == "system" and "<data_schema>" in first["messages"][0]["content"]
    assert first["messages"][1] == {"role": "user", "content": "Which region has the highest revenue?"}
    tool_msg = fake.calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "call_1" and "North" in tool_msg["content"]


def test_malformed_tool_call_is_retried(monkeypatch, session, groq_settings):
    fake = install(monkeypatch, [
        _err(openai.BadRequestError, 400, "tool_use_failed: Failed to call a function"),
        text_turn("ok"),
    ])
    events = list(run_turn(session, "q", groq_settings))
    assert events[-1].data["answer"] == "ok" and len(fake.calls) == 2
    assert fake.calls[1]["temperature"] > fake.calls[0]["temperature"]


def test_bad_json_arguments_returned_as_error(monkeypatch, session, groq_settings):
    bad = [chunk(tool_calls=[NS(index=0, id="c1", function=NS(name="run_sql", arguments="{not json"))]),
           chunk(finish="tool_calls")]
    fake = install(monkeypatch, [bad, text_turn("fixed")])
    list(run_turn(session, "q", groq_settings))
    tool_msg = fake.calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "invalid JSON" in tool_msg["content"]


def test_rate_limit_before_output_falls_back_offline(monkeypatch, session, groq_settings):
    install(monkeypatch, [_err(openai.RateLimitError, 429, "rate limited")])
    events = list(run_turn(session, "Which region generated the highest revenue?", groq_settings))
    assert any(e.type == "notice" for e in events)
    assert events[-1].data["mode"] == "offline" and "**North**" in events[-1].data["answer"]
    assert [m["role"] for m in session.messages] == ["user", "assistant"]


def test_iteration_cap_forces_answer(monkeypatch, session, groq_settings):
    loop = [tool_turn("run_sql", {"sql": "SELECT 1", "purpose": "x"}, call_id=f"c{i}") for i in range(3)]
    fake = install(monkeypatch, loop + [text_turn("Done.")])
    events = list(run_turn(session, "loop", groq_settings))
    assert events[-1].data["answer"] == "Done." and fake.calls[-1]["tool_choice"] == "none"


def test_condensed_history_drops_old_tool_traffic():
    msgs = []
    for i in range(4):
        msgs += [{"role": "user", "content": f"q{i}"},
                 {"role": "assistant", "content": None, "tool_calls": [{"id": f"t{i}"}]},
                 {"role": "tool", "tool_call_id": f"t{i}", "content": "big result " * 100},
                 {"role": "assistant", "content": f"a{i}"}]
    out = condensed_history(msgs)
    assert [m["content"] for m in out[:6]] == ["q0", "a0", "q1", "a1", "q2", "a2"]
    assert out[6:] == msgs[12:]
    roles = [m["role"] for m in out]
    assert roles.count("tool") == 1  # only the most recent turn keeps its tool results


def test_auto_chart_when_model_skips_create_chart(monkeypatch, session, groq_settings):
    install(monkeypatch, [
        tool_turn("run_sql", {"sql": "SELECT region, SUM(revenue) AS total FROM sales_orders GROUP BY 1 ORDER BY 2 DESC",
                              "purpose": "x"}),
        text_turn("**North** leads."),
    ])
    events = list(run_turn(session, "Which region has the highest revenue?", groq_settings))
    chart = next(e for e in events if e.type == "chart")
    assert chart.data["x"] == "region" and chart.data["y"] == ["total"] and len(chart.data["data"]) == 4


def test_midstream_tool_validation_error_is_retried(monkeypatch, session, groq_settings):
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    err = openai.APIError("Tool call validation failed: /group_by expected string, but got null",
                          request=req, body=None)
    fake = install(monkeypatch, [err, text_turn("ok")])
    events = list(run_turn(session, "q", groq_settings))
    assert events[-1].data["answer"] == "ok" and len(fake.calls) == 2


def test_null_optional_args_are_accepted(session):
    from app.agent.tools import execute_tool

    out = execute_tool(session, "detect_anomalies", {"table": "sales_orders", "column": "revenue",
                                                     "mode": "rows", "group_by": None, "freq": None})
    assert not out.is_error


def test_openai_tool_schemas_allow_null_optionals():
    from app.agent.llm_openai import OPENAI_TOOLS

    params = next(t for t in OPENAI_TOOLS if t["function"]["name"] == "detect_anomalies")["function"]["parameters"]
    assert params["properties"]["group_by"]["type"] == ["string", "null"]
    assert params["properties"]["table"]["type"] == "string"  # required stays strict


def test_condensed_history_caps_old_turns():
    from app.agent.llm_openai import CONDENSED_TURNS_KEPT

    msgs = []
    for i in range(12):
        msgs += [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": "x" * 5000}]
    out = condensed_history(msgs)
    assert len(out) == 2 * (CONDENSED_TURNS_KEPT + 1)
    assert out[0]["content"] == f"q{11 - CONDENSED_TURNS_KEPT}"
    assert all(len(m["content"]) < 800 for m in out[:-2])


def test_interrupted_turn_is_closed_before_next_question():
    msgs = [{"role": "user", "content": "q0"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "t0"}]},
            {"role": "tool", "tool_call_id": "t0", "content": "r"},
            {"role": "user", "content": "q1"}]
    out = condensed_history(msgs)
    roles = [m["role"] for m in out]
    assert "tool" not in roles or roles[roles.index("tool") + 1] == "assistant"
    for a, b in zip(out, out[1:], strict=False):
        assert not (a["role"] == "tool" and b["role"] == "user")


def test_error_mid_turn_then_next_turn_still_uses_llm(monkeypatch, session, groq_settings):
    fake = install(monkeypatch, [
        tool_turn("run_sql", {"sql": "SELECT 1 AS a", "purpose": "x"}),
        _err(openai.RateLimitError, 429, "tokens per minute"),
        text_turn("second answer"),
    ])
    first = list(run_turn(session, "q1", groq_settings))
    assert any(e.type == "error" for e in first)
    second = list(run_turn(session, "q2", groq_settings))
    assert second[-1].data["mode"] == "llm" and second[-1].data["answer"] == "second answer"
    sent = fake.calls[-1]["messages"]
    for a, b in zip(sent, sent[1:], strict=False):
        assert not (a["role"] == "tool" and b["role"] == "user")


def test_reasoning_exhaustion_retries_with_low_effort(monkeypatch, session, groq_settings):
    exhausted = [chunk(reasoning="thinking " * 50), chunk(finish="length")]
    fake = install(monkeypatch, [exhausted, text_turn("final answer")])
    events = list(run_turn(session, "q", groq_settings))
    assert events[-1].data["answer"] == "final answer"
    assert fake.calls[0]["reasoning_effort"] == "medium" and fake.calls[1]["reasoning_effort"] == "low"
    assert [m["role"] for m in session.messages] == ["user", "assistant"]


def test_output_budget_fits_groq_tpm(groq_settings):
    from app.agent.llm_openai import OPENAI_TOOLS, estimate_tokens, output_budget

    req = {"messages": [{"role": "system", "content": "x" * 10_000}], "tools": OPENAI_TOOLS}
    budget = output_budget(req, groq_settings)
    assert estimate_tokens(req) + budget <= 8000
    big = {"messages": [{"role": "system", "content": "x" * 40_000}], "tools": OPENAI_TOOLS}
    assert output_budget(big, groq_settings) == 1024  # floor
    paid = groq_settings.model_copy(update={"llm_tpm_budget": 0})
    assert output_budget(req, paid) == 8192
