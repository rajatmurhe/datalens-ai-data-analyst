"""Deterministic offline planner.

Maps common question types to the same tools the LLM uses, with rule-based parameter
extraction. It lets the app, tests and evals run without an API key, and serves as the
fallback when the LLM is unavailable. It is intentionally narrower than the LLM: when it
cannot map a question it says so and suggests questions it can answer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from app.agent.events import Event, step
from app.agent.tools import ToolOutput, execute_tool
from app.analysis import semantics as sem
from app.core.session import ColumnInfo, Session, TableInfo
from app.core.sql_guard import quote_ident as q

NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
             "eight": 8, "nine": 9, "ten": 10, "twenty": 20}
FREQ_WORDS = {"daily": "day", "day": "day", "weekly": "week", "week": "week", "monthly": "month",
              "month": "month", "quarterly": "quarter", "quarter": "quarter", "yearly": "year",
              "annual": "year", "year": "year"}
METRIC_SYNONYMS = {"sales": ["revenue", "sales", "amount", "total"],
                   "revenue": ["revenue", "sales", "amount", "total"],
                   "income": ["revenue", "income", "amount"], "spend": ["amount", "spend", "cost"],
                   "spent": ["amount", "spend"], "value": ["amount", "value", "revenue"],
                   "units": ["quantity", "units", "qty"], "volume": ["quantity", "amount"]}
COUNT_WORDS = re.compile(r"\b(how many|number of|count of|count)\b")


@dataclass
class Plan:
    intent: str
    table: str
    metric: str | None = None  # None => COUNT(*)
    dim: str | None = None
    dim_table: str | None = None
    join_key: str | None = None
    n: int = 5
    ascending: bool = False
    freq: str = "month"
    chart: str | None = None
    extras: dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------- parsing
def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


def _singular(w: str) -> str:
    if w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith("ses") or w.endswith("xes"):
        return w[:-2]
    return w[:-1] if w.endswith("s") and not w.endswith("ss") else w


def _mentions(question: str, col: ColumnInfo) -> int:
    """Score how strongly a question mentions a column."""
    qtok = {_singular(t) for t in _tokens(question)}
    parts = [p for p in col.name.lower().split("_") if p not in ("id", "name", "code")]
    if col.name.lower() in question.lower() or col.name.lower().replace("_", " ") in question.lower():
        return 3
    if parts and all(_singular(p) in qtok for p in parts):
        return 2
    if parts and _singular(parts[0]) in qtok:
        return 1
    return 0


def _pick_table(session: Session, question: str) -> TableInfo:
    """Prefer the table holding the measure the question asks about, then the one whose
    columns the question mentions most, then fact tables (metric + date) over lookups."""
    tables = list(session.tables.values())
    ql = question.lower()
    metric_words = {w for w, cands in METRIC_SYNONYMS.items() if re.search(rf"\b{w}\b", ql)}

    def score(t: TableInfo) -> tuple:
        metrics = sem.metric_columns(t)
        metric_hit = any(_mentions(question, c) >= 2 for c in metrics) or any(
            cand in c.name.lower() for w in metric_words for cand in METRIC_SYNONYMS[w] for c in metrics)
        col_hits = sum(min(_mentions(question, c), 2) for c in t.columns)
        has_fact = bool(sem.main_metric(t)) + bool(sem.date_column(t))
        name_hit = any(_singular(p) in ql for p in t.name.split("_") if len(p) > 2)
        return (metric_hit, col_hits, has_fact, name_hit, t.rows)

    return max(tables, key=score)


def _pick_metric(t: TableInfo, question: str) -> str | None:
    ql = question.lower()
    metrics = sem.metric_columns(t)
    scored = sorted(((_mentions(question, c), c) for c in metrics), key=lambda x: -x[0])
    if scored and scored[0][0] > 0:
        return scored[0][1].name
    for word, candidates in METRIC_SYNONYMS.items():
        if re.search(rf"\b{word}\b", ql):
            for cand in candidates:
                for c in metrics:
                    if cand in c.name.lower():
                        return c.name
    if COUNT_WORDS.search(ql):
        return None  # "how many ..." => COUNT(*)
    m = sem.main_metric(t)
    return m.name if m else None


def _pick_dim(session: Session, t: TableInfo, question: str, exclude: set[str]) -> tuple[str | None, str | None, str | None]:
    """Return (dimension column, table holding it, join key) for the grouping in the question."""
    candidates: list[tuple[int, int, ColumnInfo, TableInfo]] = []
    for table in [t] + [x for x in session.tables.values() if x.name != t.name]:
        for c in table.columns:
            if c.name in exclude or c.kind not in ("categorical", "text", "boolean"):
                continue
            s = _mentions(question, c)
            if s:
                # prefer human-readable names over ids, and the main table over joins
                bonus = (1 if "name" in c.name else 0) + (2 if table.name == t.name else 0)
                candidates.append((s, bonus, c, table))
    if not candidates:
        return None, None, None
    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    _, _, col, table = candidates[0]
    if table.name == t.name:
        return col.name, None, None
    shared = [c.name for c in t.columns if table.column(c.name) and c.name != col.name]
    key = next((k for k in shared if k.endswith("_id")), shared[0] if shared else None)
    if not key:
        return None, None, None
    return col.name, table.name, key


def _count_n(question: str) -> int | None:
    m = re.search(r"\b(?:top|bottom|best|worst|first|last|lowest|highest)\s+(\d+|" +
                  "|".join(NUM_WORDS) + r")\b", question.lower())
    if m:
        v = m.group(1)
        return int(v) if v.isdigit() else NUM_WORDS[v]
    return None


def _chart_word(question: str) -> str | None:
    ql = question.lower()
    for word, kind in (("pie", "pie"), ("donut", "pie"), ("scatter", "scatter"), ("line", "line"),
                       ("area", "area"), ("histogram", "histogram"), ("bar", "bar")):
        if re.search(rf"\b{word}\b", ql):
            return kind
    return None


def classify(question: str) -> str:
    ql = question.lower()
    rules = [
        ("sql", r"\b(sql|query|queries|pandas|code)\b"),
        ("anomalies", r"\b(anomal\w*|outlier\w*|unusual|suspicious|fraud\w*|odd|weird|spike\w*)\b"),
        ("forecast", r"\b(forecast\w*|predict\w*|projection|next (month|quarter|year|week)s?)\b"),
        ("quality", r"\b(quality|missing|null\w*|duplicate\w*|clean)\b"),
        ("underperform", r"\b(underperform\w*|under-perform\w*|struggling|lagging|declin\w*|worst)\b"),
        ("trend", r"\b(trend\w*|over time|monthly|weekly|daily|quarterly|yearly|by month|per month|"
                  r"growth|seasonal\w*)\b"),
        ("rank", r"\b(top|bottom|highest|lowest|most|least|best|largest|biggest|smallest|which|rank\w*)\b"),
        ("summary", r"\b(summar\w*|overview|insight\w*|describe|tell me about|what is in|explore)\b"),
        ("breakdown", r"\b(by|per|split|breakdown|distribution|share)\b"),
    ]
    for intent, pattern in rules:
        if re.search(pattern, ql):
            return intent
    return "unknown"


def make_plan(session: Session, question: str) -> Plan:
    intent = classify(question)
    prev: Plan | None = session.offline_context.get("last_plan")
    is_follow_up = bool(prev) and bool(re.match(
        r"^\s*(and|what about|how about|now|instead|same|also|show (it|that|this)|as a|make it|"
        r"only|just)\b", question.lower()))

    t = _pick_table(session, question)
    if is_follow_up and prev and prev.table in session.tables and not any(
            _singular(p) in question.lower() for p in t.name.split("_") if len(p) > 2):
        t = session.tables[prev.table]
    metric = _pick_metric(t, question)
    dim, dim_table, key = _pick_dim(session, t, question, exclude={metric or ""})

    plan = Plan(intent=intent, table=t.name, metric=metric, dim=dim, dim_table=dim_table,
                join_key=key)
    plan.n = _count_n(question) or 5
    plan.ascending = bool(re.search(r"\b(bottom|lowest|least|worst|smallest|fewest)\b", question.lower()))
    plan.chart = _chart_word(question)
    for word, f in FREQ_WORDS.items():
        if re.search(rf"\b{word}\b", question.lower()):
            plan.freq = f
            break

    if is_follow_up and prev:
        # Inherit what the follow-up doesn't restate.
        if intent in ("unknown", "breakdown", "rank") and prev.intent not in ("sql",):
            plan.intent = prev.intent if intent == "unknown" or not plan.dim else plan.intent
        if not plan.dim and prev.dim and plan.intent in ("rank", "breakdown", "trend", "underperform"):
            plan = replace(plan, dim=prev.dim, dim_table=prev.dim_table, join_key=prev.join_key)
        if not re.search(r"\b(revenue|sales|amount|quantity|count|how many|profit)\b", question.lower()):
            plan.metric = prev.metric
        if _count_n(question) is None:
            plan.n = prev.n
    if plan.intent == "breakdown" and not plan.dim:
        plan.intent = "summary"
    return plan


# ----------------------------------------------------------------- SQL / pandas builders
def _agg_sql(plan: Plan, alias: str = "value") -> str:
    return f"SUM(f.{q(plan.metric)}) AS {alias}" if plan.metric else f"COUNT(*) AS {alias}"


def _from_sql(plan: Plan) -> str:
    if plan.dim_table:
        return (f"{q(plan.table)} AS f JOIN {q(plan.dim_table)} AS d "
                f"ON f.{q(plan.join_key)} = d.{q(plan.join_key)}")
    return f"{q(plan.table)} AS f"


def _dim_ref(plan: Plan) -> str:
    return f"{'d' if plan.dim_table else 'f'}.{q(plan.dim)}"


def _value_name(plan: Plan) -> str:
    return f"total_{plan.metric}" if plan.metric else "row_count"


def _pandas_group(plan: Plan, sort_asc: bool, n: int | None) -> str:
    df = plan.table
    lines = []
    if plan.dim_table:
        lines.append(f"df = {df}.merge({plan.dim_table}[['{plan.join_key}', '{plan.dim}']], "
                     f"on='{plan.join_key}')")
        df = "df"
    agg = f"['{plan.metric}'].sum()" if plan.metric else ".size()"
    lines.append(f"result = ({df}.groupby('{plan.dim}'){agg}"
                 f"\n          .sort_values(ascending={sort_asc})"
                 + (f".head({n})" if n else "") + ")")
    return "\n".join(lines)


# ----------------------------------------------------------------- execution
def _call(session: Session, name: str, args: dict[str, Any], label: str) -> Iterator[Event | ToolOutput]:
    yield step("tool_call", label, tool=name, input=args)
    out = execute_tool(session, name, args)
    yield from out.events
    yield step("tool_result", out.summary, tool=name, error=out.is_error)
    yield out


def _run(session: Session, name: str, args: dict[str, Any], label: str, sink: list[ToolOutput]) -> Iterator[Event]:
    for item in _call(session, name, args, label):
        if isinstance(item, ToolOutput):
            sink.append(item)
        else:
            yield item


def run_offline_turn(session: Session, question: str, note: str | None = None) -> Iterator[Event]:
    if not session.tables:
        yield Event("answer", {"text": "Upload a CSV (or load the sample data) first, then ask me "
                                       "a question about it.", "usage": {}, "model": "offline"})
        return
    plan = make_plan(session, question)
    yield step("thinking", _plan_text(plan), plan=plan.__dict__)
    handler = {
        "rank": _rank, "breakdown": _rank, "trend": _trend, "anomalies": _anomalies,
        "forecast": _forecast, "summary": _summary, "quality": _quality,
        "underperform": _underperform, "sql": _sql_again,
    }.get(plan.intent, _unknown)
    answer = yield from handler(session, plan, question)
    if plan.intent != "sql":
        session.offline_context["last_plan"] = plan
    if note:
        answer = f"> {note}\n\n{answer}"
    yield Event("answer", {"text": answer, "usage": {}, "model": "offline"})


def _plan_text(p: Plan) -> str:
    what = f"sum of {p.metric}" if p.metric else "row count"
    by = f" by {p.dim}" + (f" (joined from {p.dim_table} on {p.join_key})" if p.dim_table else "") if p.dim else ""
    return f"Intent: {p.intent}. Table: {p.table}. Measure: {what}{by}."


def _fmt(v: Any) -> str:
    if v is None:
        return "n/a"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{f:,.0f}" if abs(f) >= 100 or f.is_integer() else f"{f:,.2f}"


def _followups(*qs: str) -> str:
    return "FOLLOWUPS: " + " | ".join(qs[:3])


def _rank(session: Session, plan: Plan, question: str):
    t = session.tables[plan.table]
    if not plan.dim:
        ent = sem.entity_column(t) if re.search(r"customer|client|account", question.lower()) else None
        dims = sem.dimensions(t)
        plan.dim = (ent or (dims[0] if dims else None) or t.columns[0]).name
    val = _value_name(plan)
    limit = plan.n if plan.intent == "rank" else 50
    sql = (f"SELECT {_dim_ref(plan)} AS {q(plan.dim)}, {_agg_sql(plan, val)}\n"
           f"FROM {_from_sql(plan)}\nGROUP BY 1\nORDER BY {val} {'ASC' if plan.ascending else 'DESC'}\n"
           f"LIMIT {limit}")
    outs: list[ToolOutput] = []
    yield from _run(session, "run_sql", {
        "sql": sql, "purpose": f"{'Rank' if plan.intent == 'rank' else 'Break down'} {plan.dim} by {val}",
        "pandas_code": _pandas_group(plan, plan.ascending, limit)}, "Aggregating with SQL", outs)
    total_sql = f"SELECT {_agg_sql(plan, 'v')} FROM {q(plan.table)} AS f"
    rows = session.query(sql).rows
    total = session.query(total_sql).rows[0][0] or 0
    if not rows:
        return "The query returned no rows."
    chart = plan.chart or ("pie" if plan.intent == "breakdown" and len(rows) <= 8 else
                           "horizontal_bar" if len(rows) > 6 else "bar")
    yield from _run(session, "create_chart", {
        "sql": sql, "chart_type": chart, "x": plan.dim, "y": [val],
        "title": f"{val.replace('_', ' ').title()} by {plan.dim.replace('_', ' ')}"},
        "Charting the result", outs)

    top = rows[0]
    word = "lowest" if plan.ascending else "highest"
    measure = plan.metric or "rows"
    what = f"the {word} {measure}" if plan.metric else ("the fewest" if plan.ascending else "the most") + " records"
    lead = (f"**{top[0]}** has {what}: **{_fmt(top[1])}**"
            + (f" ({top[1] / total:.1%} of the total {_fmt(total)})." if total else "."))
    bullets = []
    if len(rows) > 1:
        second = rows[1]
        gap = abs(top[1] - second[1]) / abs(top[1]) if top[1] else None
        bullets.append(f"Next is **{second[0]}** with {_fmt(second[1])}"
                       + (f" — {gap:.0%} {'below' if not plan.ascending else 'above'} the "
                          f"{'leader' if not plan.ascending else 'lowest'}." if gap else "."))
    n_groups = session.query(f"SELECT COUNT(DISTINCT {_dim_ref(plan)}) FROM {_from_sql(plan)}").rows[0][0]
    if len(rows) >= 3 and total and n_groups > len(rows):
        share = sum(r[1] or 0 for r in rows[: min(len(rows), plan.n)]) / total
        bullets.append(f"The {min(len(rows), plan.n)} shown account for {share:.0%} of all {measure}.")
    if plan.metric and t.quality.get("issues"):
        neg = [i for i in t.quality["issues"] if i["type"] in ("negative_values", "duplicates")]
        if neg:
            bullets.append("Caveat: " + "; ".join(i["message"].rstrip(".") for i in neg[:2]) + ".")
    how = [f"Summed `{plan.metric}` per `{plan.dim}` in `{plan.table}`" if plan.metric
           else f"Counted rows per `{plan.dim}` in `{plan.table}`"]
    if plan.dim_table:
        how.append(f"Joined `{plan.dim_table}` on `{plan.join_key}` to get `{plan.dim}`.")
    how.append("Sorted " + ("ascending" if plan.ascending else "descending") + f", top {limit}.")
    return _compose(lead, bullets, how, _followups(
        f"Show monthly {measure} trend for {top[0]}", f"Which {plan.dim} is underperforming?",
        f"Detect anomalies in {measure}"))


def _trend(session: Session, plan: Plan, question: str):
    t = session.tables[plan.table]
    date = sem.date_column(t)
    if not date:
        return f"`{t.name}` has no date column, so I can't build a trend."
    val = _value_name(plan)
    period = f"date_trunc('{plan.freq}', f.{q(date.name)})"
    dim_sel = f", {_dim_ref(plan)} AS {q(plan.dim)}" if plan.dim else ""
    sql = (f"SELECT {period} AS period{dim_sel}, {_agg_sql(plan, val)}\nFROM {_from_sql(plan)}\n"
           f"GROUP BY ALL\nORDER BY period")
    pandas = (f"result = ({plan.table}.groupby([pd.Grouper(key='{date.name}', freq='"
              f"{ {'day': 'D', 'week': 'W', 'month': 'MS', 'quarter': 'QS', 'year': 'YS'}[plan.freq]}')"
              + (f", '{plan.dim}'" if plan.dim and not plan.dim_table else "") + "])"
              + (f"['{plan.metric}'].sum()" if plan.metric else ".size()") + ")")
    outs: list[ToolOutput] = []
    yield from _run(session, "run_sql", {"sql": sql, "purpose": f"{plan.freq.title()}ly {val}",
                                          "pandas_code": pandas}, "Aggregating by period", outs)
    yield from _run(session, "create_chart", {
        "sql": sql, "chart_type": plan.chart or "line", "x": "period", "y": [val],
        "series": plan.dim, "title": f"{val.replace('_', ' ').title()} by {plan.freq}"
        + (f" and {plan.dim}" if plan.dim else "")}, "Charting the trend", outs)

    series_sql = (f"SELECT {period} AS period, {_agg_sql(plan, 'v')} FROM {q(plan.table)} AS f "
                  f"GROUP BY 1 ORDER BY 1")
    rows = session.query(series_sql).rows
    if len(rows) < 2:
        return "Not enough periods to describe a trend."
    first, last = rows[0], rows[-1]
    peak = max(rows, key=lambda r: r[1] or 0)
    low = min(rows, key=lambda r: r[1] or 0)
    lbl = lambda r: str(r[0])[:7] if plan.freq in ("month", "quarter") else str(r[0])[:10]  # noqa: E731
    measure = plan.metric or "rows"
    lead = (f"{measure.title()} went from **{_fmt(first[1])}** in {lbl(first)} to "
            f"**{_fmt(last[1])}** in {lbl(last)} across {len(rows)} {plan.freq}s.")
    bullets = [f"Peak: **{lbl(peak)}** ({_fmt(peak[1])}); low: **{lbl(low)}** ({_fmt(low[1])})."]
    if len(rows) >= 24 and plan.freq == "month":
        a = sum(r[1] or 0 for r in rows[-12:])
        b = sum(r[1] or 0 for r in rows[-24:-12])
        if b:
            bullets.append(f"Last 12 months vs the 12 before: {_fmt(a)} vs {_fmt(b)} ({(a - b) / b:+.1%}).")
    avg = sum(r[1] or 0 for r in rows) / len(rows)
    if peak[1] and avg and peak[1] > 1.6 * avg:
        bullets.append(f"{lbl(peak)} is {peak[1] / avg:.1f}× the average {plan.freq} — "
                       "worth checking for one-off orders (try “detect anomalies”).")
    how = [f"Grouped `{plan.table}` by `date_trunc('{plan.freq}', {date.name})`"
           + (f" and `{plan.dim}`" if plan.dim else ""),
           f"Measure: {'sum of `' + plan.metric + '`' if plan.metric else 'row count'}."]
    return _compose(lead, bullets, how, _followups(
        f"Forecast {measure} for the next 3 months", f"Show {plan.freq}ly {measure} by region",
        f"Detect anomalies in {measure}"))


def _anomalies(session: Session, plan: Plan, question: str):
    t = session.tables[plan.table]
    metric = plan.metric or (sem.main_metric(t).name if sem.main_metric(t) else None)
    if not metric:
        return f"`{t.name}` has no numeric column to check for anomalies."
    outs: list[ToolOutput] = []
    args: dict[str, Any] = {"table": t.name, "column": metric, "mode": "rows"}
    if plan.dim and not plan.dim_table:
        args["group_by"] = plan.dim
    yield from _run(session, "detect_anomalies", args, f"Scoring every {metric} value", outs)
    date = sem.date_column(t)
    if date:
        # Split the time series by the most business-meaningful low-cardinality dimension
        # (region/segment/channel/category …); fall back to the smallest dimension.
        prefs = ("region", "area", "territory", "market", "segment", "channel", "category", "type")
        cands = [d for d in sem.dimensions(t) if d.distinct <= 8]
        cands.sort(key=lambda d: next((i for i, p in enumerate(prefs) if p in d.name.lower()), len(prefs)))
        best = cands[0].name if cands else None
        ts_args = {"table": t.name, "column": metric, "mode": "time_series",
                   "date_column": date.name, "freq": plan.freq, "group_by": best}
        yield from _run(session, "detect_anomalies", {k: v for k, v in ts_args.items() if v},
                        f"Checking each {plan.freq} against its neighbours"
                        + (f", per {best}" if best else ""), outs)
    reports = [json.loads(o.content) for o in outs if not o.is_error]
    if not reports:
        return "Anomaly detection failed: " + "; ".join(o.content for o in outs)
    row_rep = reports[0]
    lead = (f"I found **{row_rep['flagged']}** unusual `{metric}` values out of "
            f"{row_rep['checked']:,} rows" + (f" and **{reports[1]['flagged']}** unusual periods."
                                              if len(reports) > 1 else "."))
    bullets = []
    for item in row_rep["items"][:4]:
        ident = item.get(t.columns[0].name) or item.get("id") or f"row {item.get('row')}"
        bullets.append(f"**{ident}** — {item['reason']} {_cause(item, metric)}")
    if len(reports) > 1:
        for item in reports[1]["items"][:3]:
            bullets.append(f"**{item['label']}** — {item['reason']}")
    notes = row_rep.get("notes", [])[:2]
    how = [f"Rows: robust z-score (median/MAD), flag rule {row_rep['baseline'].get('flag_rule')}.",
           *notes]
    if len(reports) > 1:
        how.append(f"Periods: {reports[1]['method']}; flag rule {reports[1]['baseline']['flag_rule']}.")
    return _compose(lead, bullets, how, _followups(
        "Show the flagged orders' details", f"Total {metric} excluding anomalies",
        "Which region had the largest drop?"))


def _cause(item: dict[str, Any], metric: str) -> str:
    r = item["reason"]
    if "negative" in r:
        return "_Likely cause: refund or reversal booked as a negative sale._"
    if "quantity" in r and "×" in r:
        return "_Likely cause: bulk order or a quantity typo (extra zeros) — confirm with the order owner._"
    if "unit_price" in r:
        return "_Likely cause: price entered in the wrong unit (e.g. pence vs pounds)._"
    return ""


def _forecast(session: Session, plan: Plan, question: str):
    t = session.tables[plan.table]
    date = sem.date_column(t)
    if not date or not plan.metric:
        return "Forecasting needs a date column and a numeric measure."
    m = re.search(r"next\s+(\d+|" + "|".join(NUM_WORDS) + r")", question.lower())
    periods = (int(m.group(1)) if m and m.group(1).isdigit() else NUM_WORDS.get(m.group(1), 3)) if m else 3
    outs: list[ToolOutput] = []
    yield from _run(session, "forecast", {"table": t.name, "date_column": date.name,
                                           "value_column": plan.metric, "periods": periods,
                                           "freq": plan.freq}, "Fitting a forecast", outs)
    if outs[-1].is_error:
        return outs[-1].content
    res = json.loads(outs[-1].content)
    rows = res["forecast"]
    lead = (f"Projected {plan.metric} for **{rows[0]['label']}** is **{_fmt(rows[0]['forecast'])}** "
            f"(80% range {_fmt(rows[0]['low_80'])}–{_fmt(rows[0]['high_80'])}).")
    bullets = [f"{r['label']}: {_fmt(r['forecast'])} ({_fmt(r['low_80'])}–{_fmt(r['high_80'])})"
               for r in rows[1:]]
    if res.get("backtest_mape_pct") is not None:
        bullets.append(f"Backtest error on held-out recent periods: {res['backtest_mape_pct']}% MAPE.")
    how = [f"{res['model']} fitted on {res['history_periods']} {plan.freq}s of `{plan.metric}`.",
           *res.get("notes", [])]
    return _compose(lead, bullets, how, _followups(
        "Forecast by region", "Show the monthly trend", "Detect anomalies in the history"))


def _summary(session: Session, plan: Plan, question: str):
    outs: list[ToolOutput] = []
    yield from _run(session, "profile_dataset", {"table": plan.table}, f"Profiling {plan.table}", outs)
    prof = json.loads(outs[-1].content)
    t = session.tables[plan.table]
    date = sem.date_column(t)
    metric = sem.main_metric(t)
    if date and metric:
        sql = (f"SELECT date_trunc('month', {q(date.name)}) AS month, SUM({q(metric.name)}) AS "
               f"total_{metric.name} FROM {q(t.name)} GROUP BY 1 ORDER BY 1")
        yield from _run(session, "create_chart", {"sql": sql, "chart_type": "area", "x": "month",
                                                  "y": [f"total_{metric.name}"],
                                                  "title": f"Monthly {metric.name}"}, "Charting the headline metric", outs)
    lead = (f"`{t.name}` has **{t.rows:,} rows** and {len(t.columns)} columns"
            + (f", covering {date.min} to {date.max}" if date else "") + ".")
    if metric:
        lead += f" Total {metric.name}: **{_fmt(prof['numeric'][metric.name]['sum'])}**."
    bullets = prof["insights"][:5]
    how = [f"Profiled every column of `{t.name}`; insights are computed from SQL aggregates.",
           f"Data-quality score {t.quality.get('score')}/100."]
    return _compose(lead, bullets, how, _followups(
        "Which region generated the highest revenue?", "Show monthly sales trends",
        "Detect anomalies in the dataset"))


def _quality(session: Session, plan: Plan, question: str):
    lines = []
    for t in session.tables.values():
        issues = t.quality.get("issues", [])
        lines.append(f"**{t.name}** — score {t.quality.get('score')}/100, {len(issues)} issue(s)")
        lines += [f"  - _{i['severity']}_ · {i['column'] or 'all columns'}: {i['message']}" for i in issues[:6]]
    yield step("tool_result", "Read data-quality reports computed at upload", tool="data_quality")
    return _compose("Data-quality checks for every loaded table:", lines,
                    ["Checks run at upload: duplicates, missing values, negative amounts, "
                     "future dates, mixed types, constant columns, repeated keys."],
                    _followups("Detect anomalies in the dataset", "Summarise this dataset",
                               "How many duplicate rows are there?"))


def _underperform(session: Session, plan: Plan, question: str):
    t = session.tables[plan.table]
    date = sem.date_column(t)
    if not plan.dim:
        prod = t.column("product") or (sem.dimensions(t)[0] if sem.dimensions(t) else None)
        if not prod:
            return "I couldn't find a category column to compare."
        plan.dim = prod.name
    if not plan.metric or not date:
        plan.ascending = True
        return (yield from _rank(session, plan, question))
    d, m = _dim_ref(plan), f"f.{q(plan.metric)}"
    dt = f"f.{q(date.name)}"
    sql = (
        f"WITH bounds AS (SELECT MAX({q(date.name)}) AS max_d FROM {q(plan.table)}),\n"
        f"agg AS (\n  SELECT {d} AS {q(plan.dim)},\n"
        f"    SUM({m}) AS total_{plan.metric},\n"
        f"    SUM({m}) FILTER (WHERE {dt} > max_d - INTERVAL 12 MONTH) AS last_12m,\n"
        f"    SUM({m}) FILTER (WHERE {dt} <= max_d - INTERVAL 12 MONTH\n"
        f"                     AND {dt} > max_d - INTERVAL 24 MONTH) AS prior_12m\n"
        f"  FROM {_from_sql(plan)}, bounds\n  GROUP BY 1\n)\n"
        f"SELECT *, ROUND(100.0 * (last_12m - prior_12m) / NULLIF(prior_12m, 0), 1) AS yoy_growth_pct,\n"
        f"  ROUND(100.0 * total_{plan.metric} / SUM(total_{plan.metric}) OVER (), 1) AS share_pct\n"
        f"FROM agg\nORDER BY yoy_growth_pct ASC NULLS LAST")
    pandas = (f"cut = {plan.table}['{date.name}'].max() - pd.DateOffset(months=12)\n"
              f"last = {plan.table}[{plan.table}['{date.name}'] > cut].groupby('{plan.dim}')['{plan.metric}'].sum()\n"
              f"prior = {plan.table}[({plan.table}['{date.name}'] <= cut) & ({plan.table}['{date.name}'] > cut - pd.DateOffset(months=12))]"
              f".groupby('{plan.dim}')['{plan.metric}'].sum()\n"
              f"yoy = ((last - prior) / prior * 100).sort_values()")
    outs: list[ToolOutput] = []
    yield from _run(session, "run_sql", {"sql": sql, "purpose": f"Total, share and YoY growth per {plan.dim}",
                                          "pandas_code": pandas}, "Comparing level and growth", outs)
    yield from _run(session, "create_chart", {"sql": sql, "chart_type": "horizontal_bar", "x": plan.dim,
                                              "y": ["yoy_growth_pct"],
                                              "title": f"Year-over-year growth by {plan.dim} (%)"},
                    "Charting growth", outs)
    rows = session.query(sql).rows
    cols = session.query(sql).columns
    rec = [dict(zip(cols, r, strict=False)) for r in rows]
    shares = sorted(r["share_pct"] or 0 for r in rec)
    median_share = shares[len(shares) // 2] if shares else 0
    flagged = [r for r in rec if (r["yoy_growth_pct"] is not None and r["yoy_growth_pct"] < -10)
               or (r["share_pct"] or 0) < median_share / 2]
    if not flagged:
        flagged = rec[:2]
    names = ", ".join(f"**{r[plan.dim]}**" for r in flagged[:6])
    lead = f"Underperforming {plan.dim}s: {names}."
    bullets = [f"**{r[plan.dim]}** — {_fmt(r['last_12m'])} in the last 12 months vs "
               f"{_fmt(r['prior_12m'])} before ({r['yoy_growth_pct']:+.1f}% YoY), "
               f"{r['share_pct']}% of total {plan.metric}."
               for r in flagged[:6] if r["yoy_growth_pct"] is not None]
    best = max(rec, key=lambda r: r["yoy_growth_pct"] if r["yoy_growth_pct"] is not None else -1e9)
    bullets.append(f"For contrast, **{best[plan.dim]}** grew {best['yoy_growth_pct']:+.1f}% YoY.")
    how = [f"Underperforming = year-over-year decline worse than −10%, or a share of total "
           f"{plan.metric} below half the median {plan.dim}.",
           f"Last 12 months are measured back from the latest date in `{plan.table}`."]
    return _compose(lead, bullets, how, _followups(
        f"Show monthly trend for {flagged[0][plan.dim]}", f"Which regions buy {flagged[0][plan.dim]}?",
        "Forecast revenue for the next 3 months"))


def _sql_again(session: Session, plan: Plan, question: str):
    last = next((a for turn in reversed(session.turns) for a in turn.artifacts
                 if a.get("type") == "sql"), None)
    if not last:
        # No previous query: answer the question and show its SQL.
        plan.intent = classify(re.sub(r"\b(sql|query|code|pandas|generate|write|show)\b", "", question))
        if plan.intent in ("sql", "unknown"):
            plan.intent = "rank"
        handler = {"rank": _rank, "trend": _trend, "breakdown": _rank,
                   "underperform": _underperform}.get(plan.intent, _rank)
        body = yield from handler(session, plan, question)
        return body
    data = last["data"]
    yield step("thinking", "Re-using the SQL from the previous answer.")
    yield Event("sql", data)
    text = f"Here is the SQL behind the previous answer:\n\n```sql\n{data['sql']}\n```"
    if data.get("pandas"):
        text += f"\n\nPandas equivalent:\n\n```python\n{data['pandas']}\n```"
    return _compose(text, [], ["DuckDB SQL dialect; table names match the uploaded file names."],
                    _followups("Explain this query step by step", "Show it as a chart",
                               "Detect anomalies in the dataset"))


def _unknown(session: Session, plan: Plan, question: str):
    yield step("thinking", "No rule matched this question in offline mode.")
    t = session.tables[plan.table]
    metric = sem.main_metric(t)
    dims = sem.dimensions(t)
    ex = [f"Which {dims[0].name} has the highest {metric.name}?" if dims and metric else "Summarise this dataset",
          f"Show monthly {metric.name} trend" if metric else "Check data quality",
          "Detect anomalies in the dataset"]
    return _compose(
        "I'm running in **offline mode** (no LLM key configured), which understands rankings, "
        "breakdowns, trends, anomalies, forecasts, summaries, data quality and SQL requests. "
        "I couldn't map this question to one of those.",
        [f"Try: “{e}”" for e in ex],
        ["Set `ANTHROPIC_API_KEY` to enable free-form questions answered by Claude."],
        _followups(*ex))


def _compose(lead: str, bullets: list[str], how: list[str], followups: str) -> str:
    parts = [lead]
    if bullets:
        parts.append("\n".join(b if b.startswith("  ") else f"- {b}" for b in bullets))
    parts.append("**How I got this**\n" + "\n".join(f"- {h}" for h in how if h))
    parts.append(followups)
    return "\n\n".join(parts)
