"""Analysis checks against the ground truth injected by scripts/generate_samples.py."""

import json

import numpy as np
import pandas as pd
import pytest

from app.agent.tools import execute_tool
from app.analysis.anomaly import detect_row_anomalies, detect_series_anomalies, robust_z
from app.analysis.charts import build_chart
from app.analysis.forecast import forecast_series
from app.errors import QueryError

INJECTED_ORDERS = {"O100777", "O104321", "O104888", "O103000"}  # quantity x100 / price x100
REFUNDS = {"O102500", "O101750"}


def test_robust_z_resists_masking():
    values = pd.Series([10.0] * 50 + [11.0] * 50 + [1000.0])
    z, med, _ = robust_z(values)
    assert z.iloc[-1] > 100  # a plain z-score would be ~10 because the outlier inflates std
    assert med == 11.0


def test_row_anomalies_recover_injected_errors(session):
    out = execute_tool(session, "detect_anomalies",
                       {"table": "sales_orders", "column": "revenue", "mode": "rows"})
    assert not out.is_error
    rep = json.loads(out.content)
    top_ids = {i["order_id"] for i in rep["items"][:4]}
    assert top_ids == INJECTED_ORDERS
    reasons = " ".join(i["reason"] for i in rep["items"][:4])
    assert "quantity" in reasons and "unit_price" in reasons  # explanations name the driver


def test_refunds_flagged_as_negative(session):
    df = session.frame("SELECT * FROM sales_orders")
    rep = detect_row_anomalies(df, "revenue", id_column="order_id", max_items=500)
    neg = {i["id"] for i in rep.items if i["value"] < 0}
    assert neg >= REFUNDS
    assert all("refund" in i["reason"] for i in rep.items if i["value"] < 0)


def test_series_anomalies_find_west_outage(session):
    df = session.frame("SELECT * FROM sales_orders")
    rep = detect_series_anomalies(df, "order_date", "revenue", group_by="region")
    hits = {(i["group"], i["label"]) for i in rep.items}
    assert ("West", "Jul 2024") in hits
    west = next(i for i in rep.items if i["group"] == "West" and i["label"] == "Jul 2024")
    assert west["change_pct"] < -50 and "drop" in west["reason"]


def test_grouped_anomalies_find_card_fraud(session):
    df = session.frame("SELECT * FROM card_transactions")
    rep = detect_row_anomalies(df, "amount", group_by="merchant_category", id_column="txn_id")
    assert {"T80000", "T80001", "T80002"} <= {i["id"] for i in rep.items[:3]}


def test_forecast_reports_interval_and_backtest(session):
    df = session.frame("SELECT order_date, revenue FROM sales_orders")
    res = forecast_series(df, "order_date", "revenue", periods=3)
    assert len(res["forecast"]) == 3
    for row in res["forecast"]:
        assert row["low_80"] <= row["forecast"] <= row["high_80"]
        assert row["low_80"] >= 0
    assert res["backtest_mape_pct"] is not None and res["backtest_mape_pct"] < 30
    assert any("extreme period" in n for n in res["notes"])


def test_forecast_needs_history():
    df = pd.DataFrame({"d": pd.date_range("2024-01-01", periods=3, freq="MS"), "v": [1, 2, 3]})
    with pytest.raises(ValueError, match="at least 6"):
        forecast_series(df, "d", "v")


def test_chart_spec_validation():
    df = pd.DataFrame({"k": list("abcdefghij"), "v": np.arange(10)})
    pie = build_chart(df, "pie", "k", ["v"])
    assert len(pie["data"]) == 8 and pie["data"][-1]["k"] == "Other"
    with pytest.raises(QueryError, match="not in the query result"):
        build_chart(df, "bar", "missing", ["v"])
    with pytest.raises(QueryError, match="Unknown chart type"):
        build_chart(df, "radar", "k", ["v"])
    hist = build_chart(df, "histogram", "v")
    assert hist["type"] == "bar" and sum(d["count"] for d in hist["data"]) == 10


def test_tool_errors_are_returned_not_raised(session):
    out = execute_tool(session, "run_sql", {"sql": "SELECT nope FROM sales_orders", "purpose": "x"})
    assert out.is_error and "nope" in out.content
    out = execute_tool(session, "detect_anomalies", {"table": "sales_orders", "column": "revnue",
                                                     "mode": "rows"})
    assert out.is_error and "Did you mean: revenue" in out.content
    out = execute_tool(session, "create_chart", {"sql": "SELECT 1 AS a", "chart_type": "bar"})
    assert out.is_error and "Invalid input" in out.content
    assert execute_tool(session, "no_such_tool", {}).is_error


def test_find_values_fuzzy(session):
    out = execute_tool(session, "find_values", {"query": "gringots"})
    assert "Gringotts" in out.content


def test_query_cache_hits(session):
    sql = "SELECT region, SUM(revenue) FROM sales_orders GROUP BY 1"
    first = session.query(sql)
    second = session.query("  " + sql + " ;")
    assert not first.cached and second.cached and second.rows == first.rows
