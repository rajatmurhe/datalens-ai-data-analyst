"""Small, dependency-free forecasting: Holt-Winters (additive) with a grid-searched fit.

Deliberately simple and honest: the result includes an 80% interval and a backtest error
on the last few periods so the answer can say how far to trust it.
"""

from __future__ import annotations

from itertools import product
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.anomaly import FREQ_ALIAS, _period_code, _period_label, robust_z

SEASON = {"month": 12, "quarter": 4, "week": 52, "day": 7}


def _holt_winters(y: np.ndarray, alpha: float, beta: float, gamma: float, m: int | None,
                  horizon: int) -> tuple[np.ndarray, np.ndarray]:
    n = len(y)
    if m and n >= 2 * m:
        level = y[:m].mean()
        trend = (y[m:2 * m].mean() - y[:m].mean()) / m
        season = list(y[:m] - level)
    else:
        m, level, trend, season = None, y[0], (y[min(3, n - 1)] - y[0]) / max(min(3, n - 1), 1), []
    fitted = np.zeros(n)
    for t in range(n):
        s = season[t % m] if m else 0.0
        fitted[t] = level + trend + s
        prev_level = level
        level = alpha * (y[t] - s) + (1 - alpha) * (level + trend)
        trend = beta * (level - prev_level) + (1 - beta) * trend
        if m:
            season[t % m] = gamma * (y[t] - level) + (1 - gamma) * s
    fc = np.array([level + (h + 1) * trend + (season[(n + h) % m] if m else 0.0)
                   for h in range(horizon)])
    return fitted, fc


def _fit(y: np.ndarray, m: int | None, horizon: int):
    best = None
    grid = [0.1, 0.3, 0.5, 0.8]
    for a, b, g in product(grid, [0.05, 0.1, 0.3], [0.1, 0.3] if m else [0.0]):
        fitted, fc = _holt_winters(y, a, b, g, m, horizon)
        sse = float(np.sum((y[1:] - fitted[1:]) ** 2))
        if best is None or sse < best[0]:
            best = (sse, (a, b, g), fitted, fc)
    return best


def forecast_series(df: pd.DataFrame, date_col: str, value_col: str, *, freq: str = "month",
                    periods: int = 3, agg: str = "sum") -> dict[str, Any]:
    periods = max(1, min(int(periods), 24))
    d = df[[date_col, value_col]].copy()
    d[date_col] = pd.to_datetime(d[date_col], errors="coerce")
    d[value_col] = pd.to_numeric(d[value_col], errors="coerce")
    d = d.dropna()
    s = d.set_index(date_col)[value_col].resample(FREQ_ALIAS.get(freq, "MS")).agg(agg).fillna(0)

    notes = []
    last = d[date_col].max()
    period_end = pd.Timestamp(last).to_period(_period_code(freq)).end_time.normalize()
    if freq != "day" and last.normalize() < period_end - pd.Timedelta(days=1):
        s = s.iloc[:-1]
        notes.append("The last, incomplete period was excluded from training.")
    if len(s) < 6:
        raise ValueError(f"Need at least 6 {freq}s of history to forecast; found {len(s)}.")

    raw = s.copy()
    # Dampen extreme one-off periods (e.g. a fat-finger order) so they don't distort the
    # fitted trend/seasonality: replace them with the median of their neighbours.
    neigh = pd.concat([s.shift(i) for i in (1, 2, 3, -1, -2, -3)], axis=1).median(axis=1)
    z, _, _ = robust_z((s - neigh).dropna())
    extreme = z[z.abs() > 4].index
    if len(extreme):
        s = s.copy()
        s[extreme] = neigh[extreme]
        notes.append(f"{len(extreme)} extreme period(s) ({', '.join(_period_label(t, freq) for t in extreme)}) "
                     "were replaced by their neighbours' median before fitting.")

    y = s.to_numpy(dtype=float)
    m = SEASON.get(freq)
    m = m if m and len(y) >= 2 * m else None
    _, params, fitted, fc = _fit(y, m, periods)
    resid = y[1:] - fitted[1:]
    # Robust spread of residuals (MAD) so a single outlier period doesn't blow up the band.
    sigma = float(np.median(np.abs(resid - np.median(resid))) * 1.4826) if len(resid) > 2 else 0.0
    non_negative = bool((y >= 0).all())
    level = float(np.mean(np.abs(y[-6:]))) if len(y) else 0.0

    # Backtest: hold out the last k points, refit, measure error.
    k = min(3, len(y) // 4)
    mape = None
    if k >= 1 and len(y) - k >= 6:
        _, _, _, bt = _fit(y[:-k], m if m and len(y) - k >= 2 * m else None, k)
        actual = y[-k:]
        mask = actual != 0
        if mask.any():
            mape = float(np.mean(np.abs((actual[mask] - bt[mask]) / actual[mask])) * 100)

    if mape is not None:  # the band should be at least as wide as the backtest error
        sigma = max(sigma, mape / 100 * level / 1.2816)
    future_idx = pd.date_range(s.index[-1], periods=periods + 1, freq=FREQ_ALIAS.get(freq, "MS"))[1:]
    rows = []
    for i, (ts, v) in enumerate(zip(future_idx, fc, strict=False)):
        band = 1.2816 * sigma * np.sqrt(i + 1)
        v = max(v, 0.0) if non_negative else v
        low = max(v - band, 0.0) if non_negative else v - band
        rows.append({"period": ts.strftime("%Y-%m-%d"), "label": _period_label(ts, freq),
                     "forecast": round(float(v), 2), "low_80": round(float(low), 2),
                     "high_80": round(float(v + band), 2)})

    history = [{"period": ts.strftime("%Y-%m-%d"), "actual": round(float(v), 2)} for ts, v in raw.items()]
    chart_data = history + [{"period": r["period"], "forecast": r["forecast"],
                             "low_80": r["low_80"], "high_80": r["high_80"]} for r in rows]
    if history:  # connect the lines visually
        chart_data[len(history) - 1]["forecast"] = history[-1]["actual"]

    if mape is not None and mape > 25:
        notes.append(f"Backtest error is high ({mape:.0f}% MAPE): treat this as a rough direction, "
                     "not a precise number. Outlier periods in the history reduce accuracy.")
    model = "Holt-Winters additive (trend + seasonality)" if m else "Holt linear trend"
    if not m:
        notes.append("Less than two full seasonal cycles of data, so seasonality was not modelled.")
    return {
        "model": model,
        "params": {"alpha": params[0], "beta": params[1], "gamma": params[2], "season_length": m},
        "freq": freq,
        "history_periods": len(y),
        "forecast": rows,
        "backtest_mape_pct": None if mape is None else round(mape, 1),
        "notes": notes,
        "chart": {
            "type": "line", "title": f"{value_col}: {periods}-{freq} forecast",
            "x": "period", "y": ["actual", "forecast", "low_80", "high_80"],
            "data": chart_data, "x_label": freq, "y_label": value_col,
        },
    }
