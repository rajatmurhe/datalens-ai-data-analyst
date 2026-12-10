# DataLens: AI Data Analyst for CSV Files

[![Demo Video](https://img.shields.io/badge/Demo-Video%2029s-00C853?style=for-the-badge&logo=youtube&logoColor=white)](docs/demo.mp4)
[![React](https://img.shields.io/badge/React-Vite-61DAFB?style=for-the-badge&logo=react&logoColor=black)](https://react.dev/)
[![Python](https://img.shields.io/badge/Python-FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![DuckDB](https://img.shields.io/badge/DuckDB-SQL%20Engine-FFF000?style=for-the-badge&logo=duckdb&logoColor=black)](https://duckdb.org/)
[![Groq](https://img.shields.io/badge/Groq-Default%20LLM-F55036?style=for-the-badge&logo=groq&logoColor=white)](https://groq.com/)
[![Claude](https://img.shields.io/badge/Claude-Supported-D97757?style=for-the-badge&logo=anthropic&logoColor=white)](https://www.anthropic.com/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white)](docker-compose.yml)
[![CI](https://img.shields.io/github/actions/workflow/status/rajatmurhe/datalens-ai-data-analyst/ci.yml?branch=main&style=for-the-badge&logo=githubactions&logoColor=white&label=CI)](https://github.com/rajatmurhe/datalens-ai-data-analyst/actions/workflows/ci.yml)

**Demo video (29 s):** [docs/demo.mp4](docs/demo.mp4) shows DataLens answering live on Groq. The time spent waiting for the model is sped up about 10× and labelled on screen; every answer shown is real.

**Run the complete demo:** `cp .env.example .env`, add a free `GROQ_API_KEY`, then `docker compose up --build`. Open http://localhost:8000 and click **Try it with sample sales data**. With no key, the app still runs using its built-in offline analyst.

DataLens is an AI data analyst. A user uploads one or more CSV files and asks questions in plain English, such as "Which region generated the highest revenue?", "Show monthly sales trends" or "Detect anomalies in the dataset". DataLens answers with numbers from real SQL queries. It draws a chart that fits the question, explains why each anomaly was flagged, shows the SQL and an equivalent Pandas snippet, and remembers the conversation so follow-ups like "now as a pie chart" work.

The project shows how an LLM agent can analyse data without making numbers up. The model chooses *what* to compute. Tested, deterministic tools do the computing: read-only DuckDB SQL, robust anomaly detection and forecasting. Every figure in an answer can be traced back to a query the user can inspect.

> Built as the Digital Back Office AI Engineer assignment. The sample data is synthetic and every company name in it is fictional.

## Product Screenshots

### Ask a question, get a chart and the SQL behind it

![DataLens answering which region generated the highest revenue with a bar chart, the answer, and the reasoning](docs/screenshots/02-answer-chart.png)

The answer leads with the result, adds supporting points and caveats (duplicates and negative values found in the data), and ends with **How I got this**. The chart and the SQL panel below it come from the same query.

### Anomaly detection with explanations

![Anomaly answer listing flagged orders with the reason, the driving column and the likely business cause](docs/screenshots/04-anomalies.png)

Each flagged row says what is unusual, by how much compared with normal, which column drives it (for example "quantity = 700 vs typical 3"), and the likely cause (a quantity typo, a price entered in pence, a refund). The collapsible **Reasoning** panel shows every tool call the agent made.

### Unusual months, by region

![Anomaly cards listing flagged months per region, including the West region drop in July 2024](docs/screenshots/05-anomaly-cards.png)

Monthly revenue per region is compared with the median of the neighbouring months. This catches the planted West-region outage in July 2024 (−70% compared with expected) without flagging normal seasonality.

### Generate SQL and Pandas for the last analysis

![SQL and Pandas tabs showing the query behind the previous answer](docs/screenshots/03-sql-pandas.png)

### Auto-generated dashboard

![Dashboard with KPI tiles, monthly revenue, revenue by category and region, and data quality issues](docs/screenshots/07-dashboard.png)

### Forecast with an honest error range (dark mode)

![Three-month revenue forecast with an 80 percent interval and the backtest error](docs/screenshots/08-forecast-dark.png)

The screenshots were captured from the running app with the deterministic offline analyst, so they can be reproduced exactly with `scripts/capture.py`. The demo video shows the same app answering live on Groq.

## Agent Workflow Proof

Each behaviour below is exercised by a repeatable test. The LLM never runs code or touches files: it can only call six typed tools. Each tool validates its input and returns a size-capped result, plus rich output for the UI.

### Answers are grounded in queries, not guessed

The agent runs `run_sql` (one read-only `SELECT`), reads the rows, and writes the answer from them. In LLM mode the evaluation harness checks that each number in the answer appears in some tool output. Live Groq runs scored **92–100%**. See the [evaluation runner](backend/evals/run_eval.py) and its [cases](backend/evals/cases.json).

### The agent corrects its own mistakes

If the model writes `SELECT revnue …`, the tool returns `Column 'revnue' not found … Did you mean: revenue?` as an error result, and the model fixes its query on the next step. See [agent loop tests](backend/tests/test_llm_loop.py) and [Groq loop tests](backend/tests/test_llm_openai_loop.py).

### Anomalies are judged against comparable rows

A £2,000 Data Migration order is normal; a £2,000 Card Reader order is not. When over 2% of rows look unusual overall, the tool tries each low-cardinality column and keeps the grouping that explains the spread. For revenue it picks product, which cuts flags from 458 to 63. It finds every planted error: fat-finger quantities, a price in pence, refunds, the West outage and the card-fraud purchases. See [analysis tests against planted ground truth](backend/tests/test_analysis.py) and [the planted anomalies](data/samples/README.md).

### Multi-file questions join tables

"What is the revenue by customer segment?" joins `sales_orders` with `customers` on `customer_id`. See [offline planner tests](backend/tests/test_offline_planner.py).

### SQL cannot read files or change data

Only a single `SELECT` statement is accepted. File and network table functions are blocked, and the DuckDB connection itself runs with external access disabled and its configuration locked. Queries time out after 10 s and results are capped at 1,000 rows. See [SQL guard tests](backend/tests/test_sql_guard.py) and [ADR-0002](docs/adr/0002-sql-only-execution.md).

## What Users Can Do

### Upload and validate CSV files

Drag in one or more CSVs. Each file is checked for size, encoding (UTF-8 or Windows-1252), binary content, empty files and messy or duplicate headers. DuckDB's sniffer detects delimiters, types and dates. A bad file is reported on its own and never fails the rest of the upload. Every table gets a **data-quality score** covering duplicates, missing values, negative amounts, future dates, mixed types and repeated keys.

### Ask questions in plain English

Rankings, breakdowns, trends, comparisons across files, "which products are underperforming", top-N lists, summaries and insights. Follow-ups keep context: "what about by category?", "show it as a pie chart", "generate SQL for this".

### See the reasoning

Every answer has a collapsible trace: the model's reasoning summary, each tool call and its result. It ends with a **How I got this** section naming the tables, filters, definitions and assumptions used.

### Detect anomalies and get explanations

Row-level outliers use a robust z-score (median and MAD) within comparable groups. Period-level spikes and drops are measured against neighbouring periods, per group. Each flag explains what, how much, which column drives it, and the likely cause.

### Forecast

Holt-Winters with trend and seasonality, an 80% interval, and a backtest error (16% MAPE on the sample data), so the answer says how far to trust it. One-off extreme months are smoothed before fitting.

### Dashboard and export

**Dashboard** builds KPI tiles and charts from each column's role (metric, date, dimension). **Report** exports the whole conversation as Markdown or standalone HTML with charts.

## How a Question Flows Through the System

    User types a question
             |
             v
    React client (Vite + Recharts)
      |-- POST /api/sessions/{id}/chat  ->  Server-Sent Events stream back
             |
             v
    FastAPI turn runner
      |-- picks the planner: LLM agent (key set) or offline analyst (no key / provider down)
             |
             v
    LLM agent loop  (Groq gpt-oss-120b by default; Claude and OpenRouter supported)
      |-- system prompt + live table schema
      |-- model calls tools; each result goes back to the model
      |-- up to 8 tool rounds, then a forced final answer
             |
      +------------+------------+--------------+------------+-------------+
      |            |            |              |            |             |
    run_sql   create_chart  detect_anomalies  forecast  profile_dataset  find_values
      |            |            |              |            |             |
      +------------+------------+--------------+------------+-------------+
                                |
                                v
              Session DuckDB (in-memory, read-only, external access OFF)
                                |
                                v
    Streamed back: reasoning, tool steps, SQL, tables, charts, anomalies, answer

Every request carries a request ID that appears in the structured JSON logs. Each turn logs its mode, latency, token usage and tool timings.

### Why an offline analyst too

When no API key is set, or the provider fails before answering, a deterministic **offline analyst** answers instead. It classifies the question (ranking, trend, anomalies, forecast, etc.) and calls **the same tools**. Reviewers can run everything without a key, the tests and CI need no secrets, and a Groq rate limit never leaves the user with an error. The answer says when the offline analyst was used. See [ADR-0003](docs/adr/0003-agent-tool-calling-with-offline-planner.md).

### Running well on Groq's free tier

Groq's free tier allows about 8K tokens per minute and 200K per day. The Groq loop:
- sizes each request's `max_tokens` so input plus output fits the per-minute budget;
- condenses older turns to question and answer;
- retries malformed or schema-invalid tool calls;
- retries a reply that was cut off while reasoning at low effort;
- closes interrupted turns so one failure never breaks the rest of the session.

## Safety and Correctness Design

- **Read-only SQL:** one `SELECT` per call. Non-`SELECT` statements, file and network functions and `getenv` are rejected. The DuckDB connection runs with external access disabled and its configuration locked.
- **No code execution:** Pandas code is shown for the user to copy but never run. The model has no Python sandbox to escape.
- **Arithmetic in SQL:** the prompt requires shares, differences and growth rates to be computed as query columns. The model had got a percentage wrong when doing it in its head.
- **No invented charts:** if the model answers a comparison without drawing a chart, a backstop charts the last suitable result. The prompt forbids mentioning a chart that wasn't made.
- **Bounded loop:** at most 8 tool rounds. Truncated tool inputs are never run, tool errors go back to the model, and every tool call always gets a result.
- **Resource limits:** 100 MB per upload, 10 s query timeout, 1,000-row cap, 2 GB DuckDB memory limit, session TTL and LRU eviction.
- **Safe export:** chart data embedded in the HTML report is escaped, so a CSV value cannot inject a script (a stored-XSS bug found in review and fixed).
- **Optional API key:** setting `APP_API_KEY` requires an `X-API-Key` header on every `/api` call.

## Architecture

    Browser / React (served by FastAPI in Docker)
       |  REST + Server-Sent Events, X-Request-ID
       v
    FastAPI app :8000
       |-- middleware: request ID, optional API key, JSON error envelope, structured logs
       |-- routes: sessions, file upload, sample data, chat (SSE), dashboard, export, health
       |-- session store: one in-memory DuckDB per session, history, LRU query cache
       |-- ingestion: decode, sniff, type inference, quality report
       |-- agent loops: Anthropic Messages API | OpenAI-compatible (Groq, OpenRouter) | offline
       |-- tools and analysis: SQL guard, anomaly detection, Holt-Winters, profiling, chart specs
       v
    LLM provider (Groq by default)

```mermaid
flowchart LR
  UI["React UI<br/>chat · trace · charts · dashboard"] -- "REST + SSE" --> API["FastAPI"]
  API --> ING["Ingestion + quality checks"] --> DB[("DuckDB per session<br/>read-only, no file access")]
  API --> RUN["Turn runner"] --> LLM["LLM agent loop"] & OFF["Offline analyst"]
  LLM <--> P[["Groq · Claude · OpenRouter"]]
  LLM --> T["6 typed tools"]
  OFF --> T
  T --> DB
```

The full design covers requirements, the API, the SSE event protocol, the data model, trade-offs and the scaling path. See [docs/DESIGN.md](docs/DESIGN.md). Decision records: [DuckDB](docs/adr/0001-duckdb-query-engine.md), [SQL-only execution](docs/adr/0002-sql-only-execution.md), [agent with offline fallback](docs/adr/0003-agent-tool-calling-with-offline-planner.md).

## Evaluation Results

The evaluation harness asks 11 questions against the sample data. It checks the answer text, the artifacts produced (SQL, chart, anomalies, forecast), the SQL text and the chart type. In LLM mode it also scores **grounding**: the share of numbers in the answer that appear in a tool result.

| Mode | Cases | Result |
|---|---:|---:|
| Offline analyst (deterministic, runs in CI) | 10 | 10/10 pass |
| Live Groq `openai/gpt-oss-120b` | 7 | pass |
| Live Groq `openai/gpt-oss-20b` (after the 120b free daily quota ran out) | 4 | pass |
| Grounding in live runs | all | 92–100% of numbers traced to tool output |
| Live latency (Groq free tier) | — | 15–90 s per question, mostly rate-limit waits |

The 11th case (West-region outage) is LLM-only. Every case has passed live at least once, but not all in a single run, because the free tier's 200K daily tokens cover about 10–12 questions. Live LLM answers vary between runs; the deterministic gate is the offline eval in CI.

### Bugs found by live testing

The live Groq runs surfaced real failures, which are now fixed and covered by tests. Examples: a percentage computed wrongly in the model's head, a chart mentioned but never drawn, `null` tool arguments rejected by Groq, a failed turn breaking the rest of the session, oversized requests (HTTP 413), replies cut off mid-reasoning, and anomalies cited by row number instead of transaction ID. Each one, with its symptom, cause and fix, is in [EDGE_CASES.md](EDGE_CASES.md).

An independent code review found 11 more issues before release, including a stored XSS in the HTML export, a session-eviction bug, a case-insensitive query cache returning wrong rows, and uploads blocking the event loop. All are fixed with regression tests in [test_review_regressions.py](backend/tests/test_review_regressions.py).

## Quickstart

Requirements: Docker Compose. A free Groq key is optional: https://console.groq.com → API Keys.

```bash
cp .env.example .env
# Add GROQ_API_KEY to .env (LLM_PROVIDER=groq is already set). Leave it empty for offline mode.
docker compose up --build
```

Open **http://localhost:8000**, click **Try it with sample sales data**, then try:

1. Which region generated the highest revenue?
2. Show monthly sales trends.
3. Which products are underperforming?
4. What are the top five customers?
5. Generate SQL for this analysis.
6. Detect anomalies in the dataset.
7. Forecast revenue for the next 3 months.

You can also drop in your own CSVs; questions can span several files. The **Dashboard** tab and the **Report** export work in either mode.

To use Claude instead, set `LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY`. For OpenRouter, set `LLM_PROVIDER=openrouter` and `OPENROUTER_API_KEY`. `LLM_MODEL` overrides the default model. The full list of settings is in [.env.example](.env.example).

## Local Development and Tests

Backend (Python 3.11+):

    python3 -m venv .venv
    .venv/bin/pip install -r backend/requirements-dev.txt
    cd backend && ../.venv/bin/uvicorn app.main:app --reload --port 8000

Frontend (Node 20+), served on :5173 with `/api` proxied to :8000:

    npm ci --prefix frontend
    npm run dev --prefix frontend

Tests, lint and evaluation:

    cd backend
    ../.venv/bin/python -m pytest                     # 91 tests, no network
    ../.venv/bin/ruff check app tests evals ../scripts
    ../.venv/bin/python -m evals.run_eval             # offline eval
    ../.venv/bin/python -m evals.run_eval --llm       # live, uses the provider in .env
    ../.venv/bin/python -m evals.run_eval --llm --only forecast,card_fraud   # subset, saves tokens

The `Makefile` wraps these (`make setup`, `make api`, `make web`, `make test`, `make lint`, `make eval`, `make docker`). CI runs backend lint, tests and the offline eval, the frontend build and the Docker build on every push and pull request.

## Technology Stack

| Area | Technologies |
|---|---|
| Web client | React 19, Vite, TypeScript, Recharts, react-markdown |
| API | Python 3.11, FastAPI, Server-Sent Events, Pydantic |
| Query engine | DuckDB (in-memory, per session) |
| Analysis | Pandas, NumPy: robust z-score / MAD, IQR, rolling-median residuals, Holt-Winters |
| LLM | Groq `openai/gpt-oss-120b` (default), Anthropic Claude, OpenRouter; tool calling, streaming |
| Quality | pytest (91 tests), evaluation harness with grounding score, Ruff, independent code review |
| Delivery | Docker (multi-stage), Docker Compose, GitHub Actions |

## Repository Guide

| Path | Contents |
|---|---|
| backend/app/agent | LLM agent loops (Claude, OpenAI-compatible), offline analyst, tools, prompts, turn runner |
| backend/app/analysis | Anomaly detection, forecasting, profiling, chart specs, dashboard |
| backend/app/core | Session store, DuckDB wrapper, CSV ingestion, quality checks, SQL guard |
| backend/tests | Unit, integration and agent-loop tests with fake LLM clients |
| backend/evals | Evaluation cases and runner (offline and live) |
| frontend/src | Chat, reasoning trace, charts, SQL/Pandas panel, dashboard |
| data/samples | Sample CSVs and the documented planted anomalies |
| docs | Design document, ADRs, screenshots, demo video |
| scripts | Sample-data generator, screenshot and video capture |
| EDGE_CASES.md | Bugs found in live testing and review, with their fixes |

## Known Limitations

- **Free-tier LLM limits:** on Groq's free tier a question with several tool calls uses about 15–20K tokens, so the 200K daily quota covers roughly 10–12 questions per model. When it runs out, the offline analyst answers and says so. A paid tier, another Groq model (`LLM_MODEL=openai/gpt-oss-20b`) or Claude removes this.
- **Live answers vary:** the same question can produce different queries or wording between runs. Grounding is measured, not guaranteed. Groq's `gpt-oss` models sometimes add a `$` sign even though the data has no currency.
- **In-memory sessions:** data lives in memory for 2 idle hours and is not persisted, which suits a single-instance demo. Scaling out needs shared state (for example Redis plus DuckDB files), as described in the design doc.
- **CSV only:** Excel and Parquet uploads would be a small addition to the ingestion module.
- **Narrower offline analyst:** it covers the assignment's question types and common variants. For anything else it says so and suggests questions it can answer, rather than guessing.
- **Simple forecasting:** Holt-Winters suits short business series. It reports its own error and isn't meant for long-range or multi-seasonal forecasting.

Do not commit `.env` or API keys; `.env` is git-ignored.
