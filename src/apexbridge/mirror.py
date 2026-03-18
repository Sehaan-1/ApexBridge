"""Incremental local mirror using DuckDB + Polars.

Pulls data via ``sf.bulk2.<SObject>.query_all()`` (constant-memory streaming)
into a local DuckDB database. Exposes Polars DataFrames for analytics.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from apexbridge import Salesforce

__all__ = ["LocalMirror"]


_SOBJECT_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,79}$")
_COLUMN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


def _validate_sobject(name: str) -> None:
    if not isinstance(name, str) or not _SOBJECT_NAME.fullmatch(name):
        raise ValueError(f"Invalid SObject name: {name!r}")


def _validate_column(name: str) -> None:
    if not isinstance(name, str) or not _COLUMN_NAME.fullmatch(name):
        raise ValueError(f"Invalid column name: {name!r}")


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

    def sync_object(
        self,
        sf: Salesforce,
        sobject: str,
        soql: str | None = None,
        batch_size: int = 50000,
    ) -> int:
        """Sync all records for an SObject via Bulk 2.0 query_all.

        Returns number of rows upserted.
        """
        _validate_sobject(sobject)
        fields: list[str] | None = None
        if soql is None:
            desc = getattr(sf, sobject).describe()
            fields = [f["name"] for f in desc["fields"]]
            for field in fields:
                _validate_column(field)
            soql = f"SELECT {', '.join(fields)} FROM {sobject}"  # noqa: S608

        self.ensure_table(sobject, fields)

        bulk = getattr(sf.bulk2, sobject)
        total = 0

        for page in bulk.query_all(soql, max_records=batch_size):
            total += self._upsert_csv_page(sobject, page)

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
        return [r[0] for r in result]

    def last_synced(self, sobject: str) -> str | None:
        """Get last sync timestamp for an SObject."""
        _validate_sobject(sobject)
        result = self.conn.execute(f"SELECT MAX(_synced_at) FROM {sobject}").fetchone()  # noqa: S608
        return result[0] if result and result[0] else None
