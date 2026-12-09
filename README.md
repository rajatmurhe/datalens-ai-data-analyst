# DataLens: an AI data analyst

[![CI](https://github.com/rajatmurhe/datalens-ai-data-analyst/actions/workflows/ci.yml/badge.svg)](https://github.com/rajatmurhe/datalens-ai-data-analyst/actions/workflows/ci.yml)

Upload one or more CSV files and ask questions in plain English. DataLens answers with
numbers from real queries. It draws charts that fit the question, explains anomalies,
shows the SQL and Pandas code behind each answer, and remembers the conversation.

<p align="center">
  <img src="docs/screenshots/02-answer-chart.png" width="880" alt="DataLens answering which region generated the highest revenue, with a bar chart and the SQL behind it">
</p>

**Demo video (29 s, live on Groq `gpt-oss-20b`; waits sped up ~10× and marked on screen):** [`docs/demo.mp4`](docs/demo.mp4) · **Architecture:** [below](#architecture) · **Design doc:** [`docs/DESIGN.md`](docs/DESIGN.md)

---

## Contents
- [What it does](#what-it-does)
- [Quick start](#quick-start)
- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [How it works](#how-it-works)
- [Testing and evaluation](#testing-and-evaluation)
- [API](#api)
- [Project layout](#project-layout)
- [Assumptions and implementation notes](#assumptions-and-implementation-notes)

## What it does

| Requirement | How DataLens handles it |
|---|---|
| Upload and validate one or more CSVs | Drag and drop several files at once. Each file is checked for size, encoding, binary content, empty files and duplicate or messy headers. Delimiters and types are detected automatically. A quality report (score, duplicates, missing values, negative amounts, future dates, mixed types) is built for every table. One bad file never fails the rest of the batch. |
| Answer questions in natural language | An LLM agent with **tool calling** plans the analysis and runs read-only SQL on DuckDB. When a query fails, it reads the error and fixes its own query. The provider is pluggable: **Groq** (free tier, `openai/gpt-oss-120b` by default), **Anthropic Claude**, or **OpenRouter**. |
| Business insights and summaries | `profile_dataset` precomputes facts the model can use (leaders and laggards, concentration, year-over-year change, peak month, quality caveats). Answers start with the direct answer, then the evidence. |
| Charts | Bar, horizontal bar, stacked bar, line, area, pie, scatter and histogram. The backend returns a chart spec and the React UI renders it interactively, with a hover tooltip and a table view. |
| SQL and Pandas code | The SQL behind every number is shown next to an equivalent Pandas snippet, with a copy button. |
| Anomaly detection with explanations | Robust z-scores (median/MAD) for individual rows, checked within comparable groups. Time-series residuals against a rolling median of neighbouring periods. Each flag says *what* is unusual, *by how much*, *what drives it* (for example, "quantity = 700 vs typical 3"), and the likely business cause. |
| Explain the reasoning | Every answer has a collapsible **Reasoning** trace (model thinking summaries, each tool call and its result) and ends with a **How I got this** section. |
| Conversation context | A server-side session keeps the full message history, including tool results. Follow-ups such as "what about as a pie chart?" or "generate SQL for this" work. |

**Bonus features implemented:** multi-file analysis (joins across uploaded files) · dashboard
generation · data-quality checks · forecasting (Holt-Winters with an 80% interval and a
backtest error) · agentic workflow with tool calling · fuzzy value search (`find_values`) ·
query caching · optional API-key authentication · report export (Markdown or standalone HTML
with charts) · streaming responses (SSE) · structured JSON logging with request IDs and
per-turn token and latency metrics · evaluation framework · dark mode.

**It runs without an API key.** With no key set, a deterministic **offline analyst**
answers the common question types with the same tools. Reviewers, tests and CI need
no secrets. If the LLM provider fails before answering (bad key, rate limit, outage), the app falls back to
the offline analyst and says so.

## Quick start

### Docker (recommended)

```bash
cp .env.example .env          # optional: set LLM_PROVIDER and its key (e.g. GROQ_API_KEY)
docker compose up --build
```

Open <http://localhost:8000> and click **Try it with sample sales data**.

### Local development

Requirements: Python 3.11+ and Node 20+.

```bash
make setup                    # venv + backend deps + frontend deps
make api                      # FastAPI on :8000 (reload)
make web                      # Vite on :5173, proxies /api to :8000
```

Then open <http://localhost:5173>. You can also run `npm run build` in `frontend/` and use only
`make api`: FastAPI serves the built UI on :8000.

### Configuration (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `anthropic` | `groq`, `anthropic` or `openrouter` |
| `GROQ_API_KEY` · `ANTHROPIC_API_KEY` · `OPENROUTER_API_KEY` | empty | The key for the chosen provider. Without it, the offline analyst runs. Groq keys are free at [console.groq.com](https://console.groq.com). |
| `LLM_MODEL` | per provider | Defaults: `openai/gpt-oss-120b` (Groq), `claude-opus-5-5` (Anthropic), `anthropic/claude-opus-5.5` (OpenRouter). Any model with tool calling works. |
| `LLM_EFFORT` | `medium` | Reasoning depth: `low`, `medium` or `high` (`xhigh`/`max` on Claude) |
| `LLM_FALLBACKS` | `true` | Claude only: server-side refusal fallback. Set `false` behind proxies that reject it. |
| `OFFLINE_MODE` | `false` | Forces the offline analyst |
| `APP_API_KEY` | empty | If set, `/api/*` requires the `X-API-Key` header (build the UI with `VITE_API_KEY`) |
| `MAX_UPLOAD_MB` · `SESSION_TTL_MINUTES` | 100 · 120 | Limits |

## Screenshots

| | |
|---|---|
| ![Anomaly detection with reasoning trace](docs/screenshots/04-anomalies.png) **Anomalies.** Flagged orders with the driver and the likely cause, plus the reasoning trace | ![Anomaly cards and charts](docs/screenshots/05-anomaly-cards.png) **Explanations.** Row and period anomalies, each with a plain-English reason |
| ![SQL and Pandas panel](docs/screenshots/03-sql-pandas.png) **Generate SQL.** The query behind the last answer, with a Pandas equivalent | ![Monthly revenue by region](docs/screenshots/06-trend-by-region.png) **Trends.** One series per region |
| ![Auto dashboard](docs/screenshots/07-dashboard.png) **Dashboard.** KPI tiles and charts chosen from column roles, plus data quality | ![Forecast in dark mode](docs/screenshots/08-forecast-dark.png) **Forecast.** Holt-Winters with an 80% interval and the backtest error |
| ![Underperforming products](docs/screenshots/09-underperforming-dark.png) **Underperformers.** An explicit definition (YoY decline or low share) with evidence | ![Home](docs/screenshots/01-home.png) **Start.** Upload files or load the samples |

## Architecture

```mermaid
flowchart LR
  subgraph Browser["Browser — React + Vite + Recharts"]
    UI["Chat · Reasoning trace · Charts<br/>SQL/Pandas · Dashboard · Export"]
  end

  subgraph API["FastAPI"]
    MW["Middleware<br/>request-id · API key · error envelope · JSON logs"]
    R["Routes<br/>sessions · files · chat (SSE) · dashboard · export"]
    RUN["Turn runner<br/>records steps & artifacts"]
    subgraph Planners
      LLM["LLM agent<br/>tool-use loop, streaming, reasoning<br/>Claude · Groq · OpenRouter"]
      OFF["Offline analyst<br/>intent rules → same tools"]
    end
    subgraph Tools["Tool layer (typed, validated, tested)"]
      T1["run_sql"]
      T2["create_chart"]
      T3["detect_anomalies"]
      T4["forecast"]
      T5["profile_dataset"]
      T6["find_values"]
    end
    subgraph Session["Session store (in-memory, TTL + LRU)"]
      DB[("DuckDB in-memory<br/>one table per CSV<br/>external access OFF")]
      H["Message history<br/>(append-only)"]
      C["Query cache (LRU)"]
    end
    ING["Ingestion<br/>sniff · type-infer · quality report"]
  end

  CL[["LLM provider<br/>Groq gpt-oss-120b · Claude Opus 5.5"]]

  UI -- "REST + SSE" --> MW --> R
  R --> ING --> DB
  R --> RUN --> LLM & OFF
  LLM <-- "messages + tools" --> CL
  LLM --> Tools
  OFF --> Tools
  Tools --> DB
  T1 --> C
  RUN --> H
```

The full design write-up covers requirements, API contracts, the SSE event protocol, the data
model, trade-offs and how this would scale. See [`docs/DESIGN.md`](docs/DESIGN.md). The key
decisions have their own ADRs:
[DuckDB](docs/adr/0001-duckdb-query-engine.md) ·
[SQL-only execution](docs/adr/0002-sql-only-execution.md) ·
[agent with an offline fallback](docs/adr/0003-agent-tool-calling-with-offline-planner.md).

## How it works

**1. Ingestion.** Each CSV is decoded (UTF-8, falling back to Windows-1252) and parsed by
DuckDB's sniffer on a throwaway connection. Column names are normalised and every column gets
a role: numeric, temporal, categorical, text or boolean. The data is then registered in the
session's private DuckDB. That connection runs with `enable_external_access=false` and a locked
configuration, so even a query that slipped past the validator could not read files or reach
the network.

**2. The agent loop.** There are two hand-written loops with the same contract: the same
prompt, tools, events and safety rules. `backend/app/agent/llm.py` uses the Anthropic Messages
API. `backend/app/agent/llm_openai.py` uses OpenAI-compatible chat completions for Groq and
OpenRouter. Writing the loops by hand keeps errors, iteration caps and streaming under the
app's control:

- The static system prompt is cached. The live schema (columns, types, ranges, sample values,
  null counts) is sent as part of the user turn, and only when it changes. The history is
  append-only, so prompt caching and preserved thinking keep working.
- Claude streams adaptive-thinking summaries and text. When it calls a tool, the tool runs and
  its result goes back as a `tool_result`. A failing tool returns `is_error` with a helpful
  message, such as `Column 'revnue' not found. Did you mean: revenue?`, so the model can fix
  its own call.
- There is a cap of 8 tool iterations. The final round sets `tool_choice: none` so the model
  must answer. Truncated tool inputs (`max_tokens`) are never executed, and refusals are
  reported to the user.
- Authentication, connection and rate-limit failures before any output trigger a fallback to
  the offline analyst for that question, and the UI says so.
- Groq specifics: older turns are condensed to question and answer to fit free-tier token
  limits. Malformed tool calls (HTTP 400 `tool_use_failed`) are retried. 429s back off using
  the server's `retry-after`. The model's streamed `reasoning` field feeds the reasoning trace.

**3. Tools** (`backend/app/agent/tools.py`) are the contract between the model and the data.
Each tool has a JSON schema for Claude and a Pydantic model that validates its input. Each
returns a compact text result for the model, capped at 12 KB, plus rich events for the UI.

**4. SQL safety** (`backend/app/core/sql_guard.py`). The SQL must be a single statement and
DuckDB must parse it as a `SELECT`. File and table functions (`read_*`, `*_scan`, `glob`,
`getenv`, …) are blocked. Results are capped at 1,000 rows and queries time out after 10 s
via `conn.interrupt()`. Because the model never runs Python, there is no code-execution
sandbox to escape ([ADR-0002](docs/adr/0002-sql-only-execution.md)).

**5. Anomaly detection** (`backend/app/analysis/anomaly.py`)

| Mode | Method | Why |
|---|---|---|
| Rows | Robust z-score, `(x − median) / (1.4826 · MAD)`, flagged at ≥ 3.5. Negative values in normally positive measures are flagged separately as likely refunds. | One extreme value inflates the mean and standard deviation enough to hide itself. Median and MAD do not have that problem. |
| Rows, auto-context | If more than 2% of rows look unusual overall, the tool tries each low-cardinality dimension and keeps the grouping that explains the spread. For example, revenue is judged within its product, which cuts flags from 458 to 63. | A £2,000 Data Migration order is normal. A £2,000 Card Reader order is not. |
| Drivers | Other numeric columns of a flagged row are scored too. The explanation names the one that is extreme ("Driven by unusual quantity = 700 vs typical 3"). | This separates a typo from a real large order. |
| Time series | Aggregate per period (and per group), compare with the median of up to 6 neighbouring periods, and flag a robust z of the residual ≥ 3, or a move of ±50% or more with \|z\| ≥ 2. An incomplete last period is excluded. | Catches spikes and outages (the West region in July 2024: −70%) without flagging normal seasonality. |

**6. Forecasting** (`backend/app/analysis/forecast.py`) uses additive Holt-Winters, with
grid-searched smoothing parameters and seasonality once there are two full cycles. Extreme
one-off periods are replaced by their neighbours' median before fitting. Every forecast reports
an 80% interval and a backtest MAPE on held-out recent periods (16% on the sample data), so the
answer can say how far to trust it.

**7. Offline analyst** (`backend/app/agent/offline.py`) classifies the question (ranking,
breakdown, trend, underperforming, anomalies, forecast, summary, quality, SQL) and extracts the
measure, the dimension (joining another table when needed), N and the period. It then calls
**the same tools** and writes a templated answer with the same *How I got this* and follow-up
structure. Follow-ups inherit the previous plan.

## Testing and evaluation

```bash
make test     # 91 tests: SQL guard, ingestion, analysis vs ground truth, offline planner, API, both agent loops
make eval     # 10 eval cases against the sample data (offline)
make eval ARGS=--llm   # same cases + LLM-only cases against the configured provider
make eval ARGS="--llm --only forecast,card_fraud"   # a subset, to save tokens
```

- **Ground-truth tests.** The sample generator plants known problems: fat-finger quantities,
  a price in pence, refunds, a regional outage, card fraud, duplicates and missing values (see
  [`data/samples/README.md`](data/samples/README.md)). The tests assert that the detectors
  recover them.
- **Agent loop tests** use scripted fake Anthropic and Groq clients, with no network. They cover tool
  results fed back with matching IDs, self-correction after a SQL error, the schema sent only
  when it changes, the iteration cap forcing a final answer, the fallback to offline on an auth
  failure, and refusals.
- **Evaluation harness** (`backend/evals/`). Each case checks the answer content, the
  artifacts produced (SQL, chart, anomalies, forecast), the SQL text and the chart type. In LLM
  mode it also reports a **grounding score**: the share of numbers in the answer that appear in
  some tool output, as a hallucination check. Latency and tokens are reported per case.

### Live results on Groq

Every eval case has been answered correctly live on Groq at least once: 7 on `openai/gpt-oss-120b`
and 4 on `openai/gpt-oss-20b`, because the free daily quota ran out mid-way. In LLM mode the
harness also checks that each number in an answer appears in some tool output. Across the live
runs, 92–100% of numbers were grounded. Typical latency was 15–90 s per question, mostly waiting
on free-tier rate limits.

The live runs surfaced real issues, now fixed and covered by tests:
- Arithmetic done "in the head" (a wrong percentage). The prompt now requires shares and growth
  rates to be computed in SQL.
- Answers that mentioned a chart the model never drew. A backstop now charts the last suitable
  result.
- Groq rejecting `null` for optional tool arguments. Optional fields are now nullable, and
  schema-invalid tool calls are retried.
- A failed turn leaving tool results unanswered, which broke the rest of the session. Interrupted
  turns are now closed with a short assistant reply.
- Requests over the per-minute token budget (HTTP 413). `max_tokens` is now sized per request.
- Replies cut off while the model was still reasoning. These are retried at low reasoning effort.
- Anomalies cited by row number. The model now sees each row's real ID column (`txn_id`,
  `order_id`).

## API

Interactive docs are at `/api/docs` (OpenAPI).

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/sessions` | Create a session |
| `GET` | `/api/sessions/{id}` | Tables, schemas, quality reports, conversation |
| `POST` | `/api/sessions/{id}/files` | Upload 1–10 CSVs (multipart, `files`) |
| `POST` | `/api/sessions/{id}/sample` | Load the bundled sample datasets |
| `GET` | `/api/sessions/{id}/tables/{t}/preview` | First rows of a table |
| `DELETE` | `/api/sessions/{id}/tables/{t}` | Remove a table |
| `POST` | `/api/sessions/{id}/chat` | Ask a question: a `text/event-stream` of `start`, `thinking`, `step`, `sql`, `table`, `chart`, `anomalies`, `forecast`, `token`, `done` events |
| `GET` | `/api/sessions/{id}/dashboard?table=` | Auto-generated KPIs and charts |
| `GET` | `/api/sessions/{id}/export?format=md\|html` | Downloadable report |
| `GET` | `/api/health` | Status and mode (`llm` or `offline`) |

Errors always use one envelope: `{"error": {"code", "message", "request_id"}}`.

## Project layout

```
backend/
  app/
    main.py              app factory, middleware (request-id, auth, logging), SPA serving
    config.py            settings from env
    api/routes.py        HTTP endpoints
    core/                session store, DuckDB wrapper, ingestion, quality checks, SQL guard
    analysis/            anomaly detection, forecasting, profiling, chart specs, dashboard
    agent/               Claude loop, OpenAI-compatible (Groq) loop, offline planner, tools, prompts, runner
    export.py            Markdown / HTML report
  tests/                 pytest suite (91 tests)
  evals/                 evaluation cases + runner
frontend/src/            React UI (chat, reasoning trace, charts, dashboard)
data/samples/            sample CSVs + planted ground truth
docs/                    design doc, ADRs, screenshots, demo video
scripts/                 sample-data generator, screenshot/video capture
Dockerfile · docker-compose.yml · Makefile
```

## Assumptions and implementation notes

- **Data shape:** CSV with a header row, up to 100 MB per file. Excel and Parquet would be a
  small addition to `ingest.py`.
- **Sessions are in memory** and expire after 2 idle hours. Uploads are not persisted. This
  suits a single-instance demo. The design doc lists the path to Redis plus DuckDB files for a
  multi-instance deployment.
- **Revenue semantics:** the agent uses the columns as given (for example, `revenue` is
  already net of discount in the sample). When an interpretation matters, the answer states
  which one it used.
- **Pandas code is shown, never executed.** Every number comes from DuckDB SQL. This is
  deliberate ([ADR-0002](docs/adr/0002-sql-only-execution.md)).
- **Model choice:** Groq's `openai/gpt-oss-120b` is the free, fast default. It is a production
  model with tool calling and visible reasoning. `claude-opus-5-5` gives the strongest
  multi-step analysis. `LLM_EFFORT` trades depth against latency and cost.
- **Groq free tier:** `openai/gpt-oss-120b` allows about 8K tokens per minute and 200K tokens
  per day. A question with several tool calls uses about 15–20K tokens, so the free tier covers
  roughly 10–12 questions a day. When the cap is hit, DataLens says so and answers with the
  offline analyst. Each Groq model has its own quota, so switching to `LLM_MODEL=openai/gpt-oss-20b`
  or Groq's paid Dev tier raises the limit. Each request's `max_tokens` is sized so that input plus
  output stays within the per-minute budget (`LLM_TPM_BUDGET`, 8000 by default for Groq).
- **The offline analyst is narrower by design.** It covers the assignment's example questions
  and common variants. For questions outside those, it says so and suggests questions it can
  answer, rather than guessing.
- **Sample data is synthetic** and generated deterministically (`make samples`), with planted
  anomalies documented for verification.
- **Screenshots and the demo video** were captured with `scripts/capture.py` (Playwright) from
  a running instance.
