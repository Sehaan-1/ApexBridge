"""Tests for the ApexBridge CLI."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from apexbridge import (
    Application,
    ApplicationStage,
    Company,
    Contact,
    CRMRepository,
    FollowUp,
    Interaction,
    InteractionType,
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


def test_ingest_plan_prints_counts(db: Path, tmp_path: Path) -> None:
    _seed(db)
    csv_path = tmp_path / "contacts.csv"
    csv_path.write_text(
        "first_name,last_name,email\nAlice,Ng,alice@example.com\nAlan,Turing,alan@example.com\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["ingest", "plan", str(csv_path), "--db", str(db)])
    assert result.exit_code == 0, result.stdout
    assert "create" in result.stdout
    assert "update" in result.stdout


def test_ingest_apply_without_flag_is_dry_run(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import apexbridge.cli as cli_mod

    csv_path = tmp_path / "contacts.csv"
    csv_path.write_text("first_name,last_name,email\nAlan,Turing,alan@x.com\n", encoding="utf-8")

    def _fail_if_called(*args: object, **kwargs: object) -> dict[str, int]:
        raise AssertionError("apply_plan must not be called during dry run")

    monkeypatch.setattr(cli_mod, "apply_plan", _fail_if_called, raising=False)
    result = runner.invoke(app, ["ingest", "apply", str(csv_path), "--db", str(db)])
    assert result.exit_code == 0, result.stdout
    assert "dry run" in result.stdout.lower()


def test_ingest_apply_requires_credentials(db: Path, tmp_path: Path) -> None:
    csv_path = tmp_path / "contacts.csv"
    csv_path.write_text("first_name,last_name,email\nAlan,Turing,alan@x.com\n", encoding="utf-8")
    result = runner.invoke(app, ["ingest", "apply", str(csv_path), "--apply", "--db", str(db)])
    assert result.exit_code == 2
    assert "Missing credentials" in result.stdout


def test_ingest_apply_executes_with_flag_and_credentials(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import apexbridge.cli as cli_mod

    csv_path = tmp_path / "contacts.csv"
    csv_path.write_text("first_name,last_name,email\nAlan,Turing,alan@x.com\n", encoding="utf-8")
    fallout = tmp_path / "fallout.csv"
    called: list[tuple[object, object, str, Path | None]] = []

    monkeypatch.setattr(cli_mod, "SalesforceLogin", lambda **kw: object())
    monkeypatch.setattr(cli_mod, "Salesforce", lambda **kw: object())

    def _fake_apply(
        plan: object, sf: object, sobject: str = "Contact", *, fallout_path: Path | None = None
    ) -> dict[str, int]:
        called.append((plan, sf, sobject, fallout_path))
        return {"created": 1, "updated": 0, "failed": 0}

    monkeypatch.setattr(cli_mod, "apply_plan", _fake_apply, raising=False)
    monkeypatch.setenv("SALESFORCE_USERNAME", "u@example.com")
    monkeypatch.setenv("SALESFORCE_PASSWORD", "secret")

    result = runner.invoke(
        app,
        [
            "ingest",
            "apply",
            str(csv_path),
            "--apply",
            "--fallout",
            str(fallout),
            "--db",
            str(db),
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert len(called) == 1
    assert called[0][3] == fallout
    assert "1 created" in result.stdout


def test_ingest_apply_rejects_review_rows_on_apply(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import apexbridge.cli as cli_mod

    _seed(db)
    csv_path = tmp_path / "contacts.csv"
    csv_path.write_text("first_name,last_name\nAlice,Ngg\n", encoding="utf-8")
    monkeypatch.setattr(cli_mod, "SalesforceLogin", lambda **kw: object())
    monkeypatch.setattr(cli_mod, "Salesforce", lambda **kw: object())
    monkeypatch.setenv("SALESFORCE_USERNAME", "u@example.com")
    monkeypatch.setenv("SALESFORCE_PASSWORD", "secret")

    result = runner.invoke(
        app,
        ["ingest", "apply", str(csv_path), "--apply", "--threshold", "70", "--db", str(db)],
    )
    assert result.exit_code == 1
    assert "review" in result.stdout.lower()


def test_ingest_plan_missing_csv_exits_nonzero(db: Path, tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["ingest", "plan", str(tmp_path / "missing.csv"), "--db", str(db)],
    )
    assert result.exit_code == 2
    assert "CSV file not found" in result.stdout


def test_stale_command_lists_quiet_contacts(db: Path) -> None:
    with LocalMirror(db) as mirror:
        repo = CRMRepository(mirror)
        now = datetime.now()
        fresh = repo.create_contact(Contact(first_name="A", last_name="Fresh"))
        repo.create_interaction(
            Interaction(contact_id=fresh.id, type=InteractionType.EMAIL, occurred_at=now)
        )
        repo.create_contact(Contact(first_name="B", last_name="Quiet"))

    result = runner.invoke(app, ["stale", "--days", "30", "--db", str(db)])
    assert result.exit_code == 0, result.stdout
    assert "Quiet" in result.stdout
    assert "Fresh" not in result.stdout
    assert "LastInteraction" in result.stdout


def test_stale_command_includes_old_interaction_timestamp(db: Path) -> None:
    old_ts = datetime(2025, 1, 15, 12, 0, 0)
    with LocalMirror(db) as mirror:
        repo = CRMRepository(mirror)
        old_contact = repo.create_contact(Contact(first_name="Ada", last_name="Dormant"))
        repo.create_interaction(
            Interaction(contact_id=old_contact.id, type=InteractionType.CALL, occurred_at=old_ts)
        )

    result = runner.invoke(app, ["stale", "--days", "30", "--db", str(db)])
    assert result.exit_code == 0, result.stdout
    assert "Dormant" in result.stdout
    assert "2025-01-15" in result.stdout


def test_stale_command_empty(db: Path) -> None:
    result = runner.invoke(app, ["stale", "--days", "30", "--db", str(db)])
    assert result.exit_code == 0, result.stdout
    assert "stale contacts" in result.stdout


def test_schema_snapshot_writes_yaml(db: Path, tmp_path: Path) -> None:
    _seed(db)
    out = tmp_path / "nested" / "schema.yaml"
    result = runner.invoke(app, ["schema", "snapshot", "--output", str(out), "--db", str(db)])
    assert result.exit_code == 0, result.stdout
    loaded = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert "Contact" in loaded
    assert loaded["Contact"]["Id"] == "VARCHAR"


def test_schema_diff_reports_added_column(tmp_path: Path) -> None:
    old = tmp_path / "old.yaml"
    new = tmp_path / "new.yaml"
    old.write_text("Contact: {Id: VARCHAR}\n", encoding="utf-8")
    new.write_text("Contact: {Id: VARCHAR, Email: VARCHAR}\n", encoding="utf-8")
    result = runner.invoke(app, ["schema", "diff", str(old), str(new)])
    assert result.exit_code == 1
    assert "Email" in result.stdout
    assert "+" in result.stdout


def test_schema_diff_reports_removed_retyped_and_tables(tmp_path: Path) -> None:
    old = tmp_path / "old.yaml"
    new = tmp_path / "new.yaml"
    old.write_text(
        "Contact: {Id: VARCHAR, Legacy: VARCHAR, Age: VARCHAR}\nLegacyObj: {Id: VARCHAR}\n",
        encoding="utf-8",
    )
    new.write_text(
        "Contact: {Id: VARCHAR, Age: BIGINT, NewCol: VARCHAR}\nAccount: {Id: VARCHAR}\n",
        encoding="utf-8",
    )
    result = runner.invoke(app, ["schema", "diff", str(old), str(new)])
    assert result.exit_code == 1
    assert "- " in result.stdout
    assert "~ " in result.stdout
    assert "+ " in result.stdout
    assert "Legacy" in result.stdout
    assert "Age" in result.stdout
    assert "Account" in result.stdout


def test_schema_diff_identical_exits_zero(tmp_path: Path) -> None:
    old = tmp_path / "old.yaml"
    new = tmp_path / "new.yaml"
    old.write_text("Contact: {Id: VARCHAR}\n", encoding="utf-8")
    new.write_text("Contact: {Id: VARCHAR}\n", encoding="utf-8")
    result = runner.invoke(app, ["schema", "diff", str(old), str(new)])
    assert result.exit_code == 0, result.stdout


def test_schema_diff_missing_file_exits_nonzero(tmp_path: Path) -> None:
    old = tmp_path / "missing.yaml"
    new = tmp_path / "new.yaml"
    new.write_text("Contact: {Id: VARCHAR}\n", encoding="utf-8")
    result = runner.invoke(app, ["schema", "diff", str(old), str(new)])
    assert result.exit_code == 2
    assert "Schema file not found" in result.stdout
