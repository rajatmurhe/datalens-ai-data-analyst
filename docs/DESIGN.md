# DataLens — System Design

An AI data analyst: upload CSVs, ask questions in plain English, get answers backed by
real queries, charts, anomaly explanations and the reasoning behind each step.

## 1. Requirements

### Functional
| # | Requirement (from brief) | How it is met |
|---|---|---|
| F1 | Upload and validate one or more CSVs | `POST /api/sessions/{id}/files` → type inference, size/encoding/header checks, data-quality report |
| F2 | Answer natural-language questions | LLM agent with tool calling over DuckDB |
| F3 | Business insights and summaries | `profile_dataset` tool + insight-oriented system prompt |
| F4 | Charts (bar, line, pie, scatter, area, histogram) | `create_chart` tool returns a declarative chart spec, rendered by the UI |
| F5 | SQL / Pandas code | Every number comes from executed SQL; the SQL and an equivalent Pandas snippet are shown |
| F6 | Anomaly detection with explanations | `detect_anomalies` tool: robust z-score (MAD), IQR and time-series residuals, each flag has a plain-English reason |
| F7 | Explain reasoning | Agent steps (plan → tool calls → results → answer) are streamed and shown as a trace |
| F8 | Conversation context | Server-side session holds message history incl. tool results; follow-ups like "now by month" work |

### Bonus features in scope
Multi-file analysis (joins across tables), dashboard generation, data-quality checks,
forecasting, agentic tool calling, caching, optional API-key auth, report export
(Markdown/HTML), SSE streaming, structured logging + per-turn metrics, evaluation harness.

### Non-functional
- **Correctness over fluency**: the model must never invent numbers. Every figure in an answer
  comes from a tool result in the same turn.
- **Safety**: SQL is read-only, single-statement, row-capped and time-limited. No arbitrary
  Python execution.
- **Latency**: first streamed token < 2 s; typical question answered in 3–8 s.
- **Runs without an API key**: an offline planner handles the common question types so the app,
  tests and evals work on any machine.
- **Scale target**: single-user to small-team demo; files up to 100 MB; sessions in memory.

### Constraints / assumptions
- Data is tabular CSV with a header row. Excel/Parquet are out of scope (easy to add).
- Sessions are ephemeral (in-memory, TTL 2 h). No persistence of user data on disk beyond the
  upload's temp file, which is deleted after load.
- One LLM provider (Anthropic Claude) behind a small interface.

## 2. High-level design

```
 Browser (React + Vite + Recharts)
   │  REST (upload, session, export)      SSE (chat stream)
   ▼
 FastAPI ── middleware: request-id, auth (optional), error envelope, JSON logs
   │
   ├── SessionStore (in-memory, TTL, LRU)
   │      └── Session: DuckDB in-memory conn · tables · history · query cache
   │
   ├── Ingestion: CSV sniff → DuckDB read_csv → schema + quality report
   │
   ├── Agent loop
   │      ├── ClaudePlanner  (tool calling, streaming)     ← ANTHROPIC_API_KEY set
   │      └── OfflinePlanner (intent rules → same tools)    ← no key / tests
   │
   └── Tools (pure, typed, unit-tested)
          list_tables · describe_table · run_sql · create_chart
          detect_anomalies · forecast · profile_dataset · data_quality
```

### Why this shape
- **Tools are the product.** The LLM decides *what* to do; deterministic, tested code does the
  math. This keeps answers auditable and lets an offline planner reuse the same tools.
- **DuckDB in-process** gives full SQL (window functions, joins across uploaded files, date
  functions) with zero infrastructure, and is fast on 100 MB CSVs.
- **Chart spec, not chart images.** The backend returns `{type, x, y, series, data}`; the UI
  renders it interactively. Specs are small, testable and exportable.

## 3. Deep dive

### 3.1 API
| Method | Path | Purpose |
|---|---|---|
| POST | `/api/sessions` | Create session → `{session_id}` |
| GET | `/api/sessions/{id}` | Tables, schemas, quality reports, history |
| POST | `/api/sessions/{id}/files` | Upload 1..n CSVs (multipart) |
| DELETE | `/api/sessions/{id}/tables/{name}` | Remove a table |
| POST | `/api/sessions/{id}/sample` | Load bundled sample datasets |
| POST | `/api/sessions/{id}/chat` | Ask a question; `text/event-stream` response |
| GET | `/api/sessions/{id}/dashboard` | Auto-generated KPI + chart dashboard |
| GET | `/api/sessions/{id}/export?format=md\|html` | Conversation report |
| GET | `/api/health` | Liveness + mode (llm/offline) |

Errors use one envelope: `{"error": {"code": "...", "message": "...", "request_id": "..."}}`.

### 3.2 SSE event protocol (chat)
```
event: step      {"kind":"thinking","text":"..."}            reasoning / plan
event: step      {"kind":"tool_call","tool":"run_sql","input":{...}}
event: step      {"kind":"tool_result","tool":"run_sql","summary":"12 rows","ms":14}
event: sql       {"sql":"...","pandas":"..."}
event: table     {"columns":[...],"rows":[...]}
event: chart     {chart spec}
event: anomalies {"items":[{"row":..., "reason":"..."}]}
event: token     {"text":"..."}                               streamed answer text
event: done      {"usage":{...},"latency_ms":...}
event: error     {"code":"...","message":"..."}
```

### 3.3 Data model (per session)
```
Session
  id, created_at, last_seen
  conn: duckdb.DuckDBPyConnection (in-memory)
  tables: {name → TableInfo(columns[name,type,nulls,distinct,sample], rows, source_file, quality)}
  messages: list[LLM message]      # full tool-use history for context
  turns: list[Turn]                # UI-facing record: question, answer, sql, charts, steps
  cache: LRU[(sql) → result]       # invalidated when tables change
```

### 3.4 Agent loop
1. Build system prompt with the live schema of every table (columns, types, sample values,
   row counts) — the model never has to guess column names.
2. Call Claude with tools; stream text; on `tool_use` run the tool, append `tool_result`, loop.
3. Hard cap of 8 tool iterations per question; tool errors are returned to the model as
   `is_error` results so it can self-correct (e.g. fix a bad column name).
4. History older than the last N turns is trimmed to question + final answer to bound tokens.

### 3.5 SQL safety
- Parse with DuckDB `extract_statements`; reject anything but one `SELECT`.
- Block `COPY`, `ATTACH`, `INSTALL`, `LOAD`, file-reading table functions (`read_csv`, …).
- DuckDB `enable_external_access=false` after ingestion.
- Results capped at 1 000 rows to the model (200 shown), query timeout 10 s via `interrupt()`.

### 3.6 Anomaly detection
| Method | When | Reason text example |
|---|---|---|
| Robust z-score (median/MAD) | numeric column | "revenue 48 900 is 9.1 MADs above the median 1 240" |
| IQR fence | numeric, skewed | "quantity 0 is below the lower fence 2 (Q1 − 1.5·IQR)" |
| Time-series residual | metric aggregated by date | "2024-07 revenue is 63 % below its 3-month rolling median" |
| Rule checks | data quality | negative prices, future dates, duplicates |

Robust statistics are used because a single extreme value inflates mean/stdev and hides itself.

### 3.7 Caching
Per-session LRU on normalised SQL → result. Cleared when a table is added/removed.

### 3.8 Error handling
- Upload: per-file result (`ok` / `error` with reason); one bad file doesn't fail the batch.
- LLM: retries with backoff on 429/5xx (SDK), then falls back to the offline planner and says so.
- Tool errors: returned to the model; never crash the stream.

## 4. Scale and reliability
Single process, in-memory sessions: right for a demo/team tool. To grow:
- Move sessions to Redis + DuckDB files on a volume (or MotherDuck) for multi-instance.
- Put uploads in object storage; ingest asynchronously for >1 GB files.
- Add OpenTelemetry traces per tool call; export token cost per session.

## 5. Trade-offs
| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Query engine | DuckDB | Pandas only | Real SQL the user can copy; joins; speed |
| Code execution | SQL only, Pandas shown as equivalent | Sandboxed Python exec | Exec of LLM Python is a large attack surface for little gain |
| Charts | Spec → Recharts | Matplotlib PNG | Interactive, smaller, testable |
| Frontend | React + Vite | Streamlit | Streaming trace UI, custom layout, looks like a product |
| State | In-memory | Postgres/Redis | Zero setup; documented upgrade path |
| LLM | Claude tool calling | LangChain agent | Fewer layers, full control of loop and errors |
