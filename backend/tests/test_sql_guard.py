import duckdb
import pytest

from app.core.sql_guard import validate_select
from app.errors import QueryError


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select region, sum(revenue) from sales_orders group by 1;",
    "WITH a AS (SELECT 1 AS x) SELECT * FROM a",
    "SELECT * FROM t WHERE note = 'please load the truck'",  # keyword inside a string is fine
    "(SELECT 1) UNION ALL (SELECT 2)",
])
def test_allows_read_only_selects(sql):
    assert validate_select(sql)


@pytest.mark.parametrize("sql,reason", [
    ("", "Empty"),
    ("DELETE FROM sales_orders", "DELETE"),
    ("DROP TABLE sales_orders", "DROP"),
    ("INSERT INTO t VALUES (1)", "INSERT"),
    ("SELECT 1; SELECT 2", "one SQL statement"),
    ("SELECT * FROM read_csv('/etc/passwd')", "not allowed"),
    ("SELECT * FROM read_parquet('s3://bucket/x')", "not allowed"),
    ("ATTACH 'x.db'", "SELECT"),
    ("PRAGMA version", "PRAGMA"),
    ("COPY t TO 'out.csv'", "SELECT"),
    ("SELECT getenv('HOME')", "not allowed"),
])
def test_rejects_unsafe_sql(sql, reason):
    with pytest.raises(QueryError, match=reason):
        validate_select(sql)


def test_session_cannot_read_files_even_if_guard_bypassed(session):
    # Defence in depth: external access is disabled on the connection itself.
    with pytest.raises(duckdb.PermissionException):
        session.conn.execute("SELECT * FROM read_csv('/etc/hosts')").fetchall()
