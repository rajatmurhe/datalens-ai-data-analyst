"""Agent loop for OpenAI-compatible providers (Groq, OpenRouter).

Same contract as app/agent/llm.py: the same system prompt, the same tools, the same
event stream, and the same rule that every number must come from a tool result. Only
the wire format differs (chat.completions with function tools).

Provider notes (Groq):
* Free-tier limits are tight (a few thousand tokens per minute), so older turns are
  condensed to question + final answer before each request, and the SDK backs off
  on 429 using the server's retry-after.
* A model can occasionally emit a malformed tool call, which Groq rejects with HTTP 400
  ("tool_use_failed"); that request is retried a couple of times.
* gpt-oss / qwen models stream their reasoning in a separate `reasoning` field, shown in
  the UI's reasoning trace.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import openai

from app.agent.events import Event, step
from app.agent.llm import LLMUnavailable, _describe
from app.agent.prompts import SYSTEM_PROMPT, schema_message
from app.agent.tools import TOOL_DEFINITIONS, execute_tool
from app.config import Settings
from app.core.session import Session

log = logging.getLogger(__name__)

FULL_TURNS_KEPT = 1  # most recent turns sent with their tool calls; older ones condensed
CONDENSED_TURNS_KEPT = 4  # older turns kept as question + short answer; the rest dropped
CONDENSED_ANSWER_CHARS = 700
TOOL_RETRIES = 2

_clients: dict[tuple[str, str], openai.OpenAI] = {}

def _nullable_optionals(schema: dict[str, Any]) -> dict[str, Any]:
    """Groq validates tool arguments server-side; models often send null for optional fields,
    so optional properties accept null (execute_tool drops nulls before validation)."""
    required = set(schema.get("required", []))
    props = {}
    for name, prop in schema.get("properties", {}).items():
        if name not in required and isinstance(prop.get("type"), str):
            prop = {**prop, "type": [prop["type"], "null"]}
            if "enum" in prop:
                prop["enum"] = [*prop["enum"], None]
        props[name] = prop
    return {**schema, "properties": props}


OPENAI_TOOLS = [
    {"type": "function", "function": {"name": t["name"], "description": t["description"],
                                      "parameters": _nullable_optionals(t["input_schema"])}}
    for t in TOOL_DEFINITIONS
]
MAX_TOOL_CHARS = 4000  # keep tool results small: free tiers count every input token


def get_client(settings: Settings) -> openai.OpenAI:
    key = (settings.base_url or "", settings.api_key or "")
    if key not in _clients:
        headers = {"X-Title": "DataLens"} if settings.llm_provider == "openrouter" else None
        _clients[key] = openai.OpenAI(api_key=settings.api_key, base_url=settings.base_url,
                                      max_retries=4, timeout=120, default_headers=headers)
    return _clients[key]


def _reasoning_kwargs(settings: Settings) -> dict[str, Any]:
    model = settings.model.lower()
    if settings.llm_provider == "groq" and ("gpt-oss" in model or "qwen" in model):
        effort = {"xhigh": "high", "max": "high"}.get(settings.llm_effort, settings.llm_effort)
        return {"reasoning_effort": effort if effort in ("low", "medium", "high") else "medium"}
    return {}


def _close_interrupted_turns(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A turn that failed after its tool results leaves `tool` messages followed directly by
    the next user message, which providers reject. Insert a short assistant reply there."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] == "user" and out and out[-1]["role"] == "tool":
            out.append({"role": "assistant", "content": "(The previous answer was interrupted.)"})
        out.append(m)
    return out


def condensed_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the last FULL_TURNS_KEPT turns verbatim; reduce older turns to the user's message
    and the final assistant answer, dropping tool calls and results (they're the bulk)."""
    messages = _close_interrupted_turns(messages)
    starts = [i for i, m in enumerate(messages) if m["role"] == "user"]
    if len(starts) <= FULL_TURNS_KEPT:
        return messages
    cut = starts[-FULL_TURNS_KEPT]
    out: list[dict[str, Any]] = []
    bounds = [i for i in starts if i < cut] + [cut]
    pairs = list(zip(bounds, bounds[1:], strict=False))[-CONDENSED_TURNS_KEPT:]
    for a, b in pairs:
        turn = messages[a:b]
        out.append(turn[0])
        final = next((m for m in reversed(turn) if m["role"] == "assistant"
                      and m.get("content") and not m.get("tool_calls")), None)
        text = (final or {}).get("content") or "(no answer)"
        if len(text) > CONDENSED_ANSWER_CHARS:
            text = text[:CONDENSED_ANSWER_CHARS] + " …"
        out.append({"role": "assistant", "content": text})
    return out + messages[cut:]


def estimate_tokens(request: dict[str, Any]) -> int:
    """Rough input-token estimate (~3.5 chars per token) for budgeting, incl. tool schemas."""
    chars = len(json.dumps(request["messages"], default=str)) + len(json.dumps(request["tools"]))
    return int(chars / 3.5)


def output_budget(request: dict[str, Any], settings: Settings) -> int:
    """max_tokens that keeps input + output within the provider's per-minute budget."""
    cap = min(settings.llm_max_tokens, 8192)
    if not settings.tpm_budget:
        return cap
    room = settings.tpm_budget - estimate_tokens(request) - 400  # safety margin
    return max(1024, min(cap, room))


def run_openai_turn(session: Session, question: str, settings: Settings) -> Iterator[Event]:
    client = get_client(settings)

    # The schema rides in the system message (rebuilt each request), so old turns can be
    # pruned freely without the model losing the table definitions.
    system = SYSTEM_PROMPT + "\n\n" + schema_message(session.schema_text())
    session.messages.append({"role": "user", "content": question})

    usage = {"input_tokens": 0, "output_tokens": 0, "iterations": 0}
    produced_output = False
    answer_text = ""
    max_iter = settings.llm_max_tool_iterations

    for iteration in range(max_iter + 1):
        final_round = iteration == max_iter
        usage["iterations"] += 1
        request = {
            "model": settings.model,
            "messages": [{"role": "system", "content": system},
                         *condensed_history(session.messages)],
            "tools": OPENAI_TOOLS,
            "tool_choice": "none" if final_round else "auto",
            "temperature": 0.2,
            "max_tokens": 8192,  # sized below to the per-minute budget
            "stream": True,
            **_reasoning_kwargs(settings),
        }
        request["max_tokens"] = output_budget(request, settings)
        text_round, calls, finish = "", {}, None
        for attempt in range(TOOL_RETRIES + 1):
            try:
                text_round, calls, finish = "", {}, None
                for kind, payload in _stream(client, request, usage):
                    if kind == "reasoning":
                        produced_output = True
                        yield Event("thinking", {"text": payload})
                    elif kind == "reasoning_end":
                        yield Event("thinking_end", {})
                    elif kind == "token":
                        produced_output = True
                        text_round += payload
                        yield Event("token", {"text": payload})
                    elif kind == "calls":
                        calls = payload
                    elif kind == "finish":
                        finish = payload
                break
            except (openai.BadRequestError, openai.APIError) as exc:
                if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError,
                                    openai.NotFoundError, openai.RateLimitError,
                                    openai.APIConnectionError, openai.InternalServerError)):
                    yield from _fail(session, exc, produced_output)
                    return
                msg = str(exc).lower()
                # Groq rejects malformed or schema-invalid tool calls (HTTP 400 before the stream,
                # or an error event mid-stream); a retry usually succeeds.
                malformed_call = "tool" in msg and ("failed" in msg or "invalid" in msg)
                if malformed_call and attempt < TOOL_RETRIES and not text_round:
                    log.warning("tool_call_retry", extra={"attempt": attempt + 1})
                    request["temperature"] = min(1.0, request["temperature"] + 0.3)
                    continue
                yield from _fail(session, exc, produced_output)
                return

        tool_calls = [calls[i] for i in sorted(calls)]
        assistant: dict[str, Any] = {"role": "assistant", "content": text_round or None}
        if tool_calls:
            assistant["tool_calls"] = [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                for c in tool_calls]
        session.messages.append(assistant)

        if not tool_calls and finish == "length" and not text_round.strip() \
                and request.get("reasoning_effort") not in (None, "low"):
            # All output went to reasoning: retry this step once with low reasoning effort.
            session.messages.pop()
            log.warning("reasoning_exhausted_retry")
            request["reasoning_effort"] = "low"
            settings = settings.model_copy(update={"llm_effort": "low"})
            continue

        if not tool_calls:
            answer_text = text_round
            if finish == "length":
                answer_text += "\n\n_(Answer cut off at the token limit.)_"
            break

        if text_round.strip():
            yield Event("narration", {"text": text_round})

        produced_output = True
        done: set[str] = set()
        try:
            for c in tool_calls:
                try:
                    args = json.loads(c["arguments"] or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be a JSON object")
                except (json.JSONDecodeError, ValueError) as exc:
                    session.messages.append({"role": "tool", "tool_call_id": c["id"],
                                             "content": f"Error: invalid JSON arguments ({exc}). Retry."})
                    done.add(c["id"])
                    yield step("tool_result", "invalid tool arguments", tool=c["name"], error=True)
                    continue
                yield step("tool_call", _describe(c["name"], args), tool=c["name"], input=args)
                out = execute_tool(session, c["name"], args)
                content = ("Error: " if out.is_error and not out.content.startswith("Error") else "") + out.content
                if len(content) > MAX_TOOL_CHARS:
                    content = content[:MAX_TOOL_CHARS] + "\n…(truncated; aggregate further if you need more)"
                session.messages.append({"role": "tool", "tool_call_id": c["id"], "content": content})
                done.add(c["id"])
                yield from out.events
                yield step("tool_result", out.summary, tool=c["name"], error=out.is_error)
        finally:
            # Every tool call must have a result, even if the client disconnected mid-turn.
            for c in tool_calls:
                if c["id"] not in done:
                    session.messages.append({"role": "tool", "tool_call_id": c["id"],
                                             "content": "Not executed: the request was cancelled."})

    yield Event("answer", {"text": answer_text, "usage": usage, "model": settings.model})


def _stream(client: openai.OpenAI, request: dict[str, Any], usage: dict[str, int]):
    """Yield ('reasoning'|'token', text), then ('calls', {...}) and ('finish', reason)."""
    calls: dict[int, dict[str, str]] = {}
    finish = None
    in_reasoning = False
    stream = client.chat.completions.create(**request)
    for chunk in stream:
        u = getattr(chunk, "usage", None)
        groq_meta = getattr(chunk, "x_groq", None) or (chunk.model_extra or {}).get("x_groq")
        if not u and groq_meta:  # Groq reports usage in x_groq on the final chunk
            u = groq_meta.get("usage") if isinstance(groq_meta, dict) else getattr(groq_meta, "usage", None)
        if u:
            usage["input_tokens"] += _get(u, "prompt_tokens")
            usage["output_tokens"] += _get(u, "completion_tokens")
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        delta = choice.delta
        reasoning = getattr(delta, "reasoning", None) or (delta.model_extra or {}).get("reasoning")
        if reasoning:
            in_reasoning = True
            yield "reasoning", reasoning
        if delta.content:
            if in_reasoning:
                in_reasoning = False
                yield "reasoning_end", None
            yield "token", delta.content
        for tc in delta.tool_calls or []:
            slot = calls.setdefault(tc.index or 0, {"id": "", "name": "", "arguments": ""})
            if tc.id:
                slot["id"] = tc.id
            if tc.function and tc.function.name:
                slot["name"] += tc.function.name
            if tc.function and tc.function.arguments:
                slot["arguments"] += tc.function.arguments
        if choice.finish_reason:
            finish = choice.finish_reason
    if in_reasoning:
        yield "reasoning_end", None
    for i, c in calls.items():
        c["id"] = c["id"] or f"call_{i}"
    yield "calls", calls
    yield "finish", finish


def _get(u: Any, key: str) -> int:
    return int((u.get(key) if isinstance(u, dict) else getattr(u, key, 0)) or 0)


def _fail(session: Session, exc: Exception, produced_output: bool) -> Iterator[Event]:
    log.error("llm_error", extra={"error": str(exc)[:300], "type": type(exc).__name__})
    message = _friendly(exc)
    if not produced_output:
        # Nothing shown yet: drop the unanswered question so the offline analyst can take over.
        if session.messages and session.messages[-1]["role"] == "user":
            session.messages.pop()
        raise LLMUnavailable(message) from exc
    yield Event("error", {"code": "llm_interrupted", "message": f"{message} Please retry the question."})


def _friendly(exc: Exception) -> str:
    if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return "The AI provider rejected the API key."
    if isinstance(exc, openai.NotFoundError):
        return "The configured model was not found at the provider."
    if isinstance(exc, openai.RateLimitError):
        return "The AI provider's rate limit was reached (free tiers are small)."
    if isinstance(exc, openai.BadRequestError):
        return f"The AI provider rejected the request ({str(exc)[:200]})."
    return "The AI provider is temporarily unavailable."
