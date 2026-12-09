"""CSV ingestion: validate, sniff, type-infer, profile and register as a DuckDB table."""

from __future__ import annotations

import logging
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from app.core.quality import quality_report
from app.core.session import ColumnInfo, Session, TableInfo
from app.errors import ValidationFailed

log = logging.getLogger(__name__)

_ENCODINGS = ("utf-8", "utf-8-sig", "cp1252", "latin-1")


@dataclass
class IngestResult:
    filename: str
    ok: bool
    table: str | None = None
    rows: int = 0
    columns: int = 0
    error: str | None = None
    warnings: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


def table_name_for(filename: str, existing: set[str]) -> str:
    stem = Path(filename).stem.lower()
    name = re.sub(r"[^a-z0-9_]+", "_", stem).strip("_") or "table"
    if name[0].isdigit():
        name = f"t_{name}"
    name = name[:48]
    base, i = name, 2
    while name in existing:
        name = f"{base}_{i}"
        i += 1
    return name


def _decode(raw: bytes) -> str:
    for enc in _ENCODINGS:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValidationFailed("File is not valid text in a supported encoding (UTF-8, Windows-1252).")


def _read_csv(text: str) -> pd.DataFrame:
    """Parse with DuckDB's sniffer (delimiter, quoting, types, dates).

    Uses a throwaway connection and a private temp file that is deleted immediately; the
    session connection itself never gets file-system access.
    """
    conn = duckdb.connect(":memory:")
    with tempfile.TemporaryDirectory(prefix="datalens_") as tmp:
        path = Path(tmp) / "upload.csv"
        path.write_text(text, encoding="utf-8")
        try:
            return conn.read_csv(str(path), header=True, sample_size=20_000).df()
        except duckdb.Error as exc:
            first = str(exc).splitlines()[0][:300]
            raise ValidationFailed(f"Could not parse CSV: {first}") from exc
        finally:
            conn.close()


def _clean_columns(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    warnings: list[str] = []
    used: set[str] = set()
    new_cols = []
    for i, col in enumerate(df.columns):
        name = re.sub(r"\s+", "_", str(col).strip()).strip("_") or f"column_{i + 1}"
        name = re.sub(r"[^\w]", "_", name).lower()
        base, n = name, 2
        while name in used:  # keep suffixing until unique (x, x_2, X -> x, x_2, x_3)
            name = f"{base}_{n}"
            n += 1
        used.add(name)
        if name != str(col):
            warnings.append(f"Column '{col}' renamed to '{name}'.")
        new_cols.append(name)
    df.columns = new_cols
    return df, warnings


def _kind(series: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(series):
        return "boolean"
    if pd.api.types.is_datetime64_any_dtype(series):
        return "temporal"
    if pd.api.types.is_numeric_dtype(series):
        return "numeric"
    non_null = series.dropna()
    if non_null.empty:
        return "text"
    sample = non_null.astype(str).head(200)
    if len(sample) and sample.map(lambda v: hasattr(v, "isoformat")).all():
        return "temporal"
    distinct = non_null.nunique()
    if distinct <= max(50, int(len(non_null) * 0.05)):
        return "categorical"
    return "text"


def _profile_columns(df: pd.DataFrame) -> list[ColumnInfo]:
    cols = []
    for name in df.columns:
        s = df[name]
        kind = _kind(s)
        non_null = s.dropna()
        info = ColumnInfo(
            name=name,
            dtype=str(s.dtype),
            kind=kind,
            nulls=int(s.isna().sum()),
            distinct=int(non_null.nunique()),
            samples=[],
        )
        if kind in ("categorical", "boolean", "text"):
            info.samples = [str(v) for v in non_null.value_counts().head(8).index]
        else:
            info.samples = [str(v) for v in non_null.head(3)]
        if kind == "numeric" and not non_null.empty:
            info.min, info.max = _num(non_null.min()), _num(non_null.max())
        elif kind == "temporal" and not non_null.empty:
            ts = pd.to_datetime(non_null, errors="coerce").dropna()
            fmt = "%Y-%m-%d" if (ts.dt.normalize() == ts).all() else "%Y-%m-%d %H:%M"
            if not ts.empty:
                info.min, info.max = ts.min().strftime(fmt), ts.max().strftime(fmt)
                info.samples = [t.strftime(fmt) for t in ts.head(3)]
        cols.append(info)
    return cols


def _num(v: Any) -> Any:
    f = float(v)
    return int(f) if f.is_integer() else round(f, 4)


def ingest_csv(session: Session, filename: str, raw: bytes) -> IngestResult:
    """Validate and load one CSV into the session. Never raises for bad user files."""
    settings = session.settings
    try:
        if not filename.lower().endswith((".csv", ".tsv", ".txt")):
            raise ValidationFailed("Only .csv files are supported.")
        if len(raw) == 0:
            raise ValidationFailed("File is empty.")
        if len(raw) > settings.max_upload_mb * 1024 * 1024:
            raise ValidationFailed(f"File is larger than {settings.max_upload_mb} MB.")
        if b"\x00" in raw[:4096]:
            raise ValidationFailed("File looks binary, not CSV.")
        if len(session.tables) >= settings.max_tables_per_session:
            raise ValidationFailed(
                f"Session already has {settings.max_tables_per_session} tables; remove one first."
            )

        df = _read_csv(_decode(raw))
        if df.shape[1] < 1 or df.empty:
            raise ValidationFailed("CSV has a header but no data rows.")
        if df.shape[1] == 1 and "," not in raw[:2048].decode("utf-8", "ignore"):
            warnings_hint = "Only one column was detected; check the delimiter."
        else:
            warnings_hint = None
        df, warnings = _clean_columns(df)
        if warnings_hint:
            warnings.append(warnings_hint)

        name = table_name_for(filename, set(session.tables))
        columns = _profile_columns(df)
        info = TableInfo(
            name=name,
            source_file=Path(filename).name,
            rows=len(df),
            columns=columns,
            quality=quality_report(df, columns),
        )
        session.add_table(name, df, info)
        log.info("csv_ingested", extra={"table": name, "rows": len(df), "cols": df.shape[1]})
        return IngestResult(filename, True, name, len(df), df.shape[1], warnings=warnings or None)
    except ValidationFailed as exc:
        return IngestResult(filename, False, error=exc.message)
    except Exception as exc:  # noqa: BLE001 - report per-file, keep the batch going
        log.exception("csv_ingest_failed", extra={"file": filename})
        return IngestResult(filename, False, error=f"Unexpected error while reading file: {exc}")
