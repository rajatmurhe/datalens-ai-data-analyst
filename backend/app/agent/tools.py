"""The tool layer: typed, validated, deterministic functions the agent can call.

Each tool returns a ToolOutput with
  * content  — a compact text/JSON summary for the LLM (bounded in size), and
  * events   — rich artifacts for the UI (tables, charts, anomaly lists).
"""

from __future__ import annotations

import difflib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.agent.events import Event
from app.analysis import semantics as sem
from app.analysis.anomaly import detect_row_anomalies, detect_series_anomalies
from app.analysis.charts import CHART_TYPES, build_chart
from app.analysis.forecast import forecast_series
from app.analysis.profile import profile_table
from app.core.session import QueryResult, Session
from app.core.sql_guard import quote_ident as q
from app.errors import QueryError

log = logging.getLogger(__name__)
MAX_CONTENT_CHARS = 12_000


@dataclass
class ToolOutput:
    content: str
    events: list[Event] = field(default_factory=list)
    is_error: bool = False
    summary: str = ""


# ----------------------------------------------------------------- input models
class RunSQL(BaseModel):
    sql: str = Field(min_length=1)
    purpose: str = ""
    pandas_code: str | None = None


class CreateChart(BaseModel):
    sql: str = Field(min_length=1)
    chart_type: Literal[CHART_TYPES]  # type: ignore[valid-type]
    x: str
    y: list[str] = Field(default_factory=list)
    series: str | None = None
    title: str = ""
    x_label: str | None = None
    y_label: str | None = None

    @field_validator("y", mode="before")
    @classmethod
    def _listify(cls, v: Any) -> Any:
        return [v] if isinstance(v, str) else v


class DetectAnomalies(BaseModel):
    table: str
    column: str
    mode: Literal["rows", "time_series"] = "rows"
    date_column: str | None = None
    group_by: str | None = None
    freq: Literal["day", "week", "month", "quarter", "year"] = "month"
    threshold: float | None = Field(default=None, ge=1.5, le=10)


class Forecast(BaseModel):
    table: str
    date_column: str
    value_column: str
    periods: int = Field(default=3, ge=1, le=24)
    freq: Literal["day", "week", "month", "quarter", "year"] = "month"


class ProfileDataset(BaseModel):
    table: str


class FindValues(BaseModel):
    query: str = Field(min_length=1)
    table: str | None = None
    column: str | None = None


# ----------------------------------------------------------------- tool schemas (Anthropic)
TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "run_sql",
        "description": (
            "Run ONE read-only DuckDB SELECT query against the loaded tables and get the result "
            "rows. Use it for every number you report. DuckDB dialect: date_trunc('month', col), "
            "strftime(col, '%Y-%m'), QUALIFY, MEDIAN(), QUANTILE_CONT(), window functions. Join "
            "tables on shared key columns for multi-file questions. Always alias aggregates "
            "(e.g. SUM(revenue) AS total_revenue) and ORDER BY + LIMIT for rankings. The user "
            "sees the SQL, so keep it readable."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "A single SELECT (or WITH ... SELECT) statement."},
                "purpose": {"type": "string", "description": "One short sentence: what this query answers."},
                "pandas_code": {
                    "type": "string",
                    "description": ("Equivalent pandas code for the user to copy, assuming each table "
                                    "is a DataFrame named after the table (e.g. sales_orders). "
                                    "Display only, never executed."),
                },
            },
            "required": ["sql", "purpose"],
        },
    },
    {
        "name": "create_chart",
        "description": (
            "Create a chart for the user from a SELECT query. Pick the type that fits: line/area "
            "for trends over time, bar/horizontal_bar for comparing categories (horizontal_bar "
            "for long labels or rankings), stacked_bar for part-to-whole across categories, pie "
            "only for shares of a whole with <= 8 slices, scatter for the relationship between "
            "two numeric columns, histogram for a distribution (x = numeric column, no y). For "
            "several lines from a long-format result pass `series` (the column whose values "
            "become separate lines). Keep results under ~200 rows."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string"},
                "chart_type": {"type": "string", "enum": list(CHART_TYPES)},
                "x": {"type": "string", "description": "Result column for the x axis / labels."},
                "y": {"type": "array", "items": {"type": "string"},
                      "description": "Result column(s) to plot. Empty for histogram."},
                "series": {"type": "string", "description": "Optional column to split into multiple series."},
                "title": {"type": "string"},
                "x_label": {"type": "string"},
                "y_label": {"type": "string"},
            },
            "required": ["sql", "chart_type", "x", "y", "title"],
        },
    },
    {
        "name": "detect_anomalies",
        "description": (
            "Find unusual values and explain why each was flagged. mode='rows' scores individual "
            "rows with a robust z-score (median/MAD); set group_by to judge each row against its "
            "own group (e.g. amount within merchant_category, revenue within product) — this "
            "avoids flagging values that are normal for their group. If group_by is omitted the "
            "tool may pick the grouping that best explains the data and says so. "
            "mode='time_series' aggregates the column per period (freq) and flags periods that "
            "deviate from their neighbours; group_by then gives one series per group (e.g. per "
            "region). Run both modes when the user asks generally about anomalies in data that "
            "has a date column."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "table": {"type": "string"},
                "column": {"type": "string", "description": "Numeric column to check."},
                "mode": {"type": "string", "enum": ["rows", "time_series"]},
                "date_column": {"type": "string", "description": "Required for time_series."},
                "group_by": {"type": "string"},
                "freq": {"type": "string", "enum": ["day", "week", "month", "quarter", "year"]},
                "threshold": {"type": "number", "description": "Robust z threshold (default 3.5 rows, 3 series)."},
            },
            "required": ["table", "column", "mode"],
        },
    },
    {
        "name": "forecast",
        "description": (
            "Forecast a metric forward with Holt-Winters (trend + seasonality when there are 2+ "
            "seasonal cycles). Returns point forecasts, an 80% interval and a backtest error "
            "(MAPE) — always report the interval and the error, not just the point value."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "table": {"type": "string"},
                "date_column": {"type": "string"},
                "value_column": {"type": "string"},
                "periods": {"type": "integer", "minimum": 1, "maximum": 24},
                "freq": {"type": "string", "enum": ["day", "week", "month", "quarter", "year"]},
            },
            "required": ["table", "date_column", "value_column"],
        },
    },
    {
        "name": "profile_dataset",
        "description": (
            "Summary statistics, top categories with shares, date range, data-quality issues and "
            "pre-computed insight candidates for one table. Use for 'summarise', 'give me "
            "insights', 'what is in this data' questions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"table": {"type": "string"}},
            "required": ["table"],
        },
    },
    {
        "name": "find_values",
        "description": (
            "Fuzzy-search the distinct values of text/categorical columns, e.g. to resolve "
            "'acme' to 'Acme Analytics' or check how a category is spelled before filtering."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "table": {"type": "string"},
                "column": {"type": "string"},
            },
            "required": ["query"],
        },
    },
]

_MODELS: dict[str, type[BaseModel]] = {
    "run_sql": RunSQL, "create_chart": CreateChart, "detect_anomalies": DetectAnomalies,
    "forecast": Forecast, "profile_dataset": ProfileDataset, "find_values": FindValues,
}


# ----------------------------------------------------------------- executor
def execute_tool(session: Session, name: str, raw_input: dict[str, Any]) -> ToolOutput:
    """Validate input, run the tool, and convert every failure into an error result."""
    model = _MODELS.get(name)
    if model is None:
        return ToolOutput(f"Unknown tool '{name}'.", is_error=True, summary="unknown tool")
    start = time.perf_counter()
    try:
        # Models sometimes send null for optional fields; treat that as "not given".
        args = model.model_validate({k: v for k, v in (raw_input or {}).items() if v is not None})
        out = _DISPATCH[name](session, args)
    except ValidationError as exc:
        msg = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:4])
        out = ToolOutput(f"Invalid input for {name}: {msg}", is_error=True, summary="invalid input")
    except QueryError as exc:
        out = ToolOutput(f"Error: {exc.message}", is_error=True, summary=exc.message[:120])
    except ValueError as exc:
        out = ToolOutput(f"Error: {exc}", is_error=True, summary=str(exc)[:120])
    except Exception as exc:  # noqa: BLE001 - never break the agent loop
        log.exception("tool_failed", extra={"tool": name})
        out = ToolOutput(f"Tool {name} failed unexpectedly: {exc}", is_error=True, summary="tool failed")
    ms = int((time.perf_counter() - start) * 1000)
    log.info("tool_call", extra={"tool": name, "ms": ms, "error": out.is_error})
    if len(out.content) > MAX_CONTENT_CHARS:
        out.content = out.content[:MAX_CONTENT_CHARS] + "\n…(truncated)"
    return out


def _result_text(r: QueryResult, max_rows: int) -> str:
    lines = [" | ".join(r.columns)]
    for row in r.rows[:max_rows]:
        lines.append(" | ".join("" if v is None else str(v) for v in row))
    more = r.total_rows - max_rows
    tail = []
    if more > 0:
        tail.append(f"(+{more} more rows not shown)")
    if r.truncated:
        tail.append(f"(result capped at {r.total_rows} rows — aggregate or add LIMIT)")
    return "\n".join(lines + tail)


def _run_sql(session: Session, a: RunSQL) -> ToolOutput:
    r = session.query(a.sql)
    s = session.settings
    events = [
        Event("sql", {"sql": r.sql, "purpose": a.purpose, "pandas": a.pandas_code,
                      "rows": r.total_rows, "ms": r.elapsed_ms, "cached": r.cached}),
        Event("table", {"columns": r.columns, "rows": r.rows[: s.rows_to_ui],
                        "total_rows": r.total_rows, "truncated": r.truncated}),
    ]
    content = f"{r.total_rows} row(s){' (cached)' if r.cached else ''}:\n" + _result_text(r, s.rows_to_model)
    return ToolOutput(content, events, summary=f"{r.total_rows} rows in {r.elapsed_ms} ms")


def _create_chart(session: Session, a: CreateChart) -> ToolOutput:
    df = session.frame(a.sql, limit=5000)
    spec = build_chart(df, a.chart_type, a.x, a.y, title=a.title, series=a.series,
                       x_label=a.x_label, y_label=a.y_label)
    spec["sql"] = a.sql
    preview = json.dumps(spec["data"][:15], default=str)
    return ToolOutput(
        f"Chart '{a.title}' ({spec['type']}) rendered for the user with {len(spec['data'])} "
        f"points. Data preview: {preview}",
        [Event("chart", spec)],
        summary=f"{spec['type']} chart, {len(spec['data'])} points",
    )


def _detect_anomalies(session: Session, a: DetectAnomalies) -> ToolOutput:
    t = session.table(a.table)
    col = _col(t, a.column)
    if col.kind != "numeric":
        raise QueryError(f"Column '{col.name}' is {col.kind}; anomaly detection needs a numeric column.")
    df = session.frame(f"SELECT * FROM {q(t.name)}")
    group = _col(t, a.group_by).name if a.group_by else None

    if a.mode == "time_series":
        date = _col(t, a.date_column).name if a.date_column else (sem.date_column(t) or _missing("date column")).name
        rep = detect_series_anomalies(df, date, col.name, freq=a.freq, group_by=group,
                                      threshold=a.threshold or 3.0)
    else:
        id_col = t.columns[0].name
        ctx = [c.name for c in sem.dimensions(t)[:3]] + [c.name for c in sem.metric_columns(t)
                                                          if c.name != col.name][:2]
        thr = a.threshold or 3.5
        rep = detect_row_anomalies(df, col.name, group_by=group, threshold=thr,
                                   id_column=id_col, context_columns=ctx)
        # Auto-context: if many rows are flagged, a grouping may explain the spread.
        if not group and rep.items and _flagged_total(rep) > 0.02 * max(rep.checked, 1):
            best = rep
            for d in sem.dimensions(t, max_distinct=30)[:6]:
                cand = detect_row_anomalies(df, col.name, group_by=d.name, threshold=thr,
                                            id_column=id_col, context_columns=ctx)
                if _flagged_total(cand) < _flagged_total(best) * 0.6:
                    best = cand
            if best is not rep:
                best.notes.insert(0, (
                    f"Values were judged within each {best.method.split('within ')[-1]} because "
                    f"that grouping explains most of the variation ({_flagged_total(rep)} rows "
                    f"looked unusual overall vs {_flagged_total(best)} within groups)."))
                rep = best

    payload = rep.to_dict()
    payload["table"] = t.name
    events = [Event("anomalies", payload)]
    if rep.chart:
        events.append(Event("chart", rep.chart))
    elif rep.items and a.mode == "rows":
        events.append(Event("chart", _row_anomaly_chart(rep)))
    # For the model, label each row by its real key column (e.g. txn_id) and drop the
    # positional row index, so answers cite IDs the user can look up.
    model_items = []
    for it in payload["items"]:
        item = dict(it)
        if "id" in item and a.mode == "rows":
            item = {t.columns[0].name: item.pop("id"), **{k: v for k, v in item.items() if k != "row"}}
        model_items.append(item)
    content = json.dumps({**{k: v for k, v in payload.items() if k not in ("chart", "items")},
                          "items": model_items}, default=str)
    return ToolOutput(content, events, summary=f"{len(rep.items)} anomalies shown ({rep.method})")


def _flagged_total(rep) -> int:
    return rep.total_flagged


def _row_anomaly_chart(rep) -> dict[str, Any]:
    data = [{"item": str(i.get("id", i["row"])), rep.column: i["value"]} for i in rep.items]
    return {"type": "horizontal_bar", "title": f"Most unusual {rep.column} values",
            "x": "item", "y": [rep.column], "data": data, "x_label": "", "y_label": rep.column}


def _forecast(session: Session, a: Forecast) -> ToolOutput:
    t = session.table(a.table)
    date, val = _col(t, a.date_column), _col(t, a.value_column)
    df = session.frame(f"SELECT {q(date.name)}, {q(val.name)} FROM {q(t.name)}")
    res = forecast_series(df, date.name, val.name, freq=a.freq, periods=a.periods)
    chart = res.pop("chart")
    events = [Event("forecast", res), Event("chart", chart)]
    return ToolOutput(json.dumps(res, default=str), events,
                      summary=f"{a.periods}-{a.freq} forecast, backtest MAPE {res['backtest_mape_pct']}%")


def _profile(session: Session, a: ProfileDataset) -> ToolOutput:
    t = session.table(a.table)
    prof = profile_table(session, t)
    prof["quality_issues"] = t.quality.get("issues", [])[:8]
    return ToolOutput(json.dumps(prof, default=str), [Event("profile", prof)],
                      summary=f"profiled {t.name}: {len(prof['insights'])} insight candidates")


def _find_values(session: Session, a: FindValues) -> ToolOutput:
    tables = [session.table(a.table)] if a.table else list(session.tables.values())
    needle = a.query.lower().strip()
    matches = []
    for t in tables:
        cols = [_col(t, a.column)] if a.column else [c for c in t.columns
                                                      if c.kind in ("categorical", "text")]
        for c in cols:
            rows = session.query(
                f"SELECT DISTINCT CAST({q(c.name)} AS VARCHAR) v FROM {q(t.name)} "
                f"WHERE {q(c.name)} IS NOT NULL LIMIT 5000", limit=5000).rows
            values = [r[0] for r in rows]
            contains = [v for v in values if needle in v.lower()]
            fuzzy = difflib.get_close_matches(a.query, values, n=5, cutoff=0.6)
            for v in dict.fromkeys(contains[:8] + fuzzy):
                matches.append({"table": t.name, "column": c.name, "value": v})
    content = json.dumps(matches[:25]) if matches else f"No values similar to '{a.query}'."
    return ToolOutput(content, summary=f"{len(matches)} matching values")


def _col(t, name: str | None):
    if not name:
        _missing("column")
    c = t.column(name)
    if not c:
        close = difflib.get_close_matches(name, [c.name for c in t.columns], n=3)
        hint = f" Did you mean: {', '.join(close)}?" if close else ""
        raise QueryError(f"Column '{name}' not found in table '{t.name}'.{hint}")
    return c


def _missing(what: str):
    raise QueryError(f"A {what} is required.")


_DISPATCH = {
    "run_sql": _run_sql, "create_chart": _create_chart, "detect_anomalies": _detect_anomalies,
    "forecast": _forecast, "profile_dataset": _profile, "find_values": _find_values,
}
