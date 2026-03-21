"""Tests for CSV ingest models, dry-run planning, and Bulk 2.0 apply."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from apexbridge import Contact, CRMRepository, LocalMirror
from apexbridge.ingest import ContactRow, Plan, PlanAction, PlanRow, apply_plan, plan_upsert


@pytest.fixture()
def repo() -> CRMRepository:
    mirror = LocalMirror(":memory:")
    return CRMRepository(mirror)


def _write_csv(tmp_path: Path, rows: list[dict[str, str]], name: str = "contacts.csv") -> Path:
    path = tmp_path / name
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_contact_row_normalizes_fields() -> None:
    row = ContactRow(
        first_name="  Ada   Marie ",
        last_name=" Lovelace\t ",
        email="  ADA@Example.COM ",
        phone="+1 (415) 555-0199",
        title="  Principal   Engineer ",
        account_name="  Analytical Engine Co ",
    )
    assert row.first_name == "Ada Marie"
    assert row.last_name == "Lovelace"
    assert row.email == "ada@example.com"
    assert row.phone == "14155550199"
    assert row.title == "Principal Engineer"
    assert row.account_name == "Analytical Engine Co"


def test_plan_upsert_matches_exact_email_as_update(tmp_path: Path, repo: CRMRepository) -> None:
    contact = repo.create_contact(
        Contact(first_name="Ada", last_name="Lovelace", email="ada@x.com")
    )
    csv_path = _write_csv(
        tmp_path, [{"first_name": "Ada", "last_name": "Lovelace", "email": "ADA@x.com"}]
    )
    plan = plan_upsert(csv_path, repo)
    assert len(plan.rows) == 1
    assert plan.rows[0].action is PlanAction.UPDATE
    assert plan.rows[0].match_id == contact.id
    assert plan.counts() == {"create": 0, "update": 1, "skip": 0, "review": 0}


def test_plan_upsert_marks_near_match_for_review(tmp_path: Path, repo: CRMRepository) -> None:
    contact = repo.create_contact(
        Contact(first_name="Grace", last_name="Hopper", email="grace@x.com")
    )
    csv_path = _write_csv(tmp_path, [{"first_name": "Grace", "last_name": "Hoper"}])
    plan = plan_upsert(csv_path, repo, threshold=85)
    assert len(plan.rows) == 1
    assert plan.rows[0].action is PlanAction.REVIEW
    assert plan.rows[0].match_id == contact.id


def test_plan_upsert_skips_rows_without_name(tmp_path: Path, repo: CRMRepository) -> None:
    csv_path = _write_csv(tmp_path, [{"email": "x@y.com"}])
    plan = plan_upsert(csv_path, repo)
    assert len(plan.rows) == 1
    assert plan.rows[0].action is PlanAction.SKIP
    assert plan.rows[0].match_id is None


def test_plan_upsert_creates_unmatched_rows(tmp_path: Path, repo: CRMRepository) -> None:
    csv_path = _write_csv(tmp_path, [{"first_name": "Alan", "last_name": "Turing"}])
    plan = plan_upsert(csv_path, repo)
    assert len(plan.rows) == 1
    assert plan.rows[0].action is PlanAction.CREATE
    assert plan.rows[0].match_id is None


def test_plan_upsert_ignores_unknown_columns_and_reads_utf8_bom(
    tmp_path: Path, repo: CRMRepository
) -> None:
    csv_path = tmp_path / "bom.csv"
    csv_path.write_text(
        "\ufefffirst_name,last_name,email,FavoriteColor\nAlan,Turing,alan@x.com,blue\n",
        encoding="utf-8",
    )
    plan = plan_upsert(csv_path, repo)
    assert len(plan.rows) == 1
    assert plan.rows[0].action is PlanAction.CREATE
    assert plan.rows[0].row.email == "alan@x.com"


class _FakeBulkIngest:
    def __init__(
        self,
        *,
        insert_records_map: dict[str, list[dict[str, str]]] | None = None,
        update_records_map: dict[str, list[dict[str, str]]] | None = None,
    ) -> None:
        self.inserted: list[list[dict[str, Any]]] = []
        self.updated: list[list[dict[str, Any]]] = []
        self._insert_records_map = insert_records_map
        self._update_records_map = update_records_map

    def insert(
        self,
        *,
        records: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        batch = [dict(r) for r in records]
        self.inserted.append(batch)
        return [
            {
                "job_id": "750INS",
                "numberRecordsTotal": len(batch),
                "numberRecordsProcessed": len(batch),
                "numberRecordsFailed": 0,
            }
        ]

    def update(
        self,
        *,
        records: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        batch = [dict(r) for r in records]
        self.updated.append(batch)
        return [
            {
                "job_id": "750UPD",
                "numberRecordsTotal": len(batch),
                "numberRecordsProcessed": len(batch),
                "numberRecordsFailed": 0,
            }
        ]

    def get_all_ingest_records(self, job_id: str) -> dict[str, list[dict[str, str]]]:
        if job_id == "750INS":
            if self._insert_records_map is not None:
                return self._insert_records_map
            return {
                "successfulRecords": [
                    {"sf__Id": f"003I{i}", "sf__Created": "true"}
                    for i, _ in enumerate(self.inserted[0])
                ],
                "failedRecords": [],
                "unprocessedRecords": [],
            }
        if self._update_records_map is not None:
            return self._update_records_map
        return {
            "successfulRecords": [
                {"sf__Id": str(r.get("Id", "")), "sf__Created": "false"} for r in self.updated[0]
            ],
            "failedRecords": [],
            "unprocessedRecords": [],
        }


class _FakeBulkNamespace:
    def __init__(self, bulk: _FakeBulkIngest) -> None:
        self._bulk = bulk

    def __getattr__(self, name: str) -> _FakeBulkIngest:
        return self._bulk


class _FakeApplySF:
    def __init__(self, bulk: _FakeBulkIngest | None = None) -> None:
        self._bulk = bulk or _FakeBulkIngest()
        self.bulk2 = _FakeBulkNamespace(self._bulk)


def test_apply_plan_refuses_review_rows() -> None:
    fake_sf = _FakeApplySF()
    plan = Plan(rows=[PlanRow(PlanAction.REVIEW, ContactRow(last_name="X"), "003A", "near match")])
    with pytest.raises(ValueError, match="review"):
        apply_plan(plan, fake_sf)  # type: ignore[arg-type]
    assert fake_sf._bulk.inserted == []
    assert fake_sf._bulk.updated == []


def test_apply_plan_writes_creates_and_updates() -> None:
    fake_sf = _FakeApplySF()
    plan = Plan(
        rows=[
            PlanRow(
                PlanAction.CREATE,
                ContactRow(first_name="Alan", last_name="Turing", email="alan@x.com"),
                None,
                "no match",
            ),
            PlanRow(
                PlanAction.UPDATE,
                ContactRow(first_name="Ada", last_name="Lovelace", email="ada@x.com"),
                "003A",
                "exact email match",
            ),
            PlanRow(PlanAction.SKIP, ContactRow(email="empty@x.com"), None, "missing name"),
        ]
    )
    result = apply_plan(plan, fake_sf)  # type: ignore[arg-type]
    assert result == {"created": 1, "updated": 1, "failed": 0}
    assert fake_sf._bulk.inserted == [
        [{"FirstName": "Alan", "LastName": "Turing", "Email": "alan@x.com"}]
    ]
    assert fake_sf._bulk.updated == [
        [{"Id": "003A", "FirstName": "Ada", "LastName": "Lovelace", "Email": "ada@x.com"}]
    ]


def test_apply_plan_writes_fallout_csv(tmp_path: Path) -> None:
    bulk = _FakeBulkIngest(
        insert_records_map={
            "successfulRecords": [],
            "failedRecords": [
                {
                    "sf__Id": "",
                    "sf__Error": "REQUIRED_FIELD_MISSING:Required fields are missing: [LastName]",
                    "FirstName": "OnlyFirst",
                }
            ],
            "unprocessedRecords": [],
        }
    )
    fake_sf = _FakeApplySF(bulk)
    plan = Plan(
        rows=[
            PlanRow(
                PlanAction.CREATE,
                ContactRow(first_name="OnlyFirst"),
                None,
                "no match",
            )
        ]
    )
    fallout = tmp_path / "out" / "fallout.csv"
    result = apply_plan(plan, fake_sf, fallout_path=fallout)  # type: ignore[arg-type]
    assert result == {"created": 0, "updated": 0, "failed": 1}
    assert fallout.is_file()
    with fallout.open("r", newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["error_code"] == "REQUIRED_FIELD_MISSING"
    assert "LastName" in rows[0]["error_message"]
    assert json.loads(rows[0]["original_row"]) == {"FirstName": "OnlyFirst"}


def test_apply_plan_handles_empty_plan() -> None:
    fake_sf = _FakeApplySF()
    result = apply_plan(Plan(rows=[]), fake_sf)  # type: ignore[arg-type]
    assert result == {"created": 0, "updated": 0, "failed": 0}
    assert fake_sf._bulk.inserted == []
    assert fake_sf._bulk.updated == []


def test_apply_plan_rejects_update_without_match_id() -> None:
    fake_sf = _FakeApplySF()
    plan = Plan(rows=[PlanRow(PlanAction.UPDATE, ContactRow(last_name="X"), None, "broken")])
    with pytest.raises(ValueError, match="match_id"):
        apply_plan(plan, fake_sf)  # type: ignore[arg-type]


def test_apply_plan_records_unprocessed_rows_in_fallout(tmp_path: Path) -> None:
    bulk = _FakeBulkIngest(
        insert_records_map={
            "successfulRecords": [],
            "failedRecords": [],
            "unprocessedRecords": [{"FirstName": "Ada", "LastName": "Lovelace"}],
        }
    )
    fake_sf = _FakeApplySF(bulk)
    plan = Plan(
        rows=[
            PlanRow(
                PlanAction.CREATE,
                ContactRow(first_name="Ada", last_name="Lovelace"),
                None,
                "no match",
            )
        ]
    )
    fallout = tmp_path / "fallout.csv"
    result = apply_plan(plan, fake_sf, fallout_path=fallout)  # type: ignore[arg-type]
    assert result == {"created": 0, "updated": 0, "failed": 1}
    with fallout.open("r", newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["error_code"] == "UNPROCESSED"
    assert json.loads(rows[0]["original_row"]) == {"FirstName": "Ada", "LastName": "Lovelace"}


def test_apply_plan_falls_back_to_job_counts_when_detail_lists_empty() -> None:
    bulk = _FakeBulkIngest(
        insert_records_map={
            "successfulRecords": [],
            "failedRecords": [],
            "unprocessedRecords": [],
        }
    )
    fake_sf = _FakeApplySF(bulk)
    plan = Plan(
        rows=[
            PlanRow(
                PlanAction.CREATE,
                ContactRow(first_name="Ada", last_name="Lovelace"),
                None,
                "no match",
            )
        ]
    )
    result = apply_plan(plan, fake_sf)  # type: ignore[arg-type]
    assert result == {"created": 1, "updated": 0, "failed": 0}
