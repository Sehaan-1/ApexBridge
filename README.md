# ApexBridge

A typed, security-hardened Salesforce client for Python — and a personal CRM
workbench built on top of it.

ApexBridge is delivered in two phases:

1. **Phase 1 — the base.** A slice-by-slice rebuild of the useful public surface
   of [`simple-salesforce`](https://github.com/simple-salesforce/simple-salesforce):
   authentication, SObject CRUD, SOQL/SOSL, Bulk API 2.0, and the Metadata API.
2. **Phase 2 — the product.** A local-first career and network workbench on the
   same client: an incremental offline mirror, CSV dedupe with dry-run bulk
   upserts, and an interactive terminal UI with follow-up alerts and schema drift
   detection.

Every slice ships as one PR that keeps `main` linted, typed, and tested.

## Status

| PR | Slice | State |
| --- | --- | --- |
| #1 | Repo & toolchain scaffold, exception hierarchy | merged |
| #2 | Authentication & session layer | merged |
| #3 | Core client, SObject CRUD, request hardening | merged |
| #4 | SOQL/SOSL engine and safe formatting | merged |
| #5 | Bulk API 2.0 | merged |
| #6 | Metadata & org describe | merged |
| #7 | Incremental local mirror (`mirror.py`) | merged |
| #8 | CRM domain model & CSV ingest pipeline (`crm.py`, `ingest.py`) | merged |
| #9 | CLI, stale-contact radar & schema diff (`cli.py`) | merged |
| #10 | Dev-org seed script, docs reconciliation & `0.1.0` release | merged |

The full breakdown, including the libraries adopted per slice and the Phase 2
use-case options, lives in [`docs/ROADMAP.md`](docs/ROADMAP.md).

## Authentication

`SalesforceLogin` covers the four flows most orgs use. The direct flow makes no
network call, which makes it the right one for tests and for token handoff from
another process.

```python
from apexbridge import SalesforceLogin

# 1. Existing session: no network call
login = SalesforceLogin(instance_url="https://acme.my.salesforce.com", session_id="00D...!AQ4AQ")

# 2. Connected-app password flow (add domain="test" for sandbox)
login = SalesforceLogin(
    username="me@example.com",
    password="...",
    security_token="...",
    consumer_key="...",
    consumer_secret="...",
)

# 3. JWT bearer: no stored password, signs a short-lived assertion
login = SalesforceLogin(
    username="me@example.com",
    consumer_key="...",
    consumer_secret="...",
    privatekey_file="server.key",
)

# 4. OAuth2 client credentials
login = SalesforceLogin(consumer_key="...", consumer_secret="...")

login.instance_url  # https://acme.my.salesforce.com
login.session_id  # access token
```

`domain` accepts `"login"`, `"test"`, a My Domain label (`"acme"` expands to
`acme.my.salesforce.com`), or a full Salesforce host. Instance URLs are
canonicalised and rejected unless they are HTTPS, on a Salesforce-owned domain,
and free of paths, ports, query strings, and embedded credentials. Token
requests never follow redirects, so credentials cannot be replayed to another
host. Keep credentials in environment variables or an untracked `.env`.


## Core client

```python
from apexbridge import Salesforce

sf = Salesforce(instance_url="https://acme.my.salesforce.com", session_id="00D...!AQ4AQ")

account = sf.Account.create({"Name": "Acme"})
sf.Account.update(account["id"], {"Industry": "Software"})
record = sf.Account.get(account["id"])
sf.Account.delete(account["id"])
```

`Salesforce.from_login(login)` reuses a completed `SalesforceLogin` session and
headers. Every request URL is rebuilt from the instance URL, record IDs are
validated before they become path segments, and redirects are never followed.
Transient 5xx and 429 responses are retried only for idempotent methods, so a
create is never duplicated by the retry policy.

## Queries

```python
from apexbridge import format_soql

result = sf.query(format_soql("SELECT Id, Name FROM Account WHERE Name = {name}", name="Acme"))
for record in sf.query_all_iter("SELECT Id FROM Contact"):
    ...
records = sf.query_all("SELECT Id FROM Contact")
```

`format_soql` quotes and escapes values by type; `{value:like}` escapes LIKE
wildcards and `{value:literal}` injects a trusted fragment raw. `query_more`
accepts only same-instance `/services/data/` paths, so a pagination URL cannot
redirect the session token.

## Bulk 2.0

```python
# Constant-memory CSV ingest with auto-batching and parallel uploads
sf.bulk2.Account.insert(
    records=[{"Name": "Acme"}, {"Name": "Globex"}], batch_size=10000, concurrency=5
)

# Streaming query results to files (avoids loading all data in memory)
for result_file in sf.bulk2.Account.download("SELECT Id, Name FROM Account", "/tmp/out"):
    process(result_file["file"])

# Per-batch fallout preserved row-for-row
results = sf.bulk2.Account.get_all_ingest_records(job_id)
```

Every job URL is rebuilt from the authenticated instance URL. CSV is generated
with the stdlib `csv` module. `tenacity` drives bounded exponential-backoff
polling; `concurrent.futures` runs batch uploads in parallel. Fallout CSVs
preserve the original row alongside Salesforce error codes.

## Workbench CLI

After `uv sync`, the `apexbridge` console script gives an offline-first CRM
workbench over the local DuckDB mirror. Only `sync` and `ingest apply --apply`
talk to Salesforce.

```bash
# Pull SObjects into the mirror (credentials from env)
export SALESFORCE_USERNAME=me@example.com
export SALESFORCE_PASSWORD=... SALESFORCE_SECURITY_TOKEN=...
apexbridge sync Contact Account --db workbench.duckdb

# Offline: contacts, companies, pipeline, follow-ups, stale radar
apexbridge contacts add --first Grace --last Hopper --email grace@example.com
apexbridge contacts search hopper
apexbridge companies add --name Globex --industry Manufacturing
apexbridge pipeline add --role "Staff Engineer" --stage applied
apexbridge pipeline radar
apexbridge pipeline summary
apexbridge stale --days 30

# CSV dedupe & bulk upsert (dry-run by default; --apply writes to Salesforce)
apexbridge ingest plan contacts.csv --db workbench.duckdb
apexbridge ingest apply contacts.csv --apply --fallout fallout.csv --db workbench.duckdb

# Schema snapshots, ad-hoc local SQL, and exports over the mirror
apexbridge schema snapshot --output schema.yaml --db workbench.duckdb
apexbridge schema diff old.yaml schema.yaml
apexbridge query "SELECT Stage, COUNT(*) FROM Application GROUP BY Stage"
apexbridge export Contact --output contacts.csv
```

Every command accepts `--db`; the default is `apexbridge.duckdb` in the current
directory. A helper script `scripts/seed_dev_org.py` (dry-run by default; pass
`--yes` to write) can populate a Developer Edition org with sample records.

## Development

Requires [uv](https://docs.astral.sh/uv/) and Python 3.10+.

```bash
uv sync
uv run ruff check .
uv run ruff format --check src tests scripts
uv run mypy .
uv run pytest -q --cov --cov-report=term-missing
```

## Layout

```text
src/apexbridge/
  api.py, bulk2.py, exceptions.py, format.py, login.py, metadata.py, _urls.py  # Phase 1 library
  mirror.py, crm.py, ingest.py, cli.py                                         # Phase 2 workbench
scripts/seed_dev_org.py  # dev-org sample data seeder (--yes gate)
tests/                   # pytest suite, one file per module
docs/ROADMAP.md          # slice plan and library decisions
docs/adr/                # architecture decision records
CHANGELOG.md             # release history
```

## Principles

- **Adopt before building.** Auth signing, retries, CSV streaming, CLI parsing,
  and local analytics use proven libraries; only Salesforce-specific glue is
  written here.
- **One direction of dependency.** The workbench imports the client's public
  API. The client never imports the workbench.
- **No request leaves the authenticated org.** Every session-bearing URL is
  rebuilt from the validated instance URL, never from user-supplied paths.
- **Secrets stay out of the repo.** Credentials come from environment variables
  or an untracked `.env`; tokens are never logged.
