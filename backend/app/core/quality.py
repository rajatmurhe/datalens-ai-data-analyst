"""Data-quality checks run on every upload (bonus: data quality checks)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    from app.core.session import ColumnInfo

_NONNEG_HINT = re.compile(r"(price|qty|quantity|amount|revenue|sales|cost|units|count)", re.I)
_ID_HINT = re.compile(r"(^id$|_id$|^id_)", re.I)


def quality_report(df: pd.DataFrame, columns: list[ColumnInfo]) -> dict[str, Any]:
    """Return a score (0-100) and a list of issues with severity and a plain-English message."""
    issues: list[dict[str, Any]] = []
    n = len(df)

    dup = int(df.duplicated().sum())
    if dup:
        issues.append(_issue("warning", "duplicates", None,
                             f"{dup} fully duplicated rows ({dup / n:.1%}).", dup))

    for idx, col in enumerate(columns):
        s = df[col.name]
        if col.nulls:
            share = col.nulls / n
            sev = "error" if share > 0.5 else "warning" if share > 0.05 else "info"
            issues.append(_issue(sev, "missing", col.name,
                                 f"{col.nulls} missing values ({share:.1%}).", col.nulls))
        if col.distinct <= 1 and n > 1:
            issues.append(_issue("info", "constant", col.name,
                                 "Column has a single value; it carries no information."))
        # The first *_id column is treated as the row key: repeats there are suspicious.
        if idx == 0 and _ID_HINT.search(col.name) and col.distinct < n - col.nulls:
            dupes = (n - col.nulls) - col.distinct
            issues.append(_issue("warning", "duplicate_keys", col.name,
                                 f"{dupes} key values appear more than once.", dupes))
        if col.kind == "numeric" and _NONNEG_HINT.search(col.name):
            neg = int((s < 0).sum())
            if neg:
                issues.append(_issue("warning", "negative_values", col.name,
                                     f"{neg} negative values in a column that is usually ≥ 0 "
                                     "(refunds or entry errors?).", neg))
        if col.kind == "temporal":
            ts = pd.to_datetime(s, errors="coerce")
            future = int((ts > pd.Timestamp.now() + pd.Timedelta(days=1)).sum())
            if future:
                issues.append(_issue("warning", "future_dates", col.name,
                                     f"{future} dates are in the future.", future))
        if col.kind == "text" and s.dtype == object:
            numeric_like = pd.to_numeric(s.dropna().astype(str).str.replace(",", ""),
                                         errors="coerce").notna().mean()
            if 0.8 < numeric_like < 1.0:
                issues.append(_issue("warning", "mixed_types", col.name,
                                     f"{numeric_like:.0%} of values are numbers; the rest "
                                     "are text, so the column was read as text."))

    weights = {"error": 25, "warning": 8, "info": 2}
    score = max(0, 100 - sum(weights[i["severity"]] for i in issues))
    return {"score": score, "rows": n, "columns": len(columns), "issues": issues}


def _issue(severity: str, kind: str, column: str | None, message: str,
           count: int | None = None) -> dict[str, Any]:
    out = {"severity": severity, "type": kind, "column": column, "message": message}
    if count is not None:
        out["count"] = count
    return out
