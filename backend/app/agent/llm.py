"""Claude-powered planner: a hand-written tool-use loop with streaming.

See docs/adr/0003-agent-tool-calling-with-offline-planner.md. History in
`session.messages` is append-only (full assistant content, including thinking and
tool_use blocks, is stored as returned) so prompt caching and preserved thinking work.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator
from typing import Any

import anthropic

from app.agent.events import Event, step
from app.agent.prompts import SYSTEM_PROMPT, schema_message
from app.agent.tools import TOOL_DEFINITIONS, execute_tool
from app.config import Settings
from app.core.session import Session

log = logging.getLogger(__name__)


class LLMUnavailable(Exception):
    """Raised before any answer text is produced, so the caller can fall back to offline."""


_client: anthropic.Anthropic | None = None


def get_client(settings: Settings) -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=2, timeout=120)
    return _client


def _schema_hash(session: Session) -> str:
    return hashlib.sha1(session.schema_text().encode()).hexdigest()


def run_llm_turn(session: Session, question: str, settings: Settings) -> Iterator[Event]:
    """Yield events for one user question. Final answer text is in the last 'answer' event."""
    client = get_client(settings)

    content: list[dict[str, Any]] = []
    h = _schema_hash(session)
    if session.offline_context.get("llm_schema_hash") != h:
        content.append({"type": "text", "text": schema_message(session.schema_text())})
        session.offline_context["llm_schema_hash"] = h
    content.append({"type": "text", "text": question})
    session.messages.append({"role": "user", "content": content})

    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0, "iterations": 0}
    answer_text = ""
    produced_output = False

    extra: dict[str, Any] = {}
    if settings.llm_fallbacks:
        extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}

    max_iter = settings.llm_max_tool_iterations
    for iteration in range(max_iter + 1):
        final_round = iteration == max_iter
        usage["iterations"] += 1
        text_this_round = ""
        try:
            with client.beta.messages.stream(
                model=settings.model,
                max_tokens=settings.llm_max_tokens,
                system=[{"type": "text", "text": SYSTEM_PROMPT}],
                tools=TOOL_DEFINITIONS,
                tool_choice={"type": "none"} if final_round else {"type": "auto"},
                messages=session.messages,
                thinking={"type": "adaptive", "display": "summarized"},
                output_config={"effort": settings.llm_effort},
                cache_control={"type": "ephemeral"},
                **extra,
            ) as stream:
                for ev in stream:
                    if ev.type == "content_block_delta":
                        if ev.delta.type == "thinking_delta" and ev.delta.thinking:
                            produced_output = True
                            yield Event("thinking", {"text": ev.delta.thinking})
                        elif ev.delta.type == "text_delta":
                            produced_output = True
                            text_this_round += ev.delta.text
                            yield Event("token", {"text": ev.delta.text})
                    elif ev.type == "content_block_stop":
                        yield Event("thinking_end", {})
                message = stream.get_final_message()
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                anthropic.NotFoundError, anthropic.RateLimitError, anthropic.APIConnectionError,
                anthropic.InternalServerError, anthropic.BadRequestError) as exc:
            log.error("llm_error", extra={"error": str(exc), "type": type(exc).__name__,
                                          "iteration": iteration})
            if not produced_output:
                # Nothing shown to the user yet: the caller may answer offline instead.
                _rollback_if_unanswered(session, produced_output)
                raise LLMUnavailable(_friendly(exc)) from exc
            # Part of an answer already streamed: never mix in a second (offline) answer.
            yield Event("error", {"code": "llm_interrupted",
                                  "message": f"{_friendly(exc)} Please retry the question."})
            return

        session.messages.append({"role": "assistant", "content": message.content})
        u = message.usage
        for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                  "cache_creation_input_tokens"):
            usage[k] += getattr(u, k, 0) or 0

        if message.stop_reason == "refusal":
            yield Event("error", {"code": "refusal",
                                  "message": "The model declined this request."})
            return

        tool_uses = [b for b in message.content if b.type == "tool_use"]
        if message.stop_reason == "max_tokens" and tool_uses:
            # A truncated tool input must not run; tell the model and continue.
            session.messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                 "content": "Tool input was cut off (max_tokens). Use a shorter query."}
                for b in tool_uses]})
            continue

        if not tool_uses:
            answer_text = text_this_round
            break

        if text_this_round.strip():
            # Text before tool calls is narration, not the answer: move it to the trace.
            yield Event("narration", {"text": text_this_round})

        produced_output = True
        results: list[dict[str, Any]] = []
        try:
            for block in tool_uses:
                tool_input = block.input if isinstance(block.input, dict) else {}
                yield step("tool_call", _describe(block.name, tool_input), tool=block.name,
                           input=tool_input)
                out = execute_tool(session, block.name, tool_input)
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": out.content, "is_error": out.is_error})
                yield from out.events
                yield step("tool_result", out.summary, tool=block.name, error=out.is_error)
        finally:
            # Always pair every tool_use with a tool_result, even if the client disconnected
            # mid-turn (GeneratorExit), so the session history stays valid for the next turn.
            done = {r["tool_use_id"] for r in results}
            results += [{"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                         "content": "Not executed: the request was cancelled."}
                        for b in tool_uses if b.id not in done]
            session.messages.append({"role": "user", "content": results})

    yield Event("answer", {"text": answer_text, "usage": usage, "model": settings.model})


def _rollback_if_unanswered(session: Session, produced_output: bool) -> None:
    """Drop the dangling user message when the very first call failed, so the offline
    fallback can record a clean turn. Only ever removes the last, unanswered entry."""
    if not produced_output and session.messages and session.messages[-1]["role"] == "user":
        last = session.messages[-1]["content"]
        if isinstance(last, list) and all(b.get("type") == "text" for b in last if isinstance(b, dict)):
            session.messages.pop()
            session.offline_context.pop("llm_schema_hash", None)


def _friendly(exc: Exception) -> str:
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return "The AI service rejected the API key."
    if isinstance(exc, anthropic.NotFoundError):
        return "The configured model was not found."
    if isinstance(exc, anthropic.RateLimitError):
        return "The AI service is rate-limited right now."
    if isinstance(exc, anthropic.BadRequestError):
        return f"The AI service rejected the request ({getattr(exc, 'message', exc)})."
    return "The AI service is temporarily unavailable."


def _describe(name: str, args: dict[str, Any]) -> str:
    if name == "run_sql":
        return args.get("purpose") or "Running a SQL query"
    if name == "create_chart":
        return f"Building a {args.get('chart_type', '')} chart: {args.get('title', '')}".strip()
    if name == "detect_anomalies":
        mode = "periods" if args.get("mode") == "time_series" else "rows"
        by = f" within {args['group_by']}" if args.get("group_by") else ""
        return f"Scanning {args.get('table')}.{args.get('column')} for unusual {mode}{by}"
    if name == "forecast":
        return f"Forecasting {args.get('value_column')} {args.get('periods', 3)} {args.get('freq', 'month')}s ahead"
    if name == "profile_dataset":
        return f"Profiling {args.get('table')}"
    if name == "find_values":
        return f"Looking up values like '{args.get('query')}'"
    return name
