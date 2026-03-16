"""Tests for the ApexBridge CLI."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from apexbridge import (
    Application,
    ApplicationStage,
    Company,
    Contact,
    CRMRepository,
    FollowUp,
    LocalMirror,
)
from apexbridge.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _clear_salesforce_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "SALESFORCE_USERNAME",
        "SALESFORCE_PASSWORD",
        "SALESFORCE_SECURITY_TOKEN",
        "SALESFORCE_DOMAIN",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "workbench.duckdb"


def _seed(db: Path) -> tuple[Contact, Company, Application]:
    with LocalMirror(db) as mirror:
        repo = CRMRepository(mirror)
        company = repo.create_company(
            Company(name="Acme", domain="acme.com", industry="Technology")
        )
        contact = repo.create_contact(
            Contact(
                first_name="Alice",
                last_name="Ng",
                email="alice@example.com",
                title="Staff Engineer",
                company_id=company.id,
            )
        )
        application = repo.create_application(
            Application(
                company_id=company.id,
                contact_id=contact.id,
                role="Staff Engineer",
                stage=ApplicationStage.APPLIED,
            )
        )
        repo.create_followup(
            FollowUp(
                contact_id=contact.id,
                application_id=application.id,
                subject="Thank-you note",
                due_at=datetime.now() + timedelta(days=1),
            )
        )
    return contact, company, application


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip()


def test_contacts_add_and_list(db: Path) -> None:
    added = runner.invoke(
        app,
        [
            "contacts",
            "add",
            "--first",
            "Grace",
            "--last",
            "Hopper",
            "--email",
            "grace@example.com",
            "--title",
            "Admiral",
            "--db",
            str(db),
        ],
    )
    assert added.exit_code == 0, added.stdout
    assert "Created contact" in added.stdout

    listed = runner.invoke(app, ["contacts", "list", "--db", str(db)])
    assert listed.exit_code == 0, listed.stdout
    assert "Grace Hopper" in listed.stdout


def test_contacts_search(db: Path) -> None:
    _seed(db)
    result = runner.invoke(app, ["contacts", "search", "alice", "--db", str(db)])
    assert result.exit_code == 0, result.stdout
    assert "Alice Ng" in result.stdout

    miss = runner.invoke(app, ["contacts", "search", "zzz", "--db", str(db)])
    assert miss.exit_code == 0


def test_contacts_log_unknown_contact_exits_nonzero(db: Path) -> None:
    result = runner.invoke(
        app,
        ["contacts", "log", "ctc_missing", "--subject", "hi", "--db", str(db)],
    )
    assert result.exit_code == 1
    assert "Unknown contact" in result.stdout


def test_contacts_log_records_interaction(db: Path) -> None:
    contact, _, _ = _seed(db)
    result = runner.invoke(
        app,
        [
            "contacts",
            "log",
            contact.id,
            "--type",
            "email",
            "--subject",
            "Intro",
            "--db",
            str(db),
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert "Logged email interaction" in result.stdout


def test_companies_add_and_list(db: Path) -> None:
    added = runner.invoke(
        app,
        ["companies", "add", "--name", "Globex", "--industry", "Manufacturing", "--db", str(db)],
    )
    assert added.exit_code == 0, added.stdout

    listed = runner.invoke(app, ["companies", "list", "--db", str(db)])
    assert listed.exit_code == 0, listed.stdout
    assert "Globex" in listed.stdout


def test_pipeline_add_stage_summary(db: Path) -> None:
    added = runner.invoke(
        app,
        ["pipeline", "add", "--role", "Backend Engineer", "--stage", "applied", "--db", str(db)],
    )
    assert added.exit_code == 0, added.stdout
    application_id = added.stdout.split("Created application ")[1].split(" ")[0]

    moved = runner.invoke(
        app,
        ["pipeline", "stage", application_id, "phone_screen", "--db", str(db)],
    )
    assert moved.exit_code == 0, moved.stdout
    assert "phone_screen" in moved.stdout

    summary = runner.invoke(app, ["pipeline", "summary", "--db", str(db)])
    assert summary.exit_code == 0, summary.stdout
    assert "phone_screen" in summary.stdout


def test_pipeline_stage_unknown_application(db: Path) -> None:
    result = runner.invoke(app, ["pipeline", "stage", "app_missing", "offer", "--db", str(db)])
    assert result.exit_code == 1
    assert "Unknown application" in result.stdout


def test_pipeline_followup_and_radar(db: Path) -> None:
    due = (datetime.now() + timedelta(days=2)).isoformat()
    created = runner.invoke(
        app,
        ["pipeline", "followup", "--subject", "Check in", "--due", due, "--db", str(db)],
    )
    assert created.exit_code == 0, created.stdout

    radar = runner.invoke(app, ["pipeline", "radar", "--db", str(db)])
    assert radar.exit_code == 0, radar.stdout
    assert "Check in" in radar.stdout


def test_pipeline_followup_rejects_bad_date(db: Path) -> None:
    result = runner.invoke(
        app,
        ["pipeline", "followup", "--subject", "x", "--due", "not-a-date", "--db", str(db)],
    )
    assert result.exit_code == 2
    assert "Invalid --due" in result.stdout


def test_query_runs_sql(db: Path) -> None:
    _seed(db)
    result = runner.invoke(app, ["query", "SELECT COUNT(*) AS n FROM Contact", "--db", str(db)])
    assert result.exit_code == 0, result.stdout
    assert "1" in result.stdout


def test_query_invalid_sql_exits_nonzero(db: Path) -> None:
    result = runner.invoke(app, ["query", "SELECT * FROM Nope", "--db", str(db)])
    assert result.exit_code == 1
    assert "Query failed" in result.stdout


def test_export_csv(db: Path, tmp_path: Path) -> None:
    _seed(db)
    output = tmp_path / "out" / "contacts.csv"
    result = runner.invoke(
        app,
        ["export", "Contact", "--output", str(output), "--db", str(db)],
    )
    assert result.exit_code == 0, result.stdout
    assert output.is_file()
    assert "Alice" in output.read_text(encoding="utf-8")


def test_export_parquet(db: Path, tmp_path: Path) -> None:
    _seed(db)
    output = tmp_path / "contacts.parquet"
    result = runner.invoke(
        app,
        ["export", "Contact", "--format", "parquet", "--output", str(output), "--db", str(db)],
    )
    assert result.exit_code == 0, result.stdout
    assert output.is_file()


def test_export_rejects_unknown_format(db: Path, tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["export", "Contact", "--format", "xml", "--output", str(tmp_path / "x"), "--db", str(db)],
    )
    assert result.exit_code == 2
    assert "--format must be" in result.stdout


def test_export_unknown_table_exits_nonzero(db: Path, tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["export", "NoSuchTable", "--output", str(tmp_path / "x.csv"), "--db", str(db)],
    )
    assert result.exit_code == 1
    assert "Cannot read table" in result.stdout


def test_sync_requires_credentials(db: Path) -> None:
    result = runner.invoke(app, ["sync", "Contact", "--db", str(db)])
    assert result.exit_code == 2
    assert "Missing credentials" in result.stdout


def test_sync_rejects_soql_with_multiple_objects(db: Path) -> None:
    result = runner.invoke(
        app,
        ["sync", "Contact", "Account", "--soql", "SELECT Id FROM Contact", "--db", str(db)],
    )
    assert result.exit_code == 2
    assert "exactly one SObject" in result.stdout
