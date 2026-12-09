# ADR-0001: DuckDB as the query engine

**Status:** Accepted
**Date:** 2026-12-08

## Context
Users upload one or more CSVs and ask questions that need grouping, time bucketing, ranking,
and joins across files. Answers must be reproducible: the user should be able to copy the
query and get the same number.

## Decision
Load every uploaded CSV into an in-memory DuckDB connection per session. The agent answers
through SQL executed by DuckDB. Pandas is used for statistics that SQL expresses poorly
(anomaly scoring, forecasting).

## Options considered

### A: DuckDB (chosen)
| Dimension | Assessment |
|---|---|
| Complexity | Low: `pip install duckdb`, no server |
| Performance | Columnar, vectorised; 100 MB CSV loads in ~1 s |
| Expressiveness | Full SQL: windows, CTEs, `date_trunc`, joins |
| Safety | Read-only statement checks, external access can be disabled |

**Pros:** real SQL users can reuse; multi-file joins for free; robust CSV sniffing.
**Cons:** in-process — scaling out needs a shared store.

### B: Pandas only, LLM writes Pandas
**Pros:** familiar to analysts.
**Cons:** requires executing LLM-written Python (sandboxing is hard); slower on joins; output
is less portable than SQL.

### C: SQLite
**Pros:** ubiquitous. **Cons:** weak type inference from CSV, poor date functions, slow analytics.

## Consequences
- Easier: correctness checks (every number traces to a query), multi-file analysis, caching.
- Harder: horizontal scaling — revisit with Redis + DuckDB files or MotherDuck.
