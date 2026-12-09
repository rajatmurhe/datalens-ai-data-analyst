"""Per-user analysis sessions: a private DuckDB connection, loaded tables, history, cache."""

from __future__ import annotations

import contextlib
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

import duckdb
import pandas as pd

from app.config import Settings
from app.core.sql_guard import quote_ident, validate_select
from app.errors import NotFound, QueryError


@dataclass
class ColumnInfo:
    name: str
    dtype: str
    kind: str  # numeric | temporal | categorical | text | boolean
    nulls: int
    distinct: int
    samples: list[Any]
    min: Any = None
    max: Any = None


@dataclass
class TableInfo:
    name: str
    source_file: str
    rows: int
    columns: list[ColumnInfo]
    quality: dict[str, Any]

    def column(self, name: str) -> ColumnInfo | None:
        return next((c for c in self.columns if c.name.lower() == name.lower()), None)

    def schema_text(self) -> str:
        lines = [f"TABLE {self.name}  ({self.rows:,} rows, from {self.source_file})"]
        for c in self.columns:
            extra = ""
            if c.kind in ("numeric", "temporal") and c.min is not None:
                extra = f" range=[{c.min} .. {c.max}]"
            elif c.kind in ("categorical", "boolean"):
                extra = f" values e.g. {', '.join(map(str, c.samples[:6]))}"
            null_note = f" nulls={c.nulls}" if c.nulls else ""
            lines.append(
                f"  - {c.name}: {c.dtype} [{c.kind}] distinct={c.distinct}{null_note}{extra}"
            )
        return "\n".join(lines)


@dataclass
class QueryResult:
    sql: str
    columns: list[str]
    rows: list[list[Any]]
    total_rows: int
    truncated: bool
    elapsed_ms: int
    cached: bool = False

    def to_frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=self.columns)


@dataclass
class Turn:
    id: str
    question: str
    answer: str = ""
    mode: str = "offline"
    steps: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)  # sql, table, chart, anomalies
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    created_at: float = field(default_factory=time.time)
    error: str | None = None


class Session:
    def __init__(self, settings: Settings):
        self.id = uuid.uuid4().hex
        self.settings = settings
        self.created_at = time.time()
        self.last_seen = self.created_at
        self.conn = duckdb.connect(":memory:")
        self.conn.execute("SET enable_external_access = false")
        self.conn.execute(f"SET memory_limit = '{settings.duckdb_memory_limit}'")
        self.conn.execute(f"SET threads = {settings.duckdb_threads}")
        self.conn.execute("SET lock_configuration = true")
        self.tables: dict[str, TableInfo] = {}
        self.messages: list[dict[str, Any]] = []  # LLM history (append-only)
        self.turns: list[Turn] = []
        self.offline_context: dict[str, Any] = {}  # last intent, for offline follow-ups
        self.lock = threading.RLock()  # short critical sections (queries, table changes)
        self.turn_lock = threading.Lock()  # one question at a time
        self._cache: OrderedDict[str, QueryResult] = OrderedDict()
        self.cache_hits = 0

    # ---------- tables ----------
    def add_table(self, name: str, df: pd.DataFrame, info: TableInfo) -> None:
        with self.lock:
            tmp = f"__ingest_{uuid.uuid4().hex[:8]}"
            self.conn.register(tmp, df)
            try:
                self.conn.execute(
                    f"CREATE OR REPLACE TABLE {quote_ident(name)} AS SELECT * FROM {tmp}"
                )
            finally:
                self.conn.unregister(tmp)
            self.tables[name] = info
            self._cache.clear()

    def drop_table(self, name: str) -> None:
        with self.lock:
            if name not in self.tables:
                raise NotFound(f"Table '{name}' does not exist in this session.")
            self.conn.execute(f"DROP TABLE IF EXISTS {quote_ident(name)}")
            del self.tables[name]
            self._cache.clear()

    def table(self, name: str) -> TableInfo:
        info = self.tables.get(name) or next(
            (t for t in self.tables.values() if t.name.lower() == name.lower()), None
        )
        if not info:
            known = ", ".join(self.tables) or "none"
            raise QueryError(f"Unknown table '{name}'. Available tables: {known}.")
        return info

    def schema_text(self) -> str:
        if not self.tables:
            return "(no tables loaded yet)"
        return "\n\n".join(t.schema_text() for t in self.tables.values())

    # ---------- queries ----------
    def _execute(self, sql: str, limit: int | None, consume):
        """Run validated SQL with a wall-clock timeout covering execution and fetching.
        Caller must hold self.lock."""
        wrapped = f"SELECT * FROM ({sql}) AS __q" + (f" LIMIT {limit}" if limit else "")
        timer = threading.Timer(self.settings.sql_timeout_s, self.conn.interrupt)
        timer.start()
        try:
            return consume(self.conn.execute(wrapped))
        except duckdb.InterruptException as exc:
            raise QueryError(f"Query exceeded the {self.settings.sql_timeout_s:.0f}s time limit.") from exc
        except duckdb.Error as exc:
            raise QueryError(_clean_duckdb_error(exc)) from exc
        finally:
            timer.cancel()

    def query(self, sql: str, *, limit: int | None = None) -> QueryResult:
        """Validate and run a read-only query with a row cap, timeout and LRU cache."""
        sql = validate_select(sql)
        limit = limit or self.settings.sql_row_limit
        key = f"{limit}::{sql}"  # exact text: literals are case-sensitive
        with self.lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                self.cache_hits += 1
                hit = self._cache[key]
                return QueryResult(**{**hit.__dict__, "cached": True})
            start = time.perf_counter()
            cols, raw = self._execute(sql, limit + 1, lambda c: ([d[0] for d in c.description], c.fetchall()))
            elapsed = int((time.perf_counter() - start) * 1000)
            truncated = len(raw) > limit
            rows = [[_jsonable(v) for v in r] for r in raw[:limit]]
            result = QueryResult(sql, cols, rows, len(rows), truncated, elapsed)
            self._cache[key] = result
            if len(self._cache) > 256:
                self._cache.popitem(last=False)
            return result

    def frame(self, sql: str, *, limit: int | None = None) -> pd.DataFrame:
        """Run a validated query and return a DataFrame (used by analysis tools).

        No row cap by default: uploads are bounded by max_upload_mb, and analyses such as
        anomaly detection must see every row."""
        sql = validate_select(sql)
        with self.lock:
            return self._execute(sql, limit, lambda c: c.df())

    def close(self) -> None:
        with contextlib.suppress(Exception):  # closing is best effort
            self.conn.close()


def _clean_duckdb_error(exc: Exception) -> str:
    msg = str(exc).replace("__q", "query").split("\n\nLINE")[0]
    # DuckDB sometimes suggests internal catalog tables; those hints only confuse.
    msg = "\n".join(line for line in msg.splitlines() if "pg_" not in line and "duckdb_" not in line)
    return msg[:600]


def _jsonable(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return round(v, 6)
    if isinstance(v, (int, str, bool)):
        return v
    if hasattr(v, "isoformat"):
        return v.isoformat()
    try:  # Decimal, numpy scalars
        f = float(v)
        return int(f) if f.is_integer() and "." not in str(v) else round(f, 6)
    except (TypeError, ValueError):
        return str(v)


class SessionStore:
    """In-memory sessions with idle TTL and an LRU cap."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._sessions: OrderedDict[str, Session] = OrderedDict()
        self._lock = threading.Lock()

    def create(self) -> Session:
        with self._lock:
            self._expire()
            while len(self._sessions) >= self.settings.max_sessions:  # LRU cap, only on create
                _, old = self._sessions.popitem(last=False)
                old.close()
            s = Session(self.settings)
            self._sessions[s.id] = s
            return s

    def get(self, session_id: str) -> Session:
        with self._lock:
            s = self._sessions.get(session_id)
            if s and s.last_seen < self._cutoff():
                self._sessions.pop(session_id).close()
                s = None
            if not s:
                raise NotFound("Session not found or expired. Start a new session.")
            s.last_seen = time.time()
            self._sessions.move_to_end(session_id)
            return s

    def __len__(self) -> int:
        return len(self._sessions)

    def _cutoff(self) -> float:
        return time.time() - self.settings.session_ttl_minutes * 60

    def _expire(self) -> None:
        cutoff = self._cutoff()
        for sid in [sid for sid, s in self._sessions.items() if s.last_seen < cutoff]:
            self._sessions.pop(sid).close()
