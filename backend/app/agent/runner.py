"""Runs one question end-to-end: chooses a planner, records the turn, emits SSE events."""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Iterator
from typing import Any

from app.agent.events import Event
from app.agent.llm import LLMUnavailable, run_llm_turn
from app.agent.llm_openai import run_openai_turn
from app.agent.offline import run_offline_turn
from app.config import Settings
from app.core.session import Session, Turn

log = logging.getLogger(__name__)

# Tolerant: models sometimes write "**Followups**:" or "Follow-ups:" instead of the exact tag.
_FOLLOWUPS = re.compile(r"^\s*[*_]*\s*follow[- ]?ups?\s*[*_]*\s*:\s*[*_]*\s*(.+)$",
                        re.MULTILINE | re.IGNORECASE)
ARTIFACT_TYPES = {"sql", "table", "chart", "anomalies", "forecast", "profile"}


def split_followups(text: str) -> tuple[str, list[str]]:
    m = _FOLLOWUPS.search(text)
    if not m:
        return text.strip(), []
    items = [s.strip(" .\"'") for s in m.group(1).split("|") if s.strip()]
    return (text[: m.start()] + text[m.end():]).strip(), items[:3]


def run_turn(session: Session, question: str, settings: Settings) -> Iterator[Event]:
    """Generator of SSE events. One question at a time per session.

    A plain (non-reentrant) Lock is used because Starlette may resume this generator on
    different worker threads; Lock, unlike RLock, can be released from any thread.
    """
    turn = Turn(id=uuid.uuid4().hex[:12], question=question.strip())
    start = time.perf_counter()
    if not session.turn_lock.acquire(blocking=False):
        yield Event("error", {"code": "busy", "message": "Still answering the previous question."})
        return
    try:
        yield Event("start", {"turn_id": turn.id, "mode": "llm" if settings.llm_enabled else "offline"})
        try:
            if settings.llm_enabled:
                turn.mode = "llm"
                try:
                    agent = run_llm_turn if settings.llm_provider == "anthropic" else run_openai_turn
                    yield from _record(turn, agent(session, turn.question, settings))
                except LLMUnavailable as exc:
                    log.warning("llm_fallback", extra={"reason": str(exc)})
                    turn.mode = "offline"
                    yield Event("notice", {"text": f"{exc} — answering with the offline analyst."})
                    yield from _offline(session, turn, note="The AI service was unavailable, so "
                                                           "this answer comes from the offline analyst.")
            else:
                yield from _offline(session, turn)
        except Exception as exc:  # noqa: BLE001 - always finish the stream cleanly
            log.exception("turn_failed")
            turn.error = str(exc)
            yield Event("error", {"code": "internal_error",
                                  "message": "Something went wrong answering this question."})

        if turn.mode == "llm" and not turn.error:
            chart = auto_chart(turn)
            if chart:
                turn.artifacts.append({"type": "chart", "data": chart})
                yield Event("chart", chart)

        turn.latency_ms = int((time.perf_counter() - start) * 1000)
        answer, followups = split_followups(turn.answer)
        turn.answer = answer
        session.turns.append(turn)
        log.info("turn_done", extra={"mode": turn.mode, "ms": turn.latency_ms, "usage": turn.usage,
                                     "artifacts": len(turn.artifacts), "error": bool(turn.error)})
        yield Event("done", {"turn_id": turn.id, "answer": answer, "followups": followups,
                             "mode": turn.mode, "usage": turn.usage, "latency_ms": turn.latency_ms})
    finally:
        session.turn_lock.release()


def _offline(session: Session, turn: Turn, note: str | None = None) -> Iterator[Event]:
    yield from _record(turn, run_offline_turn(session, turn.question, note=note))
    # Keep the LLM transcript coherent if the LLM is enabled later in the session.
    session.messages.append({"role": "user", "content": turn.question})
    session.messages.append({"role": "assistant", "content": turn.answer or "(no answer)"})


def _record(turn: Turn, events: Iterator[Event]) -> Iterator[Event]:
    thinking_buf: list[str] = []
    for ev in events:
        if ev.type == "answer":
            turn.answer = ev.data.get("text", "")
            turn.usage = ev.data.get("usage", {})
            continue  # the final text is delivered in 'done'
        if ev.type == "thinking":
            thinking_buf.append(ev.data["text"])
        elif ev.type == "thinking_end" and thinking_buf:
            turn.steps.append({"kind": "thinking", "text": "".join(thinking_buf)})
            thinking_buf.clear()
        elif ev.type == "step":
            turn.steps.append(dict(ev.data))
        elif ev.type == "narration":
            turn.steps.append({"kind": "narration", "text": ev.data["text"]})
        elif ev.type in ARTIFACT_TYPES:
            turn.artifacts.append({"type": ev.type, "data": ev.data})
        elif ev.type == "error":
            turn.error = ev.data.get("message")
        yield ev


def auto_chart(turn: Turn) -> dict[str, Any] | None:
    """Backstop: if the model answered a comparison without drawing a chart, chart the most
    recent result that has one label column and numeric columns with 3-50 rows."""
    if any(a["type"] == "chart" for a in turn.artifacts):
        return None
    tables = [a["data"] for a in turn.artifacts if a["type"] == "table"]
    sqls = [a["data"] for a in turn.artifacts if a["type"] == "sql"]
    for table, sql in zip(reversed(tables), reversed(sqls), strict=False):
        cols, rows = table["columns"], table["rows"]
        if not 3 <= len(rows) <= 50 or len(cols) < 2:
            continue
        numeric = [i for i in range(1, len(cols))
                   if all(isinstance(r[i], (int, float)) or r[i] is None for r in rows)]
        if isinstance(rows[0][0], (int, float)) or not numeric:
            continue
        x, y = cols[0], [cols[i] for i in numeric][:3]
        is_time = isinstance(rows[0][0], str) and re.match(r"^\d{4}-\d{2}", rows[0][0] or "")
        kind = "line" if is_time else ("horizontal_bar" if len(rows) > 6 else "bar")
        data = [{x: r[0], **{cols[i]: r[i] for i in numeric[:3]}} for r in rows]
        return {"type": kind, "title": f"{', '.join(y)} by {x}".replace("_", " "), "x": x, "y": y,
                "data": data, "x_label": x, "y_label": y[0] if len(y) == 1 else "",
                "sql": sql.get("sql")}
    return None


def turn_to_dict(turn: Turn) -> dict[str, Any]:
    return {
        "id": turn.id, "question": turn.question, "answer": turn.answer, "mode": turn.mode,
        "steps": turn.steps, "artifacts": turn.artifacts, "usage": turn.usage,
        "latency_ms": turn.latency_ms, "created_at": turn.created_at, "error": turn.error,
    }
