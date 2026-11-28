# ApexBridge

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Salesforce REST v62.0](https://img.shields.io/badge/Salesforce-REST%20%C2%B7%20Apex%20%C2%B7%20SOQL-00A1E0?style=flat-square&logo=salesforce&logoColor=white)
![OAuth 2.0 & Connected Apps](https://img.shields.io/badge/Auth-OAuth%202.0%20%C2%B7%20JWT%20%C2%B7%20Connected%20Apps-2EA44F?style=flat-square)
![Typed PEP 561](https://img.shields.io/badge/Typing-mypy%20strict%20%C2%B7%20PEP%20561-1f6feb?style=flat-square)
![JSON & DuckDB](https://img.shields.io/badge/Data-JSON%20%C2%B7%20DuckDB%20%C2%B7%20Polars-FF6F00?style=flat-square)

A typed, security-hardened **Python** client for **Salesforce REST APIs**, **Apex** REST endpoints, **SOQL/SOSL**, **Bulk API 2.0**, and **Connected App OAuth** flows — paired with an offline-first CRM workbench built on top.

Every call parses **JSON** responses into typed Python structures while enforcing strict Salesforce instance-URL validation, redirect blocking, path-segment checks, and idempotent retries.

## Use Case

1. **Salesforce Integration Library (Phase 1)** — A standalone Python client covering Connected App **OAuth** flows, SObject CRUD via **Salesforce REST APIs**, custom **Apex** endpoint invocation (`/apexrest/`), injection-safe **SOQL** queries, **Bulk 2.0** CSV streaming, and SOAP **Metadata API** deploys.
2. **Personal Career & Network CRM Workbench (Phase 2)** — An offline-first CLI built for solo job-search pipeline tracking and network upkeep against a Salesforce Developer Edition org:
   - **Offline SObject mirror:** Syncs `Contact`/`Account` records and raw **JSON** payloads incrementally into DuckDB + Polars for instant local SQL queries and CSV/Parquet exports.
   - **Pipeline & relationship radar:** Logs outreach interactions, tracks application stages (`researching` → `applied` → `phone_screen` → `technical_interview` → `onsite_interview` → `offer`), flags overdue follow-ups, and surfaces stale contacts.
   - **Safe bulk CSV imports:** Deduplicates messy contact CSVs via `rapidfuzz`, previews creates/updates/ambiguous `REVIEW` rows in dry-run mode, and runs Bulk 2.0 upserts with fallout CSVs only on `--apply`.

## Architecture

```mermaid
flowchart LR
    subgraph WB["Use Case: Offline CRM Workbench"]
        CLI["Typer CLI (apexbridge)"]
        CRM["Pipeline & Fuzzy CSV Ingest"]
        MIR["DuckDB + Polars Mirror"]
        CLI --> CRM --> MIR
    end

    subgraph LIB["Python Client Library"]
        AUTH["SalesforceLogin - OAuth & JWT"]
        REST["Salesforce REST · Apex · SOQL"]
        BULK["Bulk API 2.0 & Metadata"]
        AUTH --> REST --> BULK
    end

    subgraph SF["Salesforce Org"]
        TOKEN["/services/oauth2/token"]
        DATA["/services/data/v62.0/"]
        APEX["/apexrest/* JSON APIs"]
    end

    MIR -->|"sync & upsert"| REST
    AUTH -->|"Connected App HTTPS"| TOKEN
    REST -->|"REST / SOQL JSON"| DATA
    REST -->|"apexecute()"| APEX
```

## OAuth & Connected Apps

`SalesforceLogin` supports four authentication flows, never follows redirects on token requests, and validates that every `instance_url` is HTTPS on a Salesforce-owned domain:

```python
from apexbridge import SalesforceLogin

# 1. Connected App OAuth2 password flow (use domain="test" for sandboxes)
login = SalesforceLogin(
    username="me@example.com",
    password="...",
    security_token="...",
    consumer_key="...",
    consumer_secret="...",
)

# 2. Connected App JWT bearer flow (signed assertion, no stored password)
login = SalesforceLogin(
    username="me@example.com",
    consumer_key="...",
    consumer_secret="...",
    privatekey_file="server.key",
)

# 3. OAuth2 client-credentials flow  |  4. Direct session (no network call)
login = SalesforceLogin(consumer_key="...", consumer_secret="...")
login = SalesforceLogin(instance_url="https://acme.my.salesforce.com", session_id="00D...!AQ4AQ")
```

## REST APIs, Apex & SOQL

```mermaid
sequenceDiagram
    participant App as Python App
    participant Auth as SalesforceLogin
    participant SF as Salesforce Org
    App->>Auth: Connected App key/secret or JWT
    Auth->>SF: POST /services/oauth2/token
    SF-->>Auth: JSON (access_token, instance_url)
    App->>SF: GET /services/data/v62.0/query/?q=SOQL
    SF-->>App: JSON (records, nextRecordsUrl)
    App->>SF: POST /services/data/v62.0/apexrest/cases/close (JSON)
    SF-->>App: JSON Apex response
```

```python
from apexbridge import Salesforce, format_soql

sf = Salesforce.from_login(login)  # Reuses validated session & OAuth bearer header

# SObject REST CRUD (JSON request/response)
account = sf.Account.create({"Name": "Acme"})
sf.Account.update(account["id"], {"Industry": "Software"})
record = sf.Account.get(account["id"])

# Custom Apex REST endpoint (/services/data/v62.0/apexrest/cases/close)
apex_result = sf.apexecute("cases/close", data={"caseId": "500xx000000b9xyz"}, method="POST")

# Parameterized SOQL & safe same-instance JSON pagination
soql = format_soql("SELECT Id, Name FROM Account WHERE Name = {name}", name="Acme")
page = sf.query(soql)
all_contacts = list(sf.query_all_iter("SELECT Id, Email FROM Contact"))

# Bulk API 2.0 constant-memory upload & streaming query download
sf.bulk2.Account.insert(
    records=[{"Name": "Acme"}, {"Name": "Globex"}], batch_size=10000, concurrency=5
)
for part in sf.bulk2.Account.download("SELECT Id, Name FROM Account", "/tmp/out"):
    process(part["file"])
```

- **Request hardening:** Record IDs, SObject names, Apex paths, and `query_more` pagination paths are validated before building URLs; redirects are rejected; only idempotent verbs (`GET`, `HEAD`, `PUT`, `PATCH`, `DELETE`) retry on `429`/`5xx`.

## Workbench CLI

Only `sync` and `ingest apply --apply` contact Salesforce; every other command runs offline against DuckDB (`--db`, default `apexbridge.duckdb`).

```bash
# Sync Salesforce SObjects into the local DuckDB mirror (stores typed columns + _raw JSON)
export SALESFORCE_USERNAME=me@example.com SALESFORCE_PASSWORD=... SALESFORCE_SECURITY_TOKEN=...
apexbridge sync Contact Account --db workbench.duckdb

# Offline CRM: contacts, companies, job-application pipeline, follow-ups, stale radar
apexbridge contacts add --first Grace --last Hopper --email grace@example.com
apexbridge pipeline add --role "Staff Engineer" --stage applied
apexbridge pipeline radar
apexbridge stale --days 30

# CSV fuzzy dedupe & Bulk 2.0 upsert (dry-run by default; --apply writes to Salesforce)
apexbridge ingest plan contacts.csv --db workbench.duckdb
apexbridge ingest apply contacts.csv --apply --fallout fallout.csv --db workbench.duckdb

# Local SQL analytics, schema drift checks, and exports
apexbridge query "SELECT Stage, COUNT(*) FROM Application GROUP BY Stage"
apexbridge schema snapshot --output schema.yaml && apexbridge schema diff old.yaml schema.yaml
apexbridge export Contact --output contacts.csv
```

`scripts/seed_dev_org.py` (dry-run unless `--yes` is passed) seeds a Developer Edition org with sample `Account` and `Contact` records.

## Development & Layout

Requires [uv](https://docs.astral.sh/uv/) and Python 3.10+.

```bash
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy .
uv run pytest -q --cov --cov-report=term-missing
```

```text
src/apexbridge/
  login.py, api.py, format.py, bulk2.py, metadata.py, exceptions.py, _urls.py  # Phase 1 Salesforce client
  mirror.py, crm.py, ingest.py, cli.py                                         # Phase 2 CRM workbench
scripts/seed_dev_org.py   # Dev-org sample seeder (--yes gate)
```

## Design Principles

- **One-way dependency:** The CRM workbench imports the public client API; the client never imports workbench or analytics packages.
- **Org isolation & secret hygiene:** Every session-bearing URL is rebuilt from the validated instance URL; credentials stay in env vars or an untracked `.env` and are never logged.
- **Adopt proven primitives:** `PyJWT`, `pydantic`, `tenacity`, `zeep`, `duckdb`, `polars`, `rapidfuzz`, and `typer`/`rich` handle heavy lifting while security boundaries stay explicit.
