"""Read-only SQL validation. See docs/adr/0002-sql-only-execution.md."""

from __future__ import annotations

import re

import duckdb

from app.errors import QueryError

# Table functions / keywords that read files, touch the network or change state.
# The session connection also runs with enable_external_access=false, so this list
# is defence in depth and gives the model a clear error message.
# Non-SELECT statements (ATTACH, COPY, SET, INSTALL ...) are already rejected by type.
_BLOCKED = re.compile(
    r"\b(read_\w+|\w+_scan|glob|query_table|query|getenv|duckdb_secrets|duckdb_settings)\s*\(",
    re.IGNORECASE,
)
_STRINGS = re.compile(r"'(?:[^']|'')*'")


def validate_select(sql: str) -> str:
    """Return the cleaned single SELECT statement, or raise QueryError."""
    if not sql or not sql.strip():
        raise QueryError("Empty SQL.")
    cleaned = sql.strip().rstrip(";").strip()
    try:
        statements = duckdb.extract_statements(cleaned)
    except duckdb.Error as exc:
        raise QueryError(f"SQL syntax error: {exc}") from exc
    if len(statements) != 1:
        raise QueryError("Only one SQL statement is allowed per query.")
    if statements[0].type != duckdb.StatementType.SELECT:
        raise QueryError(
            f"Only read-only SELECT queries are allowed (got {statements[0].type.name})."
        )
    # Check keywords outside string literals so WHERE name = 'load' still works.
    match = _BLOCKED.search(_STRINGS.sub("''", cleaned))
    if match:
        raise QueryError(f"'{match.group(0)}' is not allowed in analysis queries.")
    return cleaned


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
