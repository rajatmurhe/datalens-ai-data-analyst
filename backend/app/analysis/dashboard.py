"""Auto-generated dashboard: KPI tiles + a handful of charts chosen from column roles."""

from __future__ import annotations

from typing import Any

from app.analysis import semantics as sem
from app.analysis.anomaly import detect_series_anomalies
from app.analysis.charts import build_chart
from app.core.session import Session, TableInfo
from app.core.sql_guard import quote_ident as q


def build_dashboard(session: Session, table: TableInfo) -> dict[str, Any]:
    t = q(table.name)
    metric, date, dims = sem.main_metric(table), sem.date_column(table), sem.dimensions(table)
    ent = sem.entity_column(table)
    kpis: list[dict[str, Any]] = [{"label": "Rows", "value": table.rows, "format": "int"}]
    charts: list[dict[str, Any]] = []

    if metric:
        m = q(metric.name)
        total, avg = session.query(f"SELECT SUM({m}), AVG({m}) FROM {t}").rows[0]
        kpis.insert(0, {"label": f"Total {sem.humanize(metric.name)}", "value": total, "format": "num"})
        kpis.append({"label": f"Avg {sem.humanize(metric.name)} / row", "value": avg, "format": "num"})
    if ent:
        n = session.query(f"SELECT COUNT(DISTINCT {q(ent.name)}) FROM {t}").rows[0][0]
        kpis.append({"label": f"Distinct {sem.humanize(ent.name)}s", "value": n, "format": "int"})

    agg = f"SUM({q(metric.name)})" if metric else "COUNT(*)"
    val = f"total_{metric.name}" if metric else "rows"

    if date:
        sql = (f"SELECT date_trunc('month', {q(date.name)}) AS month, {agg} AS {val} "
               f"FROM {t} GROUP BY 1 ORDER BY 1")
        rows = session.query(sql).rows
        if len(rows) >= 2:
            charts.append({**build_chart(session.frame(sql), "area", "month", [val],
                                         title=f"{sem.humanize(val).capitalize()} by month"),
                           "sql": sql, "span": 2})
            last, prev = rows[-1][1] or 0, rows[-2][1] or 0
            if prev:
                kpis.append({"label": "Last month vs previous", "value": (last - prev) / prev,
                             "format": "pct"})
        if metric:
            rep = detect_series_anomalies(session.frame(f"SELECT {q(date.name)}, {q(metric.name)} FROM {t}"),
                                          date.name, metric.name)
            kpis.append({"label": "Anomalous months", "value": rep.total_flagged, "format": "int"})

    for i, d in enumerate(dims[:3]):
        sql = (f"SELECT {q(d.name)}, {agg} AS {val} FROM {t} WHERE {q(d.name)} IS NOT NULL "
               f"GROUP BY 1 ORDER BY 2 DESC LIMIT 12")
        df = session.frame(sql)
        pie_ok = i == 1 and len(df) <= 8 and bool((df[val] >= 0).all())
        kind = "pie" if pie_ok else ("horizontal_bar" if len(df) > 6 else "bar")
        charts.append({**build_chart(df, kind, d.name, [val],
                                     title=f"{sem.humanize(val).capitalize()} by {sem.humanize(d.name)}"),
                       "sql": sql, "span": 1})

    if ent:
        sql = (f"SELECT {q(ent.name)}, {agg} AS {val} FROM {t} GROUP BY 1 ORDER BY 2 DESC LIMIT 10")
        charts.append({**build_chart(session.frame(sql), "horizontal_bar", ent.name, [val],
                                     title=f"Top 10 {sem.humanize(ent.name)}s"), "sql": sql, "span": 1})

    return {"table": table.name, "kpis": kpis, "charts": charts,
            "quality": table.quality}
