"""Incremental local mirror using DuckDB + Polars.

Pulls data via ``sf.bulk2.<SObject>.query_all()`` (constant-memory streaming)
into a local DuckDB database. Exposes Polars DataFrames for analytics.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from apexbridge import Salesforce

__all__ = ["LocalMirror"]


_SOBJECT_NAME = r"^[A-Za-z][A-Za-z0-9_]{0,79}$"


def _validate_sobject(name: str) -> None:
    import re

    if not re.match(_SOBJECT_NAME, name):
        raise ValueError(f"Invalid SObject name: {name!r}")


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
            # Use a generic schema; will adapt on first sync
            self.conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {sobject} (
                    Id VARCHAR PRIMARY KEY,
                    _synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        else:
            cols = ", ".join(f"{c} VARCHAR" for c in columns)
            self.conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {sobject} (
                    {cols},
                    _synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (Id)
                )
                """
            )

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
        if soql is None:
            # Fetch all fields dynamically on first sync
            desc = getattr(sf, sobject).describe()
            fields = [f["name"] for f in desc["fields"]]
            soql = f"SELECT {', '.join(fields)} FROM {sobject}"  # noqa: S608

        self.ensure_table(sobject, fields if "fields" in locals() else None)

        bulk = getattr(sf.bulk2, sobject)
        total = 0

        for page in bulk.query_all(soql, max_records=batch_size):
            df = pl.read_csv(page)
            if df.is_empty():
                continue

            # Upsert via DuckDB (INSERT OR REPLACE on Id)
            cols = [c for c in df.columns if c != "_synced_at"]
            placeholders = ", ".join(["?"] * len(cols))
            self.conn.executemany(
                f"""
                INSERT OR REPLACE INTO {sobject} ({", ".join(cols)}, _synced_at)
                VALUES ({placeholders}, CURRENT_TIMESTAMP)
                """,  # noqa: S608
                [tuple(row[c] for c in cols) for row in df.iter_rows(named=True)],
            )
            total += len(df)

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
