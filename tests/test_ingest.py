"""Tests for CSV ingest models, dry-run planning, and Bulk 2.0 apply."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from apexbridge import Contact, CRMRepository, LocalMirror
from apexbridge.ingest import ContactRow, PlanAction, plan_upsert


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
