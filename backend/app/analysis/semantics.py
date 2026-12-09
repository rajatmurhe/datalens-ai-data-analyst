"""Heuristics that guess the role of columns (main metric, date, dimensions, ids)."""

from __future__ import annotations

import re

from app.core.session import ColumnInfo, TableInfo

_METRIC_PRIORITY = [
    r"^revenue$", r"revenue", r"^sales$", r"sales", r"^amount$", r"amount", r"total",
    r"profit", r"value", r"price", r"cost", r"quantity|qty|units", r"count",
]
_ID = re.compile(r"(^id$|_id$|^id_|_key$|^key$|code$|zip|postcode|phone)", re.I)


def is_id(col: ColumnInfo, rows: int) -> bool:
    if _ID.search(col.name):
        return True
    return col.kind == "text" and col.distinct > 0.9 * max(rows, 1)


def metric_columns(t: TableInfo) -> list[ColumnInfo]:
    return [c for c in t.columns if c.kind == "numeric" and not is_id(c, t.rows)]


def main_metric(t: TableInfo) -> ColumnInfo | None:
    metrics = metric_columns(t)
    for pattern in _METRIC_PRIORITY:
        for c in metrics:
            if re.search(pattern, c.name, re.I):
                return c
    return metrics[0] if metrics else None


def date_column(t: TableInfo) -> ColumnInfo | None:
    temporal = [c for c in t.columns if c.kind == "temporal"]
    for c in temporal:
        if re.search(r"(order|txn|transaction|sale|invoice|created|event|date|time)", c.name, re.I):
            return c
    return temporal[0] if temporal else None


def dimensions(t: TableInfo, max_distinct: int = 60) -> list[ColumnInfo]:
    """Categorical columns useful for grouping, most useful first."""
    dims = [
        c for c in t.columns
        if c.kind in ("categorical", "boolean") and 1 < c.distinct <= max_distinct
        and not is_id(c, t.rows)
    ]
    return sorted(dims, key=lambda c: (c.distinct > 12, c.nulls, c.distinct))


def entity_column(t: TableInfo) -> ColumnInfo | None:
    """A 'who' column such as customer name, if present."""
    for c in t.columns:
        if (c.kind in ("categorical", "text") and "name" in c.name.lower()
                and re.search(r"(customer|client|account|user)", c.name, re.I)):
            return c
    for c in t.columns:
        if c.kind in ("categorical", "text") and re.search(r"(customer|client|account|user)", c.name, re.I):
            return c
    return None


def humanize(name: str) -> str:
    return name.replace("_", " ")
