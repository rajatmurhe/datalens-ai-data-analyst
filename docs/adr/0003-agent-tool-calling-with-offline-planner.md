# ADR-0003: Claude tool calling, with an offline planner over the same tools

**Status:** Accepted
**Date:** 2026-12-08

## Context
The app must answer free-form questions, and it must be easy for a reviewer to run. Not every
reviewer will have an LLM API key, and tests must be deterministic.

## Decision
- Primary path: a hand-written agent loop using the Anthropic Messages API with tool calling
  and streaming. The model plans, calls tools, reads results, and writes the answer.
- Fallback path: an `OfflinePlanner` that maps common intents (top-N, trend, breakdown,
  anomalies, forecast, summary, SQL) to the same tools with rule-based parameter extraction.
- Both planners emit the same event stream, so the UI and tests don't care which ran.

## Options considered
| Option | Control | Deps | Notes |
|---|---|---|---|
| **Own loop on Messages API (chosen)** | Full | `anthropic` | Clear errors, iteration cap, streaming |
| LangChain / LlamaIndex agent | Medium | Heavy | Abstractions hide failures; version churn |
| Text-to-SQL single shot | Low | Light | No self-correction, no charts/anomalies |

## Consequences
- The offline planner is less capable on unusual questions; the UI labels which mode ran.
- The tool layer is the contract; adding a capability means one tool + one schema.
- The LLM falls back to offline on repeated API failure instead of failing the request.
