"""The assignment's example questions, answered by the offline planner."""

import pytest

from app.agent.offline import classify
from app.agent.runner import run_turn


def ask(session, settings, q):
    events = list(run_turn(session, q, settings))
    done = events[-1]
    assert done.type == "done", events
    return done.data, events


@pytest.mark.parametrize("q,intent", [
    ("Which region generated the highest revenue?", "rank"),
    ("Show monthly sales trends.", "trend"),
    ("Which products are underperforming?", "underperform"),
    ("What are the top five customers?", "rank"),
    ("Generate SQL for this analysis.", "sql"),
    ("Detect anomalies in the dataset.", "anomalies"),
    ("Forecast revenue for next quarter", "forecast"),
    ("Give me a summary of this data", "summary"),
])
def test_classify(q, intent):
    assert classify(q) == intent


def test_highest_revenue_region(session, settings):
    data, events = ask(session, settings, "Which region generated the highest revenue?")
    truth = session.query("SELECT region FROM sales_orders GROUP BY 1 ORDER BY SUM(revenue) DESC LIMIT 1").rows[0][0]
    assert f"**{truth}**" in data["answer"]
    types = [e.type for e in events]
    assert "sql" in types and "chart" in types
    assert "How I got this" in data["answer"]
    assert len(data["followups"]) == 3


def test_top_five_customers(session, settings):
    data, events = ask(session, settings, "What are the top five customers?")
    table = next(e for e in events if e.type == "table")
    assert len(table.data["rows"]) == 5
    assert table.data["columns"][0] == "customer_name"


def test_monthly_trend_is_a_line_chart(session, settings):
    _, events = ask(session, settings, "Show monthly sales trends.")
    chart = next(e for e in events if e.type == "chart")
    assert chart.data["type"] == "line" and len(chart.data["data"]) == 24


def test_underperforming_products_uses_growth(session, settings):
    data, events = ask(session, settings, "Which products are underperforming?")
    sql = next(e for e in events if e.type == "sql").data["sql"]
    assert "yoy_growth_pct" in sql
    assert "Card Reader X" in data["answer"] or "Scanner S1" in data["answer"]


def test_sql_follow_up_returns_previous_query(session, settings):
    ask(session, settings, "Which region generated the highest revenue?")
    data, _ = ask(session, settings, "Generate SQL for this analysis.")
    assert "```sql" in data["answer"] and "GROUP BY" in data["answer"]
    assert "```python" in data["answer"]  # pandas equivalent


def test_follow_up_keeps_context(session, settings):
    ask(session, settings, "revenue by customer segment")
    _, events = ask(session, settings, "what about as a pie chart")
    chart = next(e for e in events if e.type == "chart")
    assert chart.data["type"] == "pie" and chart.data["x"] == "segment"


def test_anomalies_answer_explains(session, settings):
    data, events = ask(session, settings, "Detect anomalies in the dataset.")
    assert any(e.type == "anomalies" for e in events)
    assert "O100777" in data["answer"] and "Likely cause" in data["answer"]


def test_multi_file_join(session, settings):
    _, events = ask(session, settings, "revenue by customer segment")
    sql = next(e for e in events if e.type == "sql").data["sql"]
    assert "JOIN" in sql and "customers" in sql


def test_conversation_is_recorded(session, settings):
    ask(session, settings, "Which region generated the highest revenue?")
    assert len(session.turns) == 1
    turn = session.turns[0]
    assert turn.mode == "offline" and turn.artifacts and turn.steps


def test_no_tables(settings):
    from app.core.session import Session

    data, _ = ask(Session(settings), settings, "anything")
    assert "Upload a CSV" in data["answer"]
