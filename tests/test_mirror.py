from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from apexbridge import LocalMirror


def test_local_mirror_creation() -> None:
    with LocalMirror(":memory:") as mirror:
        assert mirror.conn is not None


def test_local_mirror_ensure_table() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Contact", ["Id", "Name", "Email"])
        tables = mirror.list_tables()
        assert "Contact" in tables


def test_local_mirror_query_empty() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Contact", ["Id", "Name"])
        df = mirror.get_table("Contact")
        assert len(df) == 0
        assert list(df.columns) == ["Id", "Name", "_raw", "_synced_at"]


def test_local_mirror_upsert_and_query() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Contact", ["Id", "Name", "Email"])

        # Insert first batch
        sql = (
            "INSERT OR REPLACE INTO Contact (Id, Name, Email, _synced_at)"
            " VALUES (?, ?, ?, CURRENT_TIMESTAMP)"
        )
        mirror.conn.executemany(
            sql, [("001", "Alice", "alice@example.com"), ("002", "Bob", "bob@example.com")]
        )

        df = mirror.get_table("Contact")
        assert len(df) == 2
        assert df.filter(pl.col("Id") == "001")["Name"][0] == "Alice"

        # Upsert (update Alice, add Carol)
        sql = (
            "INSERT OR REPLACE INTO Contact (Id, Name, Email, _synced_at)"
            " VALUES (?, ?, ?, CURRENT_TIMESTAMP)"
        )
        mirror.conn.executemany(
            sql, [("001", "Alice Updated", "alice@new.com"), ("003", "Carol", "carol@example.com")]
        )

        df = mirror.get_table("Contact")
        assert len(df) == 3
        assert df.filter(pl.col("Id") == "001")["Name"][0] == "Alice Updated"
        assert df.filter(pl.col("Id") == "003")["Name"][0] == "Carol"


def test_local_mirror_custom_sql() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Account", ["Id", "Name", "Industry"])
        sql = (
            "INSERT OR REPLACE INTO Account (Id, Name, Industry, _synced_at)"
            " VALUES (?, ?, ?, CURRENT_TIMESTAMP)"
        )
        mirror.conn.executemany(
            sql,
            [
                ("001", "Acme", "Tech"),
                ("002", "Globex", "Manufacturing"),
                ("003", "Initech", "Tech"),
            ],
        )

        df = mirror.query(
            "SELECT Industry, COUNT(*) as cnt FROM Account GROUP BY Industry ORDER BY cnt DESC"
        )
        assert len(df) == 2
        assert df["Industry"][0] == "Tech"
        assert df["cnt"][0] == 2


def test_local_mirror_last_synced() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Lead", ["Id", "Name"])
        assert mirror.last_synced("Lead") is None

        mirror.conn.execute(
            "INSERT INTO Lead (Id, Name, _synced_at) VALUES ('001', 'Test', CURRENT_TIMESTAMP)"
        )
        ts = mirror.last_synced("Lead")
        assert ts is not None


def test_local_mirror_context_manager() -> None:
    mirror = LocalMirror(":memory:")
    mirror.ensure_table("Test", ["Id"])
    mirror.close()
    # Should not raise on double close
    mirror.close()


def test_local_mirror_polars_integration() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Opportunity", ["Id", "Amount", "StageName"])
        sql = (
            "INSERT OR REPLACE INTO Opportunity (Id, Amount, StageName, _synced_at)"
            " VALUES (?, ?, ?, CURRENT_TIMESTAMP)"
        )
        mirror.conn.executemany(
            sql,
            [
                ("001", 10000.0, "Closed Won"),
                ("002", 5000.0, "Prospecting"),
                ("003", 25000.0, "Closed Won"),
            ],
        )

        # Polars operations
        df = mirror.get_table("Opportunity")
        won = df.filter(pl.col("StageName") == "Closed Won").with_columns(
            pl.col("Amount").cast(pl.Float64)
        )
        assert len(won) == 2
        total = won["Amount"].sum()
        assert total == 35000.0


class _FakeBulkType:
    def __init__(self, pages: list[bytes | str]) -> None:
        self._pages = pages
        self.queries: list[str] = []

    def query_all(self, soql: str, *, max_records: int = 50000) -> Iterator[bytes | str]:
        self.queries.append(soql)
        return iter(self._pages)


class _FakeSObject:
    def __init__(
        self,
        fields: list[str] | None = None,
        *,
        updated_payload: dict[str, Any] | None = None,
        deleted_payload: dict[str, Any] | None = None,
    ) -> None:
        self._fields = fields or ["Id", "Name"]
        self._updated_payload = updated_payload or {"ids": []}
        self._deleted_payload = deleted_payload or {"deletedRecords": []}
        self.updated_calls: list[tuple[datetime | str, datetime | str]] = []
        self.deleted_calls: list[tuple[datetime | str, datetime | str]] = []

    def describe(self) -> dict[str, Any]:
        return {"fields": [{"name": name} for name in self._fields]}

    def updated(self, start: datetime | str, end: datetime | str) -> dict[str, Any]:
        self.updated_calls.append((start, end))
        return self._updated_payload

    def deleted(self, start: datetime | str, end: datetime | str) -> dict[str, Any]:
        self.deleted_calls.append((start, end))
        return self._deleted_payload


class _FakeBulkNamespace:
    def __init__(self, pages: list[bytes | str]) -> None:
        self._bulk = _FakeBulkType(pages)

    def __getattr__(self, name: str) -> _FakeBulkType:
        return self._bulk


class _FakeSF:
    def __init__(
        self,
        pages: list[bytes | str],
        *,
        fields: list[str] | None = None,
        headers: dict[str, str] | None = None,
        updated_payload: dict[str, Any] | None = None,
        deleted_payload: dict[str, Any] | None = None,
    ) -> None:
        self.bulk2 = _FakeBulkNamespace(pages)
        self._sobject = _FakeSObject(
            fields,
            updated_payload=updated_payload,
            deleted_payload=deleted_payload,
        )
        self.last_headers: dict[str, str] = headers or {}

    def __getattr__(self, name: str) -> _FakeSObject:
        return self._sobject


def test_sync_object_adds_columns_missing_from_existing_table(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        mirror.ensure_table("Contact", ["Id"])
        sf = _FakeSF([b"Id,Name,NewField\n003A,Ada,brand-new\n"])
        count = mirror.sync_object(sf, "Contact")  # type: ignore[arg-type]
        assert count == 1
        row = mirror.get_table("Contact").row(0, named=True)
        assert row["Name"] == "Ada"
        assert row["NewField"] == "brand-new"


def test_sync_object_populates_raw_json(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        sf = _FakeSF([b"Id,Name\n003A,Ada\n"])
        mirror.sync_object(sf, "Contact")  # type: ignore[arg-type]
        row = mirror.get_table("Contact").row(0, named=True)
        assert json.loads(row["_raw"]) == {"Id": "003A", "Name": "Ada"}


def test_sync_object_with_custom_soql_adds_csv_columns(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        sf = _FakeSF([b"Id,Name\n003A,Ada\n"])
        count = mirror.sync_object(sf, "Contact", soql="SELECT Id, Name FROM Contact")  # type: ignore[arg-type]
        assert count == 1
        row = mirror.get_table("Contact").row(0, named=True)
        assert row["Name"] == "Ada"


def test_ensure_table_migrates_legacy_table_without_raw(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        mirror.conn.execute("CREATE TABLE Contact (Id VARCHAR PRIMARY KEY, Name VARCHAR)")
        mirror.ensure_table("Contact", ["Id", "Name"])
        df = mirror.get_table("Contact")
        assert "_raw" in df.columns


def test_incremental_sync_without_watermark_does_full_sync(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        assert mirror.sync_state("Contact") is None
        sf = _FakeSF([b"Id,Name\n003A,Ada\n"])
        count = mirror.sync_object(sf, "Contact", incremental=True)  # type: ignore[arg-type]
        assert count == 1
        assert len(sf.bulk2.Contact.queries) == 1
        assert "WHERE Id IN" not in sf.bulk2.Contact.queries[0]
        state = mirror.sync_state("Contact")
        assert state is not None
        assert state["rows_synced"] == 1
        assert isinstance(state["watermark"], datetime)


def test_incremental_sync_queries_only_changed_ids(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        initial = _FakeSF([b"Id,Name\n003A,Ada\n003B,Grace\n"])
        mirror.sync_object(initial, "Contact", incremental=True)  # type: ignore[arg-type]

        delta = _FakeSF(
            [b"Id,Name\n003A,Ada Updated\n"],
            updated_payload={
                "ids": ["003A"],
                "latestDateCovered": "2026-11-28T12:00:00.000+0000",
            },
        )
        count = mirror.sync_object(delta, "Contact", incremental=True)  # type: ignore[arg-type]
        assert count == 1
        assert "WHERE Id IN ('003A')" in delta.bulk2.Contact.queries[0]
        start_passed, _ = delta._sobject.updated_calls[0]
        assert isinstance(start_passed, datetime)
        # Overlap window subtracts 2 minutes from the stored watermark
        prev_state = mirror.sync_state("Contact")
        assert prev_state is not None
        assert prev_state["watermark"] - datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc).replace(
            tzinfo=None
        ) == timedelta(0)

        df = mirror.get_table("Contact").sort("Id")
        assert df["Name"].to_list() == ["Ada Updated", "Grace"]


def test_incremental_sync_deletes_locally_removed_records(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        initial = _FakeSF([b"Id,Name\n003A,Ada\n003B,Grace\n"])
        mirror.sync_object(initial, "Contact", incremental=True)  # type: ignore[arg-type]

        delta = _FakeSF(
            [],
            updated_payload={"ids": []},
            deleted_payload={"deleted": [{"id": "003B"}]},
        )
        count = mirror.sync_object(delta, "Contact", incremental=True)  # type: ignore[arg-type]
        assert count == 0
        assert delta.bulk2.Contact.queries == []
        df = mirror.get_table("Contact")
        assert df["Id"].to_list() == ["003A"]
        assert "Contact" in mirror.list_tables()
        assert "_sync_state" not in mirror.list_tables()


def test_incremental_sync_rejects_custom_soql(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        sf = _FakeSF([])
        with pytest.raises(ValueError, match="incremental"):
            mirror.sync_object(
                sf,  # type: ignore[arg-type]
                "Contact",
                soql="SELECT Id FROM Contact",
                incremental=True,
            )


def test_status_reports_remaining_api_calls(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        mirror.record_api_usage(14900, "Contact")
        status = mirror.status()
        assert status["api"]["remaining"] == 14900
        assert status["api"]["recorded_at"] is not None


def test_status_lists_tables_with_row_counts_and_sync_records_limit_header(
    tmp_path: Path,
) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        sf = _FakeSF(
            [b"Id,Name\n003A,Ada\n003B,Grace\n"],
            headers={"Sforce-Limit-Info": "api-usage=250/15000"},
        )
        mirror.sync_object(sf, "Contact")  # type: ignore[arg-type]
        status = mirror.status()
        assert status["tables"]["Contact"]["rows"] == 2
        assert status["tables"]["Contact"]["last_synced"] is not None
        assert status["tables"]["Contact"]["watermark"] is not None
        assert status["api"]["remaining"] == 14750
        assert "_api_usage" not in mirror.list_tables()


def test_mirror_validation_and_parsing_helpers() -> None:
    from apexbridge.mirror import (
        _format_ts,
        _parse_limit_header,
        _parse_sf_timestamp,
        _to_utc_naive,
    )

    naive = datetime(2026, 11, 28, 12, 0, 0)
    aware = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    assert _parse_sf_timestamp(naive) == aware
    assert _parse_sf_timestamp(aware) == aware
    assert _parse_sf_timestamp("") is None
    assert _parse_sf_timestamp(123) is None
    assert _parse_sf_timestamp("not-a-timestamp") is None
    assert _parse_sf_timestamp("2026-11-28T12:00:00Z") == aware
    assert _to_utc_naive(naive) == naive
    assert _parse_limit_header("") is None
    assert _parse_limit_header("other=10/20") is None
    assert _format_ts(None) is None
    assert _format_ts("2026-11-28") == "2026-11-28"


def test_mirror_rejects_invalid_sobject_and_column_names() -> None:
    with LocalMirror(":memory:") as mirror:
        with pytest.raises(ValueError, match="Invalid SObject"):
            mirror.ensure_table("Bad-Name")
        with pytest.raises(ValueError, match="Invalid column"):
            mirror.ensure_table("Contact", ["bad col"])


def test_ensure_table_filters_reserved_and_adds_id() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Contact", ["Name", "_raw", "_synced_at", "Name"])
        df = mirror.get_table("Contact")
        assert list(df.columns) == ["Id", "Name", "_raw", "_synced_at"]


def test_upsert_csv_page_handles_empty_and_reserved_columns() -> None:
    with LocalMirror(":memory:") as mirror:
        mirror.ensure_table("Contact", ["Id", "Name"])
        assert mirror._upsert_csv_page("Contact", "") == 0
        assert mirror._upsert_csv_page("Contact", b"   \n") == 0
        assert mirror._upsert_csv_page("Contact", "Id,Name\n") == 0
        assert mirror._upsert_csv_page("Contact", "_raw,_synced_at\nx,y\n") == 0
        assert mirror._upsert_csv_page("Contact", "Id,Name,_raw\n003A,Ada,{}\n") == 1
        assert mirror.get_table("Contact")["Name"].to_list() == ["Ada"]


def test_status_empty_and_legacy_table_without_synced_at() -> None:
    with LocalMirror(":memory:") as mirror:
        empty_status = mirror.status()
        assert empty_status == {"tables": {}, "api": {"remaining": None, "recorded_at": None}}

        mirror.conn.execute("CREATE TABLE Account (Id VARCHAR PRIMARY KEY, Name VARCHAR)")
        mirror.conn.execute("INSERT INTO Account VALUES ('001A', 'Acme')")
        status = mirror.status()
        assert status["tables"]["Account"] == {
            "rows": 1,
            "last_synced": None,
            "watermark": None,
        }


def test_sync_object_incremental_aware_watermark_and_empty_ids(tmp_path: Path) -> None:
    with LocalMirror(tmp_path / "m.duckdb") as mirror:
        mirror._ensure_sync_state()
        aware_wm = datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)
        mirror._write_sync_state("Contact", aware_wm, aware_wm, 0)
        sf = _FakeSF(
            [],
            headers={"Sforce-Limit-Info": "api-usage=50/15000"},
            updated_payload={"ids": []},
            deleted_payload={"deletedRecords": []},
        )
        count = mirror.sync_object(sf, "Contact", incremental=True)  # type: ignore[arg-type]
        assert count == 0
        assert mirror.status()["api"]["remaining"] == 14950
