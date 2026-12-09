"""Declarative chart specs rendered by the frontend (Recharts)."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.errors import QueryError

CHART_TYPES = ("bar", "horizontal_bar", "line", "area", "pie", "scatter", "histogram", "stacked_bar")
MAX_POINTS = 1000
MAX_PIE_SLICES = 8


def build_chart(
    df: pd.DataFrame,
    chart_type: str,
    x: str,
    y: list[str] | str | None = None,
    *,
    title: str = "",
    series: str | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
    highlight: list[Any] | None = None,
    bins: int = 20,
) -> dict[str, Any]:
    """Validate columns and produce a JSON-serialisable chart spec."""
    if chart_type not in CHART_TYPES:
        raise QueryError(f"Unknown chart type '{chart_type}'. Use one of: {', '.join(CHART_TYPES)}.")
    if df.empty:
        raise QueryError("The query returned no rows, so there is nothing to chart.")
    ys = [y] if isinstance(y, str) else list(y or [])
    for col in [x, *ys, *( [series] if series else [] )]:
        if col not in df.columns:
            raise QueryError(
                f"Column '{col}' is not in the query result. Result columns: {', '.join(df.columns)}."
            )

    df = df.copy()
    if chart_type == "histogram":
        values = pd.to_numeric(df[x], errors="coerce").dropna()
        if values.empty:
            raise QueryError(f"Column '{x}' has no numeric values to plot as a histogram.")
        counts, edges = np.histogram(values, bins=min(bins, max(5, values.nunique())))
        data = [
            {"bin": f"{_fmt(edges[i])}–{_fmt(edges[i + 1])}", "count": int(counts[i])}
            for i in range(len(counts))
        ]
        return _spec("bar", title, "bin", ["count"], data, x_label or x, y_label or "count")

    if not ys:
        raise QueryError("A y column is required for this chart type.")

    if series:  # long -> wide for multi-series line/bar
        df = df.pivot_table(index=x, columns=series, values=ys[0], aggfunc="sum").reset_index()
        df.columns = [str(c) for c in df.columns]
        ys = [c for c in df.columns if c != x][:12]

    if chart_type == "pie":
        df = df[[x, ys[0]]].dropna().sort_values(ys[0], ascending=False)
        if (df[ys[0]] < 0).any():
            raise QueryError("Pie charts need non-negative values; use a bar chart instead.")
        if len(df) > MAX_PIE_SLICES:
            head = df.head(MAX_PIE_SLICES - 1)
            other = pd.DataFrame({x: ["Other"], ys[0]: [df[ys[0]].iloc[MAX_PIE_SLICES - 1:].sum()]})
            df = pd.concat([head, other], ignore_index=True)

    if len(df) > MAX_POINTS:
        df = df.head(MAX_POINTS)
    data = [{k: _clean(v) for k, v in row.items()} for row in df[[x, *ys]].to_dict("records")]
    spec = _spec(chart_type, title, x, ys, data, x_label or x, y_label or (ys[0] if len(ys) == 1 else ""))
    if highlight:
        spec["highlight"] = [_clean(h) for h in highlight]
    return spec


def _spec(kind: str, title: str, x: str, ys: list[str], data: list[dict], xl: str, yl: str) -> dict:
    return {"type": kind, "title": title, "x": x, "y": ys, "data": data, "x_label": xl, "y_label": yl}


def _clean(v: Any) -> Any:
    if v is None or (isinstance(v, float) and not np.isfinite(v)):
        return None
    if isinstance(v, (pd.Timestamp,)):
        return v.strftime("%Y-%m-%d") if v == v.normalize() else v.isoformat()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return round(float(v), 4)
    return v


def _fmt(v: float) -> str:
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    return f"{v:.2f}".rstrip("0").rstrip(".")
