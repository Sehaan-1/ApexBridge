"""Command-line interface for the ApexBridge personal CRM workbench.

Offline-first: every read command works against the local DuckDB mirror.
The only command that talks to Salesforce is ``sync``, and it does so through
:class:`apexbridge.Salesforce` + :class:`apexbridge.LocalMirror`, never raw HTTP.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import polars as pl
import typer
import yaml
from rich.console import Console
from rich.table import Table

from apexbridge._version import __version__
from apexbridge.api import Salesforce
from apexbridge.crm import (
    Application,
    ApplicationStage,
    Company,
    Contact,
    CRMRepository,
    FollowUp,
    Interaction,
    InteractionType,
)
from apexbridge.ingest import Plan, apply_plan, plan_upsert
from apexbridge.login import SalesforceLogin
from apexbridge.mirror import LocalMirror, _validate_sobject

__all__ = ["app", "main"]

DEFAULT_DB = Path("apexbridge.duckdb")

app = typer.Typer(
    help="ApexBridge personal CRM workbench (offline-first).",
    no_args_is_help=True,
    add_completion=False,
)
contacts_app = typer.Typer(help="Manage contacts.", no_args_is_help=True)
companies_app = typer.Typer(help="Manage companies.", no_args_is_help=True)
pipeline_app = typer.Typer(help="Track applications and follow-ups.", no_args_is_help=True)
ingest_app = typer.Typer(help="Import CSV contacts.", no_args_is_help=True)
schema_app = typer.Typer(help="Inspect and diff mirror schemas.", no_args_is_help=True)
app.add_typer(contacts_app, name="contacts")
app.add_typer(companies_app, name="companies")
app.add_typer(pipeline_app, name="pipeline")
app.add_typer(ingest_app, name="ingest")
app.add_typer(schema_app, name="schema")

console = Console()


def _open_mirror(db: Path) -> LocalMirror:
    return LocalMirror(db)


def _repo(db: Path) -> CRMRepository:
    return CRMRepository(LocalMirror(db))


def _render(df: pl.DataFrame, title: str) -> None:
    table = Table(title=title, show_lines=False)
    for column in df.columns:
        table.add_column(column)
    for row in df.iter_rows():
        table.add_row(*("" if value is None else str(value) for value in row))
    console.print(table)


def _fail(message: str, code: int = 1) -> typer.Exit:
    console.print(f"[red]{message}[/red]")
    return typer.Exit(code)


def _connect_salesforce(
    username: str | None,
    password: str | None,
    security_token: str | None,
    domain: str | None,
    sandbox: bool,
) -> Salesforce:
    if not username or not password:
        raise _fail(
            "Missing credentials: set SALESFORCE_USERNAME and SALESFORCE_PASSWORD "
            "(and optionally SALESFORCE_SECURITY_TOKEN).",
            code=2,
        )
    login = SalesforceLogin(
        username=username,
        password=password,
        security_token=security_token,
        domain=domain,
        sandbox=sandbox,
    )
    return Salesforce(login=login)


@app.command()
def version() -> None:
    """Print the installed ApexBridge version."""
    console.print(__version__)


@app.command("query")
def query_command(
    sql: Annotated[str, typer.Argument(help="Read-only SQL against the local mirror.")],
    db: Annotated[Path, typer.Option("--db", help="DuckDB database path.")] = DEFAULT_DB,
) -> None:
    """Run a local SQL query and print the result."""
    with _open_mirror(db) as mirror:
        try:
            df = mirror.query(sql)
        except Exception as exc:
            raise _fail(f"Query failed: {exc}") from exc
    _render(df, "query")


@app.command()
def sync(
    objects: Annotated[
        list[str] | None,
        typer.Argument(help="SObjects to sync, e.g. Contact Account."),
    ] = None,
    db: Annotated[Path, typer.Option("--db", help="DuckDB database path.")] = DEFAULT_DB,
    soql: Annotated[
        str | None, typer.Option("--soql", help="Explicit SOQL (single object).")
    ] = None,
    username: Annotated[str | None, typer.Option(envvar="SALESFORCE_USERNAME")] = None,
    password: Annotated[str | None, typer.Option(envvar="SALESFORCE_PASSWORD")] = None,
    security_token: Annotated[
        str | None, typer.Option("--token", envvar="SALESFORCE_SECURITY_TOKEN")
    ] = None,
    domain: Annotated[str | None, typer.Option(envvar="SALESFORCE_DOMAIN")] = None,
    sandbox: Annotated[bool, typer.Option("--sandbox", help="Use test.salesforce.com.")] = False,
    batch_size: Annotated[int, typer.Option("--batch-size", min=1)] = 50_000,
) -> None:
    """Pull SObjects from Salesforce into the local mirror via Bulk 2.0."""
    targets = objects or ["Contact", "Account"]
    if soql is not None and len(targets) != 1:
        raise _fail("--soql requires exactly one SObject argument.", code=2)
    sf = _connect_salesforce(username, password, security_token, domain, sandbox)

    with _open_mirror(db) as mirror:
        for sobject in targets:
            try:
                count = mirror.sync_object(sf, sobject, soql=soql, batch_size=batch_size)
            except Exception as exc:
                console.print(f"[red]{sobject}: sync failed: {exc}[/red]")
                continue
            console.print(f"[green]{sobject}: {count} rows synced[/green]")


@app.command()
def export(
    table_name: Annotated[str, typer.Argument(help="Mirror table to export.")],
    output: Annotated[Path, typer.Option("--output", "-o", help="Destination file.")],
    fmt: Annotated[str, typer.Option("--format", help="csv or parquet.")] = "csv",
    db: Annotated[Path, typer.Option("--db", help="DuckDB database path.")] = DEFAULT_DB,
) -> None:
    """Export a mirror table to CSV or Parquet."""
    if fmt not in {"csv", "parquet"}:
        raise _fail("--format must be 'csv' or 'parquet'.", code=2)
    with _open_mirror(db) as mirror:
        try:
            df = mirror.get_table(table_name)
        except Exception as exc:
            raise _fail(f"Cannot read table {table_name!r}: {exc}") from exc
        output.parent.mkdir(parents=True, exist_ok=True)
        if fmt == "csv":
            df.write_csv(output)
        else:
            df.write_parquet(output)
    console.print(f"[green]Exported {df.height} rows to {output}[/green]")


@app.command()
def stale(
    days: Annotated[int, typer.Option("--days", min=0, help="Lookback window in days.")] = 30,
    limit: Annotated[int, typer.Option("--limit", min=1, help="Max contacts to show.")] = 50,
    db: Annotated[Path, typer.Option("--db", help="DuckDB database path.")] = DEFAULT_DB,
) -> None:
    """List contacts with no interaction in the last N days."""
    with _open_mirror(db) as mirror:
        repo = CRMRepository(mirror)
        rows = repo.list_stale_contacts(days=days, limit=limit)
        last_interactions: list[str] = []
        for contact in rows:
            recent = repo.get_interactions_for_contact(contact.id, limit=1)
            last_interactions.append(recent[0].occurred_at.isoformat() if recent else "")
    df = pl.DataFrame(
        {
            "Id": [c.id for c in rows],
            "Name": [c.full_name for c in rows],
            "Email": [c.email for c in rows],
            "Title": [c.title for c in rows],
            "LastInteraction": last_interactions,
        }
    )
    _render(df, f"stale contacts (>{days}d)")


# --------------------------------------------------------------------------
# contacts
# --------------------------------------------------------------------------


@contacts_app.command("list")
def contacts_list(
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
    company_id: Annotated[str | None, typer.Option("--company")] = None,
    limit: Annotated[int, typer.Option("--limit", min=1)] = 50,
) -> None:
    """List mirrored contacts."""
    repo = _repo(db)
    rows = repo.list_contacts(company_id=company_id, limit=limit)
    df = pl.DataFrame(
        {
            "Id": [c.id for c in rows],
            "Name": [c.full_name for c in rows],
            "Email": [c.email for c in rows],
            "Title": [c.title for c in rows],
            "CompanyId": [c.company_id for c in rows],
        }
    )
    _render(df, "contacts")


@contacts_app.command("search")
def contacts_search(
    term: Annotated[str, typer.Argument(help="Substring matched on name, email, title.")],
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
    limit: Annotated[int, typer.Option("--limit", min=1)] = 50,
) -> None:
    """Search contacts by name, email, or title."""
    repo = _repo(db)
    rows = repo.search_contacts(term, limit=limit)
    df = pl.DataFrame(
        {
            "Id": [c.id for c in rows],
            "Name": [c.full_name for c in rows],
            "Email": [c.email for c in rows],
            "Title": [c.title for c in rows],
        }
    )
    _render(df, f"contacts matching {term!r}")


@contacts_app.command("add")
def contacts_add(
    first_name: Annotated[str, typer.Option("--first")],
    last_name: Annotated[str, typer.Option("--last")],
    email: Annotated[str, typer.Option("--email")] = "",
    phone: Annotated[str, typer.Option("--phone")] = "",
    title: Annotated[str, typer.Option("--title")] = "",
    linkedin_url: Annotated[str, typer.Option("--linkedin")] = "",
    company_id: Annotated[str, typer.Option("--company")] = "",
    notes: Annotated[str, typer.Option("--notes")] = "",
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
) -> None:
    """Add a contact to the local mirror."""
    repo = _repo(db)
    contact = Contact(
        first_name=first_name,
        last_name=last_name,
        email=email,
        phone=phone,
        title=title,
        linkedin_url=linkedin_url,
        company_id=company_id,
        notes=notes,
    )
    repo.create_contact(contact)
    console.print(f"[green]Created contact {contact.id} ({contact.full_name})[/green]")


@contacts_app.command("log")
def contacts_log(
    contact_id: Annotated[str, typer.Argument(help="Contact id.")],
    kind: Annotated[InteractionType, typer.Option("--type")] = InteractionType.OTHER,
    subject: Annotated[str, typer.Option("--subject")] = "",
    body: Annotated[str, typer.Option("--body")] = "",
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
) -> None:
    """Record an interaction against a contact."""
    repo = _repo(db)
    if repo.get_contact(contact_id) is None:
        raise _fail(f"Unknown contact {contact_id!r}", code=1)
    interaction = Interaction(contact_id=contact_id, type=kind, subject=subject, body=body)
    repo.create_interaction(interaction)
    console.print(f"[green]Logged {kind.value} interaction {interaction.id}[/green]")


# --------------------------------------------------------------------------
# companies
# --------------------------------------------------------------------------


@companies_app.command("list")
def companies_list(
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
    limit: Annotated[int, typer.Option("--limit", min=1)] = 50,
) -> None:
    """List mirrored companies."""
    repo = _repo(db)
    rows = repo.list_companies(limit=limit)
    df = pl.DataFrame(
        {
            "Id": [c.id for c in rows],
            "Name": [c.name for c in rows],
            "Industry": [c.industry for c in rows],
            "Domain": [c.domain for c in rows],
        }
    )
    _render(df, "companies")


@companies_app.command("add")
def companies_add(
    name: Annotated[str, typer.Option("--name")],
    domain: Annotated[str, typer.Option("--domain")] = "",
    industry: Annotated[str, typer.Option("--industry")] = "",
    location: Annotated[str, typer.Option("--location")] = "",
    notes: Annotated[str, typer.Option("--notes")] = "",
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
) -> None:
    """Add a company to the local mirror."""
    repo = _repo(db)
    company = Company(name=name, domain=domain, industry=industry, location=location, notes=notes)
    repo.create_company(company)
    console.print(f"[green]Created company {company.id} ({company.name})[/green]")


# --------------------------------------------------------------------------
# pipeline
# --------------------------------------------------------------------------


@pipeline_app.command("summary")
def pipeline_summary(
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
) -> None:
    """Show application counts by stage."""
    repo = _repo(db)
    summary = repo.get_pipeline_summary()
    if not summary:
        console.print("[yellow]No applications yet.[/yellow]")
        return
    df = pl.DataFrame(
        {
            "Stage": list(summary),
            "Count": list(summary.values()),
        }
    ).sort("Count", descending=True)
    _render(df, "pipeline")


@pipeline_app.command("add")
def pipeline_add(
    role: Annotated[str, typer.Option("--role")],
    company_id: Annotated[str, typer.Option("--company")] = "",
    contact_id: Annotated[str, typer.Option("--contact")] = "",
    stage: Annotated[ApplicationStage, typer.Option("--stage")] = ApplicationStage.RESEARCHING,
    source: Annotated[str, typer.Option("--source")] = "",
    salary_min: Annotated[int | None, typer.Option("--salary-min")] = None,
    salary_max: Annotated[int | None, typer.Option("--salary-max")] = None,
    notes: Annotated[str, typer.Option("--notes")] = "",
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
) -> None:
    """Add a job application."""
    repo = _repo(db)
    application = Application(
        company_id=company_id,
        contact_id=contact_id,
        role=role,
        stage=stage,
        source=source,
        salary_min=salary_min,
        salary_max=salary_max,
        notes=notes,
    )
    repo.create_application(application)
    console.print(f"[green]Created application {application.id} ({role})[/green]")


@pipeline_app.command("stage")
def pipeline_stage(
    application_id: Annotated[str, typer.Argument(help="Application id.")],
    stage: Annotated[ApplicationStage, typer.Argument(help="New stage.")],
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
) -> None:
    """Move an application to a new stage."""
    repo = _repo(db)
    application = repo.get_application(application_id)
    if application is None:
        raise _fail(f"Unknown application {application_id!r}", code=1)
    application.stage = stage
    repo.update_application(application)
    console.print(f"[green]{application.role}: {stage.value}[/green]")


@pipeline_app.command("followup")
def pipeline_followup(
    subject: Annotated[str, typer.Option("--subject")],
    due: Annotated[str, typer.Option("--due", help="ISO date or datetime, e.g. 2026-12-01.")],
    contact_id: Annotated[str, typer.Option("--contact")] = "",
    application_id: Annotated[str, typer.Option("--application")] = "",
    body: Annotated[str, typer.Option("--body")] = "",
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
) -> None:
    """Create a follow-up reminder."""
    from datetime import datetime

    try:
        due_at = datetime.fromisoformat(due)
    except ValueError as exc:
        raise _fail(f"Invalid --due value {due!r}: {exc}", code=2) from exc
    repo = _repo(db)
    followup = FollowUp(
        contact_id=contact_id,
        application_id=application_id,
        due_at=due_at,
        subject=subject,
        body=body,
    )
    repo.create_followup(followup)
    console.print(f"[green]Created follow-up {followup.id} due {due_at.isoformat()}[/green]")


@pipeline_app.command("radar")
def pipeline_radar(
    db: Annotated[Path, typer.Option("--db")] = DEFAULT_DB,
) -> None:
    """Show pending and overdue follow-ups."""
    repo = _repo(db)
    pending = repo.list_pending_followups()
    overdue = repo.list_overdue_followups()
    df = pl.DataFrame(
        {
            "Id": [f.id for f in pending],
            "Subject": [f.subject for f in pending],
            "DueAt": [f.due_at.isoformat() for f in pending],
            "Overdue": [f.id in {o.id for o in overdue} for f in pending],
        }
    )
    if df.is_empty():
        console.print("[green]No pending follow-ups.[/green]")
        return
    _render(df, "follow-up radar")


# --------------------------------------------------------------------------
# ingest
# --------------------------------------------------------------------------


def _plan_csv(csv_path: Path, db: Path, threshold: int) -> Plan:
    if not csv_path.is_file():
        raise _fail(f"CSV file not found: {csv_path}", code=2)
    with _open_mirror(db) as mirror:
        return plan_upsert(csv_path, CRMRepository(mirror), threshold=threshold)


def _render_plan(plan: Plan) -> None:
    counts = plan.counts()
    df = pl.DataFrame({"Action": list(counts), "Count": list(counts.values())})
    _render(df, "ingest plan")


@ingest_app.command("plan")
def ingest_plan(
    csv_path: Annotated[Path, typer.Argument(help="CSV file of contacts.")],
    threshold: Annotated[int, typer.Option("--threshold", min=0, max=100)] = 85,
    db: Annotated[Path, typer.Option("--db", help="DuckDB database path.")] = DEFAULT_DB,
) -> None:
    """Preview creates, updates, skips, and review rows for a contact CSV."""
    plan = _plan_csv(csv_path, db, threshold)
    _render_plan(plan)


@ingest_app.command("apply")
def ingest_apply(
    csv_path: Annotated[Path, typer.Argument(help="CSV file of contacts.")],
    apply: Annotated[bool, typer.Option("--apply", help="Write changes to Salesforce.")] = False,
    threshold: Annotated[int, typer.Option("--threshold", min=0, max=100)] = 85,
    fallout: Annotated[
        Path | None, typer.Option("--fallout", help="Write failed rows to CSV.")
    ] = None,
    db: Annotated[Path, typer.Option("--db", help="DuckDB database path.")] = DEFAULT_DB,
    username: Annotated[str | None, typer.Option(envvar="SALESFORCE_USERNAME")] = None,
    password: Annotated[str | None, typer.Option(envvar="SALESFORCE_PASSWORD")] = None,
    security_token: Annotated[
        str | None, typer.Option("--token", envvar="SALESFORCE_SECURITY_TOKEN")
    ] = None,
    domain: Annotated[str | None, typer.Option(envvar="SALESFORCE_DOMAIN")] = None,
    sandbox: Annotated[bool, typer.Option("--sandbox", help="Use test.salesforce.com.")] = False,
) -> None:
    """Apply a contact CSV plan to Salesforce (dry-run unless --apply is passed)."""
    plan = _plan_csv(csv_path, db, threshold)
    _render_plan(plan)
    if not apply:
        console.print("[yellow]Dry run — pass --apply to write to Salesforce.[/yellow]")
        return
    sf = _connect_salesforce(username, password, security_token, domain, sandbox)
    try:
        result = apply_plan(plan, sf, fallout_path=fallout)
    except ValueError as exc:
        raise _fail(str(exc), code=1) from exc
    console.print(
        f"[green]Applied: {result['created']} created, "
        f"{result['updated']} updated, {result['failed']} failed[/green]"
    )


# --------------------------------------------------------------------------
# schema
# --------------------------------------------------------------------------


def _load_schema_yaml(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        raise _fail(f"Schema file not found: {path}", code=2)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _fail(f"Invalid schema YAML in {path}: expected mapping", code=2)
    parsed: dict[str, dict[str, str]] = {}
    for table, cols in raw.items():
        if not isinstance(cols, dict):
            raise _fail(f"Invalid schema YAML in {path}: table {table!r} must map columns", code=2)
        parsed[str(table)] = {str(k): str(v) for k, v in cols.items()}
    return parsed


@schema_app.command("snapshot")
def schema_snapshot(
    output: Annotated[Path, typer.Option("--output", "-o", help="Destination YAML file.")],
    db: Annotated[Path, typer.Option("--db", help="DuckDB database path.")] = DEFAULT_DB,
) -> None:
    """Write the local mirror schema to a YAML file."""
    snapshot: dict[str, dict[str, str]] = {}
    with _open_mirror(db) as mirror:
        for table in sorted(mirror.list_tables()):
            _validate_sobject(table)
            cols = mirror.conn.execute(f"DESCRIBE {table}").fetchall()
            snapshot[table] = {str(row[0]): str(row[1]) for row in cols}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(yaml.safe_dump(snapshot, sort_keys=False), encoding="utf-8")
    console.print(f"[green]Wrote schema snapshot ({len(snapshot)} tables) to {output}[/green]")


@schema_app.command("diff")
def schema_diff(
    old_path: Annotated[Path, typer.Argument(help="Baseline schema YAML.")],
    new_path: Annotated[Path, typer.Argument(help="Target schema YAML.")],
) -> None:
    """Compare two schema YAML snapshots and report added, removed, or retyped columns."""
    old_schema = _load_schema_yaml(old_path)
    new_schema = _load_schema_yaml(new_path)

    changes: list[tuple[str, str, str]] = []
    for table in sorted(set(old_schema) | set(new_schema)):
        old_cols = old_schema.get(table, {})
        new_cols = new_schema.get(table, {})
        if table not in old_schema and not new_cols:
            changes.append(("+", table, "(table)"))
            continue
        if table not in new_schema and not old_cols:
            changes.append(("-", table, "(table)"))
            continue
        for col in sorted(set(old_cols) | set(new_cols)):
            if col not in old_cols:
                changes.append(("+", f"{table}.{col}", new_cols[col]))
            elif col not in new_cols:
                changes.append(("-", f"{table}.{col}", old_cols[col]))
            elif old_cols[col] != new_cols[col]:
                changes.append(("~", f"{table}.{col}", f"{old_cols[col]} -> {new_cols[col]}"))

    if not changes:
        console.print("[green]No schema differences.[/green]")
        return

    df = pl.DataFrame(
        {
            "Change": [c[0] for c in changes],
            "Column": [c[1] for c in changes],
            "Type": [c[2] for c in changes],
        }
    )
    _render(df, "schema diff")
    raise typer.Exit(1)


def main(argv: list[str] | None = None) -> Any:
    """Entry point used by ``[project.scripts]`` and tests."""
    return app(args=argv, prog_name="apexbridge")


if __name__ == "__main__":  # pragma: no cover
    main()
