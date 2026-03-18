"""Incremental local mirror using DuckDB + Polars.

Pulls data via ``sf.bulk2.<SObject>.query_all()`` (constant-memory streaming)
into a local DuckDB database. Exposes Polars DataFrames for analytics.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from apexbridge import Salesforce
from apexbridge.format import format_soql

__all__ = ["LocalMirror"]


_SOBJECT_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,79}$")
_COLUMN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_LIMIT_USAGE_RE = re.compile(r"(?:^|[,\s])api-usage=(\d+)/(\d+)")
_OVERLAP = timedelta(minutes=2)
_DELETE_CHUNK_SIZE = 500
_ID_QUERY_CHUNK_SIZE = 1000


def _validate_sobject(name: str) -> None:
    if not isinstance(name, str) or not _SOBJECT_NAME.fullmatch(name):
        raise ValueError(f"Invalid SObject name: {name!r}")


def _validate_column(name: str) -> None:
    if not isinstance(name, str) or not _COLUMN_NAME.fullmatch(name):
        raise ValueError(f"Invalid column name: {name!r}")


def _parse_sf_timestamp(value: Any) -> datetime | None:
    """Parse an ISO-8601 / Salesforce timestamp into a UTC-aware datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    else:
        text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _to_utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _parse_limit_header(value: str) -> int | None:
    """Parse ``Sforce-Limit-Info`` (``api-usage=<used>/<total>``) into remaining calls."""
    if not value:
        return None
    match = _LIMIT_USAGE_RE.search(value)
    if match is None:
        return None
    used = int(match.group(1))
    total = int(match.group(2))
    return total - used


def _format_ts(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


class LocalMirror:
    """Incremental local mirror of Salesforce objects into DuckDB."""

    def __init__(self, db_path: str | Path = "apexbridge.duckdb") -> None:
        self.db_path = Path(db_path)
        self._conn: duckdb.DuckDBPyConnection | None = None

    @property
    def conn(self) -> duckdb.DuckDBPyConnection:
        if self._conn is None:
            self._conn = duckdb.connect(str(self.db_path))
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> LocalMirror:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def ensure_table(self, sobject: str, columns: list[str] | None = None) -> None:
        """Create table for SObject if not exists. Optionally specify columns."""
        _validate_sobject(sobject)
        if columns is None:
            self.conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {sobject} (
                    Id VARCHAR PRIMARY KEY,
                    _raw VARCHAR,
                    _synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        else:
            cleaned: list[str] = []
            for col in columns:
                _validate_column(col)
                if col not in {"_raw", "_synced_at"} and col not in cleaned:
                    cleaned.append(col)
            if "Id" not in cleaned:
                cleaned.insert(0, "Id")
            cols = ", ".join(f"{c} VARCHAR" for c in cleaned)
            self.conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {sobject} (
                    {cols},
                    _raw VARCHAR,
                    _synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (Id)
                )
                """
            )
        self.conn.execute(f"ALTER TABLE {sobject} ADD COLUMN IF NOT EXISTS _raw VARCHAR")

    def _upsert_csv_page(self, sobject: str, page: bytes | str) -> int:
        """Parse one CSV page and upsert its rows into ``sobject``, handling schema drift."""
        if not page or (isinstance(page, (str, bytes)) and not page.strip()):
            return 0
        source: io.StringIO | bytes = io.StringIO(page) if isinstance(page, str) else page
        df = pl.read_csv(source, infer_schema=False)
        if df.is_empty():
            return 0

        existing_columns = {row[0] for row in self.conn.execute(f"DESCRIBE {sobject}").fetchall()}
        cols: list[str] = []
        for col in df.columns:
            _validate_column(col)
            if col not in {"_synced_at", "_raw"}:
                cols.append(col)
                if col not in existing_columns:
                    self.conn.execute(
                        f"ALTER TABLE {sobject} ADD COLUMN IF NOT EXISTS {col} VARCHAR"
                    )
                    existing_columns.add(col)

        if not cols:
            return 0

        placeholders = ", ".join(["?"] * len(cols))
        rows = [
            (*(row[c] for c in cols), json.dumps(row, default=str))
            for row in df.iter_rows(named=True)
        ]
        self.conn.executemany(
            f"""
            INSERT OR REPLACE INTO {sobject} ({", ".join(cols)}, _raw, _synced_at)
            VALUES ({placeholders}, ?, CURRENT_TIMESTAMP)
            """,  # noqa: S608
            rows,
        )
        return len(df)

    def _ensure_api_usage(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS _api_usage (
                recorded_at TIMESTAMP,
                sobject VARCHAR,
                remaining BIGINT
            )
            """
        )

    def record_api_usage(self, remaining: int | None, sobject: str = "") -> None:
        """Record remaining daily API calls observed from ``Sforce-Limit-Info``."""
        if sobject:
            _validate_sobject(sobject)
        self._ensure_api_usage()
        if remaining is None:
            return
        self.conn.execute(
            """
            INSERT INTO _api_usage (recorded_at, sobject, remaining)
            VALUES (?, ?, ?)
            """,
            [_to_utc_naive(datetime.now(timezone.utc)), sobject, remaining],
        )

    def _record_limit_from_client(self, sf: Salesforce, sobject: str) -> None:
        headers = getattr(sf, "last_headers", {})
        limit_header = headers.get("Sforce-Limit-Info", "") if isinstance(headers, Mapping) else ""
        self.record_api_usage(_parse_limit_header(limit_header), sobject)

    def _ensure_sync_state(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS _sync_state (
                sobject VARCHAR PRIMARY KEY,
                watermark TIMESTAMP,
                last_run TIMESTAMP,
                rows_synced BIGINT
            )
            """
        )

    def sync_state(self, sobject: str) -> dict[str, Any] | None:
        """Return watermark metadata for ``sobject``, or ``None`` if never synced."""
        _validate_sobject(sobject)
        self._ensure_sync_state()
        rows = self.conn.execute(
            "SELECT watermark, last_run, rows_synced FROM _sync_state WHERE sobject = ?",
            [sobject],
        ).fetchall()
        if not rows:
            return None
        row = rows[0]
        return {
            "watermark": row[0],
            "last_run": row[1],
            "rows_synced": row[2],
        }

    def _write_sync_state(
        self, sobject: str, watermark: datetime, last_run: datetime, rows_synced: int
    ) -> None:
        self._ensure_sync_state()
        self.conn.execute(
            """
            INSERT OR REPLACE INTO _sync_state (sobject, watermark, last_run, rows_synced)
            VALUES (?, ?, ?, ?)
            """,
            [sobject, _to_utc_naive(watermark), _to_utc_naive(last_run), rows_synced],
        )

    def _delete_ids(self, sobject: str, ids: list[str]) -> None:
        for i in range(0, len(ids), _DELETE_CHUNK_SIZE):
            chunk = ids[i : i + _DELETE_CHUNK_SIZE]
            placeholders = ", ".join(["?"] * len(chunk))
            self.conn.execute(
                f"DELETE FROM {sobject} WHERE Id IN ({placeholders})",  # noqa: S608
                chunk,
            )

    def sync_object(
        self,
        sf: Salesforce,
        sobject: str,
        soql: str | None = None,
        batch_size: int = 50000,
        *,
        incremental: bool = False,
    ) -> int:
        """Sync records for an SObject via Bulk 2.0 query_all.

        When ``incremental=True`` and a prior watermark exists in ``_sync_state``,
        only records returned by ``updated()`` are fetched and records returned
        by ``deleted()`` are removed locally. Returns number of rows upserted.
        """
        _validate_sobject(sobject)
        if incremental and soql is not None:
            raise ValueError("incremental sync requires the generated full-field query; drop soql=")

        self._ensure_sync_state()
        state = self.sync_state(sobject) if incremental else None

        fields: list[str] | None = None
        if soql is None:
            desc = getattr(sf, sobject).describe()
            fields = [f["name"] for f in desc["fields"]]
            for field in fields:
                _validate_column(field)

        self.ensure_table(sobject, fields)
        bulk = getattr(sf.bulk2, sobject)
        end = datetime.now(timezone.utc)

        if incremental and state is not None:
            if fields is None:
                raise RuntimeError("fields must be resolved for incremental sync")
            watermark = state["watermark"]
            if watermark.tzinfo is None:
                watermark = watermark.replace(tzinfo=timezone.utc)
            start = watermark - _OVERLAP

            sobject_api = getattr(sf, sobject)
            updated = sobject_api.updated(start, end)
            ids = list(updated.get("ids") or [])

            deleted = sobject_api.deleted(start, end)
            deleted_entries = deleted.get("deletedRecords") or deleted.get("deleted") or []
            deleted_ids = [
                item["id"] if isinstance(item, dict) else str(item) for item in deleted_entries
            ]
            if deleted_ids:
                self._delete_ids(sobject, deleted_ids)

            total = 0
            field_list = ", ".join(fields)
            for i in range(0, len(ids), _ID_QUERY_CHUNK_SIZE):
                chunk = ids[i : i + _ID_QUERY_CHUNK_SIZE]
                chunk_soql = format_soql(
                    f"SELECT {field_list} FROM {sobject} WHERE Id IN {{ids}}",  # noqa: S608
                    ids=chunk,
                )
                for page in bulk.query_all(chunk_soql, max_records=batch_size):
                    total += self._upsert_csv_page(sobject, page)
                    self._record_limit_from_client(sf, sobject)

            if not ids:
                self._record_limit_from_client(sf, sobject)

            new_watermark = _parse_sf_timestamp(updated.get("latestDateCovered")) or end
            self._write_sync_state(sobject, new_watermark, end, total)
            return total

        custom_soql = soql is not None
        if soql is None:
            if fields is None:
                raise RuntimeError("fields must be resolved when soql is omitted")
            soql = f"SELECT {', '.join(fields)} FROM {sobject}"  # noqa: S608

        total = 0
        for page in bulk.query_all(soql, max_records=batch_size):
            total += self._upsert_csv_page(sobject, page)
            self._record_limit_from_client(sf, sobject)

        if not custom_soql:
            self._write_sync_state(sobject, end, end, total)

        return total

    def query(self, sql: str, params: list[Any] | None = None) -> pl.DataFrame:
        """Run arbitrary SQL and return Polars DataFrame."""
        relation = self.conn.sql(sql, params=params) if params else self.conn.sql(sql)
        return pl.from_arrow(relation.to_arrow_table())  # type: ignore[return-value]

    def get_table(self, sobject: str) -> pl.DataFrame:
        """Return entire table as Polars DataFrame."""
        _validate_sobject(sobject)
        return self.query(f"SELECT * FROM {sobject}")  # noqa: S608

    def list_tables(self) -> list[str]:
        """List all mirrored SObject tables."""
        result = self.conn.execute("SHOW TABLES").fetchall()
        return [r[0] for r in result if not r[0].startswith("_")]

    def last_synced(self, sobject: str) -> str | None:
        """Get last sync timestamp for an SObject."""
        _validate_sobject(sobject)
        rows = self.conn.execute(f"SELECT MAX(_synced_at) FROM {sobject}").fetchall()  # noqa: S608
        return rows[0][0] if rows and rows[0][0] else None

    def status(self) -> dict[str, Any]:
        """Return mirrored table row counts/watermarks and latest API limit info."""
        self._ensure_sync_state()
        self._ensure_api_usage()

        watermarks = {
            row[0]: _format_ts(row[1])
            for row in self.conn.execute("SELECT sobject, watermark FROM _sync_state").fetchall()
        }

        tables: dict[str, dict[str, Any]] = {}
        for table in self.list_tables():
            _validate_sobject(table)
            col_names = {row[0] for row in self.conn.execute(f"DESCRIBE {table}").fetchall()}
            if "_synced_at" in col_names:
                counts = self.conn.execute(
                    f"SELECT COUNT(*), MAX(_synced_at) FROM {table}"  # noqa: S608
                ).fetchall()
                row_count = int(counts[0][0]) if counts else 0
                last_synced = _format_ts(counts[0][1]) if counts else None
            else:
                counts = self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchall()  # noqa: S608
                row_count = int(counts[0][0]) if counts else 0
                last_synced = None
            tables[table] = {
                "rows": row_count,
                "last_synced": last_synced,
                "watermark": watermarks.get(table),
            }

        api_rows = self.conn.execute(
            "SELECT remaining, recorded_at FROM _api_usage ORDER BY recorded_at DESC LIMIT 1"
        ).fetchall()
        if api_rows:
            api_info: dict[str, Any] = {
                "remaining": int(api_rows[0][0]) if api_rows[0][0] is not None else None,
                "recorded_at": _format_ts(api_rows[0][1]),
            }
        else:
            api_info = {"remaining": None, "recorded_at": None}

        return {"tables": tables, "api": api_info}
