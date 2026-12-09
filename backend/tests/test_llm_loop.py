"""The Claude tool-use loop, tested against a scripted fake client (no network)."""

from __future__ import annotations

from types import SimpleNamespace as NS

import anthropic
import httpx2
import pytest

from app.agent import llm
from app.agent.runner import run_turn
from app.config import Settings


def _usage():
    return NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
              cache_creation_input_tokens=0)


def text_msg(text):
    return NS(content=[NS(type="text", text=text)], stop_reason="end_turn", usage=_usage())


def tool_msg(name, inp, tid="tu_1", preface=""):
    blocks = ([NS(type="text", text=preface)] if preface else []) + [
        NS(type="tool_use", id=tid, name=name, input=inp)]
    return NS(content=blocks, stop_reason="tool_use", usage=_usage())


class FakeStream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        for b in self.msg.content:
            if b.type == "text":
                yield NS(type="content_block_delta", delta=NS(type="text_delta", text=b.text))
            yield NS(type="content_block_stop")

    def get_final_message(self):
        return self.msg


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.beta = NS(messages=NS(stream=self._stream))

    def _stream(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})  # snapshot
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeStream(item)


@pytest.fixture
def llm_settings():
    return Settings(anthropic_api_key="test-key", offline_mode=False, log_level="WARNING",
                    llm_max_tool_iterations=3)


def install(monkeypatch, script):
    fake = FakeClient(script)
    monkeypatch.setattr(llm, "_client", fake)
    return fake


def test_tool_loop_runs_sql_and_answers(monkeypatch, session, llm_settings):
    fake = install(monkeypatch, [
        tool_msg("run_sql", {"sql": "SELECT region, SUM(revenue) AS r FROM sales_orders GROUP BY 1 ORDER BY 2 DESC",
                             "purpose": "Revenue by region"}, preface="Let me query."),
        text_msg("**North** leads.\n\n**How I got this**\n- summed revenue\n\nFOLLOWUPS: a | b | c"),
    ])
    events = list(run_turn(session, "Which region has the highest revenue?", llm_settings))
    types = [e.type for e in events]
    assert "sql" in types and "table" in types and "narration" in types
    done = events[-1].data
    assert done["mode"] == "llm" and done["answer"].startswith("**North**")
    assert done["followups"] == ["a", "b", "c"]
    assert done["usage"]["iterations"] == 2

    # First request carries the schema; the tool result is fed back with the right id.
    first_user = fake.calls[0]["messages"][0]["content"]
    assert "<data_schema>" in first_user[0]["text"] and "sales_orders" in first_user[0]["text"]
    second = fake.calls[1]["messages"]
    tool_result = second[-1]["content"][0]
    assert tool_result["type"] == "tool_result" and tool_result["tool_use_id"] == "tu_1"
    assert "North" in tool_result["content"] and not tool_result["is_error"]
    # history is append-only: user, assistant(tool_use), user(tool_result), assistant(text)
    assert [m["role"] for m in session.messages] == ["user", "assistant", "user", "assistant"]


def test_tool_error_is_fed_back_for_self_correction(monkeypatch, session, llm_settings):
    fake = install(monkeypatch, [
        tool_msg("run_sql", {"sql": "SELECT revnue FROM sales_orders", "purpose": "x"}),
        tool_msg("run_sql", {"sql": "SELECT SUM(revenue) FROM sales_orders", "purpose": "x"}, tid="tu_2"),
        text_msg("Total is **7.8M**."),
    ])
    list(run_turn(session, "total revenue?", llm_settings))
    err = fake.calls[1]["messages"][-1]["content"][0]
    assert err["is_error"] and "revnue" in err["content"]


def test_schema_sent_only_when_changed(monkeypatch, session, llm_settings):
    fake = install(monkeypatch, [text_msg("one"), text_msg("two")])
    list(run_turn(session, "q1", llm_settings))
    list(run_turn(session, "q2", llm_settings))
    second_user = fake.calls[1]["messages"][-1]["content"]
    assert len(second_user) == 1 and second_user[0]["text"] == "q2"


def test_iteration_cap_forces_final_answer(monkeypatch, session, llm_settings):
    loop = [tool_msg("run_sql", {"sql": "SELECT 1", "purpose": "x"}, tid=f"t{i}") for i in range(3)]
    fake = install(monkeypatch, loop + [text_msg("Done.")])
    events = list(run_turn(session, "loop forever", llm_settings))
    assert events[-1].data["answer"] == "Done."
    assert fake.calls[-1]["tool_choice"] == {"type": "none"}


def test_falls_back_to_offline_when_api_unavailable(monkeypatch, session, llm_settings):
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    install(monkeypatch, [anthropic.AuthenticationError(
        "bad key", response=httpx2.Response(401, request=req), body=None)])
    events = list(run_turn(session, "Which region generated the highest revenue?", llm_settings))
    assert any(e.type == "notice" for e in events)
    done = events[-1].data
    assert done["mode"] == "offline" and "**North**" in done["answer"]
    # dangling user message was rolled back; offline turn recorded as a clean pair
    assert [m["role"] for m in session.messages] == ["user", "assistant"]


def test_refusal_is_reported(monkeypatch, session, llm_settings):
    msg = NS(content=[], stop_reason="refusal", usage=_usage())
    install(monkeypatch, [msg])
    events = list(run_turn(session, "q", llm_settings))
    assert any(e.type == "error" and e.data["code"] == "refusal" for e in events)
    assert events[-1].type == "done"
