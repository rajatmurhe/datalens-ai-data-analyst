"""Anomaly detection with plain-English explanations.

Two modes:
* Row-level: robust z-score (median / MAD) on a numeric column, optionally within
  groups (e.g. amount relative to its merchant category). IQR fences and other
  numeric columns are used to explain *why* a row stands out.
* Time-series: aggregate a metric per period (optionally per group) and compare each
  period with a rolling-median baseline of its neighbours; flag large residuals.

Robust statistics are used because one extreme value inflates the mean and standard
deviation enough to hide itself (masking).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

MAD_SCALE = 1.4826  # makes MAD comparable to a standard deviation for normal data

FREQ_ALIAS = {"day": "D", "week": "W-SUN", "month": "MS", "quarter": "QS", "year": "YS"}
FREQ_LABEL = {"day": "%Y-%m-%d", "week": "week ending %Y-%m-%d", "month": "%b %Y",
              "quarter": "%Y-Q", "year": "%Y"}


@dataclass
class AnomalyReport:
    method: str
    column: str
    checked: int
    threshold: float
    baseline: dict[str, Any]
    items: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    chart: dict[str, Any] | None = None
    total_flagged: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method, "column": self.column, "checked": self.checked,
            "threshold": self.threshold, "baseline": self.baseline,
            "flagged": self.total_flagged, "shown": len(self.items), "items": self.items,
            "notes": self.notes,
        }


def robust_z(values: pd.Series) -> tuple[pd.Series, float, float]:
    """Return robust z-scores plus the median and the scale used."""
    med = float(values.median())
    mad = float((values - med).abs().median()) * MAD_SCALE
    if mad == 0:  # many identical values: fall back to mean absolute deviation
        mad = float((values - med).abs().mean()) * 1.253314
    if mad == 0:
        return pd.Series(0.0, index=values.index), med, 0.0
    return (values - med) / mad, med, mad


def detect_row_anomalies(
    df: pd.DataFrame,
    column: str,
    *,
    group_by: str | None = None,
    threshold: float = 3.5,
    id_column: str | None = None,
    context_columns: list[str] | None = None,
    max_items: int = 15,
) -> AnomalyReport:
    values = pd.to_numeric(df[column], errors="coerce")
    valid = values.notna()
    work = df.loc[valid].copy()
    work["__v"] = values[valid]
    if work.empty:
        return AnomalyReport("robust_z", column, 0, threshold, {}, notes=["No numeric values."])

    if group_by:
        parts = []
        for _, g in work.groupby(group_by, dropna=False):
            z, med, scale = robust_z(g["__v"])
            parts.append(pd.DataFrame({"__z": z, "__med": med, "__scale": scale}, index=g.index))
        work = work.join(pd.concat(parts))
    else:
        z, med, scale = robust_z(work["__v"])
        work["__z"], work["__med"], work["__scale"] = z, med, scale

    q1, q3 = work["__v"].quantile([0.25, 0.75])
    iqr = q3 - q1
    lo, hi = q1 - 3 * iqr, q3 + 3 * iqr  # "extreme" fences

    other_numeric = [
        c for c in df.select_dtypes("number").columns if c not in (column,) and df[c].nunique() > 2
    ]
    other_z = {c: robust_z(pd.to_numeric(df[c], errors="coerce").dropna()) for c in other_numeric}

    flagged = work[work["__z"].abs() >= threshold].copy()
    negatives = work[(work["__v"] < 0) & (work["__v"].median() > 0)]
    flagged = pd.concat([flagged, negatives[~negatives.index.isin(flagged.index)]])
    flagged["__abs"] = flagged["__z"].abs()
    flagged = flagged.sort_values("__abs", ascending=False)

    items = []
    for idx, row in flagged.head(max_items).iterrows():
        v, med, z = row["__v"], row["__med"], row["__z"]
        scope = f" for {group_by} = {row[group_by]}" if group_by else ""
        if v < 0 and med > 0:
            reason = (f"{column} is negative ({_n(v)}) while the typical value{scope} is "
                      f"{_n(med)}: likely a refund, reversal or sign error.")
            severity = "medium"
        else:
            ratio = v / med if med else float("inf")
            direction = "above" if z > 0 else "below"
            times = f" ({ratio:,.1f}× the median)" if med and ratio >= 3 else ""
            reason = (f"{column} = {_n(v)} is {abs(z):.1f} robust standard deviations {direction} "
                      f"the median {_n(med)}{scope}{times}.")
            if not group_by and (v > hi or v < lo):
                reason += " It is also outside the extreme IQR fence "
                reason += f"[{_n(lo)}, {_n(hi)}]."
            severity = "high" if abs(z) >= 3 * threshold else "medium"
        drivers = []
        for c, (zs, cmed, _) in other_z.items():
            if idx in zs.index and abs(zs[idx]) >= threshold:
                drivers.append(f"{c} = {_n(df.at[idx, c])} vs typical {_n(cmed)}")
        if drivers:
            reason += " Driven by unusual " + "; ".join(drivers[:2]) + "."
        record = {
            "row": int(idx) if isinstance(idx, (int, np.integer)) else str(idx),
            "value": _py(v),
            "score": round(float(z), 2),
            "severity": severity,
            "reason": reason,
        }
        if id_column and id_column in df.columns:
            record["id"] = _py(df.at[idx, id_column])
        record["context"] = {c: _py(df.at[idx, c]) for c in (context_columns or [])[:5]
                             if c in df.columns}
        items.append(record)

    base_med = float(work["__v"].median())
    report = AnomalyReport(
        method="robust_z" + (f" within {group_by}" if group_by else ""),
        column=column,
        checked=len(work),
        threshold=threshold,
        baseline={"median": _py(base_med), "q1": _py(q1), "q3": _py(q3),
                  "mean": _py(work["__v"].mean()), "flag_rule": f"|robust z| ≥ {threshold}"},
        items=items,
        total_flagged=len(flagged),
    )
    if len(flagged) > max_items:
        report.notes.append(f"{len(flagged)} rows were flagged; showing the {max_items} most extreme.")
    if len(flagged) == 0:
        report.notes.append("No values exceed the threshold; the distribution looks consistent.")
    mean = work["__v"].mean()
    if base_med and abs(mean - base_med) / abs(base_med) > 0.5:
        report.notes.append(
            f"Mean ({_n(mean)}) is far from the median ({_n(base_med)}): the data is skewed, so "
            "robust statistics were used instead of mean/standard deviation."
        )
    return report


def detect_series_anomalies(
    df: pd.DataFrame,
    date_col: str,
    value_col: str,
    *,
    freq: str = "month",
    group_by: str | None = None,
    agg: str = "sum",
    threshold: float = 3.0,
    window: int = 5,
    max_items: int = 15,
) -> AnomalyReport:
    rule = FREQ_ALIAS.get(freq, "MS")
    d = df[[date_col, value_col] + ([group_by] if group_by else [])].copy()
    d[date_col] = pd.to_datetime(d[date_col], errors="coerce")
    d[value_col] = pd.to_numeric(d[value_col], errors="coerce")
    d = d.dropna(subset=[date_col])
    if d.empty:
        return AnomalyReport("series_residual", value_col, 0, threshold, {}, notes=["No dates."])

    notes: list[str] = []
    last = d[date_col].max()
    period_end = (pd.Timestamp(last).to_period(_period_code(freq)).end_time.normalize())
    drop_last = freq != "day" and last.normalize() < period_end - pd.Timedelta(days=1)
    if drop_last:
        notes.append("The last period is incomplete and was excluded from the check.")

    groups = [(None, d)] if not group_by else list(d.groupby(group_by))
    items, series_for_chart, checked = [], [], 0
    for key, g in groups:
        s = g.set_index(date_col)[value_col].resample(rule).agg(agg).fillna(0)
        if drop_last and len(s):
            s = s.iloc[:-1]
        if len(s) < window + 2:
            continue
        # Baseline: centred rolling median of neighbours, excluding the point itself.
        neigh = pd.concat([s.shift(i) for i in range(1, window // 2 + 2)]
                          + [s.shift(-i) for i in range(1, window // 2 + 2)], axis=1)
        expected = neigh.median(axis=1, skipna=True)
        resid = s - expected
        z, _, scale = robust_z(resid.dropna())
        checked += len(s)
        for ts, zval in z.items():
            actual, exp = float(s[ts]), float(expected[ts])
            pct = (actual - exp) / exp * 100 if exp else float("nan")
            # Flag strong statistical outliers, or large business moves (±50%) that are
            # at least moderately unusual for this series.
            big_move = pct == pct and abs(pct) >= 50 and abs(zval) >= 2.0
            if abs(zval) < threshold and not big_move:
                continue
            label = _period_label(ts, freq)
            who = f"{group_by} = {key}: " if group_by else ""
            direction = "spike" if actual > exp else "drop"
            reason = (f"{who}{label} {value_col} was {_n(actual)} vs an expected ~{_n(exp)} from "
                      f"neighbouring periods ({pct:+.0f}%), {abs(zval):.1f}× the typical deviation "
                      f"— a {direction}.")
            items.append({
                "period": ts.strftime("%Y-%m-%d"), "label": label, "group": _py(key),
                "value": round(actual, 2), "expected": round(exp, 2),
                "change_pct": None if pct != pct else round(pct, 1),
                "score": round(float(zval), 2),
                "severity": "high" if abs(zval) >= 2 * threshold else "medium",
                "reason": reason,
            })
        series_for_chart.append((key, s, expected))

    items.sort(key=lambda r: abs(r["score"]), reverse=True)
    report = AnomalyReport(
        method=f"{freq}ly {agg} vs rolling median of neighbours",
        column=value_col, checked=checked, threshold=threshold,
        baseline={"freq": freq, "window": window,
                  "flag_rule": f"|residual robust z| ≥ {threshold}, or a ≥50% move with |z| ≥ 2"},
        items=items[:max_items], notes=notes, total_flagged=len(items),
    )
    if not items:
        report.notes.append("No period deviates strongly from its neighbours.")
    report.chart = _series_chart(series_for_chart, value_col, freq, group_by, items)
    return report


def _series_chart(series, value_col, freq, group_by, items) -> dict[str, Any] | None:
    if not series:
        return None
    if group_by:  # chart only groups that contain anomalies (or the top 4)
        flagged = {i["group"] for i in items}
        chosen = [s for s in series if _py(s[0]) in flagged] or series[:4]
        frame = pd.DataFrame({str(k): s for k, s, _ in chosen[:6]})
        ys = list(frame.columns)
    else:
        _, s, exp = series[0]
        frame = pd.DataFrame({value_col: s, "expected": exp.round(2)})
        ys = [value_col, "expected"]
    frame.index.name = "period"
    frame = frame.reset_index()
    frame["period"] = frame["period"].dt.strftime("%Y-%m-%d")
    data = [{k: (None if (isinstance(v, float) and not np.isfinite(v)) else
                 (round(v, 2) if isinstance(v, float) else v)) for k, v in r.items()}
            for r in frame.to_dict("records")]
    return {
        "type": "line", "title": f"{value_col} by {freq} — anomalies highlighted",
        "x": "period", "y": ys, "data": data, "x_label": freq, "y_label": value_col,
        "highlight": sorted({i["period"] for i in items}),
    }


def _period_code(freq: str) -> str:
    return {"day": "D", "week": "W", "month": "M", "quarter": "Q", "year": "Y"}.get(freq, "M")


def _period_label(ts: pd.Timestamp, freq: str) -> str:
    if freq == "quarter":
        return f"{ts.year}-Q{(ts.month - 1) // 3 + 1}"
    return ts.strftime(FREQ_LABEL.get(freq, "%Y-%m-%d"))


def _n(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if abs(f) >= 100 or f.is_integer():
        return f"{f:,.0f}"
    return f"{f:,.2f}"


def _py(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return None if not np.isfinite(v) else round(float(v), 4)
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    return v
