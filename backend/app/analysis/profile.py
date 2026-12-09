"""Dataset profiling and deterministic 'insight candidates' for summaries and dashboards."""

from __future__ import annotations

from typing import Any

import pandas as pd

from app.analysis import semantics as sem
from app.core.session import Session, TableInfo
from app.core.sql_guard import quote_ident as q


def profile_table(session: Session, table: TableInfo) -> dict[str, Any]:
    t = q(table.name)
    out: dict[str, Any] = {
        "table": table.name, "rows": table.rows, "columns": len(table.columns),
        "quality_score": table.quality.get("score"),
        "numeric": {}, "categorical": {}, "date_range": None, "insights": [],
    }
    for c in sem.metric_columns(table)[:8]:
        r = session.query(
            f"SELECT SUM({q(c.name)}) s, AVG({q(c.name)}) mean, MEDIAN({q(c.name)}) med, "
            f"QUANTILE_CONT({q(c.name)}, 0.05) p5, QUANTILE_CONT({q(c.name)}, 0.95) p95, "
            f"MIN({q(c.name)}) mn, MAX({q(c.name)}) mx FROM {t}"
        ).rows[0]
        out["numeric"][c.name] = dict(zip(["sum", "mean", "median", "p5", "p95", "min", "max"], r, strict=False))

    metric = sem.main_metric(table)
    for d in sem.dimensions(table)[:5]:
        agg = f"SUM({q(metric.name)})" if metric else "COUNT(*)"
        rows = session.query(
            f"SELECT {q(d.name)} k, COUNT(*) n, {agg} v FROM {t} GROUP BY 1 ORDER BY v DESC NULLS LAST"
        ).rows
        total = sum((r[2] or 0) for r in rows) or 1
        out["categorical"][d.name] = [
            {"value": r[0], "rows": r[1], "metric": r[2], "share": round((r[2] or 0) / total, 4)}
            for r in rows[:8]
        ]
    date = sem.date_column(table)
    if date:
        out["date_range"] = {"column": date.name, "min": date.min, "max": date.max}
    out["insights"] = insight_candidates(session, table)
    return out


def insight_candidates(session: Session, table: TableInfo) -> list[str]:
    """Facts worth mentioning. Each is computed, never guessed."""
    insights: list[str] = []
    metric, date = sem.main_metric(table), sem.date_column(table)
    t = q(table.name)
    if not metric:
        return insights
    m = q(metric.name)
    total = session.query(f"SELECT SUM({m}) FROM {t}").rows[0][0] or 0

    for d in sem.dimensions(table)[:3]:
        rows = session.query(
            f"SELECT {q(d.name)}, SUM({m}) v FROM {t} GROUP BY 1 ORDER BY v DESC NULLS LAST"
        ).rows
        if len(rows) >= 2 and total:
            top, bottom = rows[0], rows[-1]
            insights.append(
                f"{sem.humanize(d.name).capitalize()} '{top[0]}' leads with {_n(top[1])} "
                f"{metric.name} ({top[1] / total:.0%} of total); '{bottom[0]}' is lowest at "
                f"{_n(bottom[1])} ({bottom[1] / total:.0%})."
            )

    ent = sem.entity_column(table)
    if ent and total:
        rows = session.query(
            f"SELECT {q(ent.name)}, SUM({m}) v FROM {t} GROUP BY 1 ORDER BY v DESC NULLS LAST"
        ).rows
        n_top = max(1, len(rows) // 5)
        share = sum(r[1] or 0 for r in rows[:n_top]) / total
        insights.append(
            f"Concentration: the top 20% of {sem.humanize(ent.name)}s ({n_top} of {len(rows)}) "
            f"generate {share:.0%} of {metric.name}."
        )

    if date:
        rows = session.query(
            f"SELECT date_trunc('month', {q(date.name)}) mth, SUM({m}) v FROM {t} "
            f"GROUP BY 1 ORDER BY 1"
        ).rows
        if len(rows) >= 24:
            last12 = sum(r[1] or 0 for r in rows[-12:])
            prev12 = sum(r[1] or 0 for r in rows[-24:-12])
            if prev12:
                insights.append(
                    f"Last 12 months {metric.name} {_n(last12)} vs {_n(prev12)} in the 12 months "
                    f"before ({(last12 - prev12) / prev12:+.1%} year over year)."
                )
        if len(rows) >= 3:
            best = max(rows, key=lambda r: r[1] or 0)
            insights.append(f"Peak month: {str(best[0])[:7]} with {_n(best[1])} {metric.name}.")

    issues = [i for i in table.quality.get("issues", []) if i["severity"] != "info"]
    if issues:
        insights.append("Data quality: " + "; ".join(
            f"{i['column'] or 'rows'} — {i['message']}" for i in issues[:3]))
    return insights


def _n(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{f:,.0f}" if abs(f) >= 100 else f"{f:,.2f}"


def frame_preview(df: pd.DataFrame, n: int = 5) -> list[dict[str, Any]]:
    return df.head(n).astype(object).where(df.head(n).notna(), None).to_dict("records")
