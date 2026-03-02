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
| #1 | Repo & toolchain scaffold, exception hierarchy | in review |
| #2 | Authentication & session layer | planned |
| #3 | Core client, SObject CRUD, request hardening | planned |
| #4 | SOQL/SOSL engine and safe formatting | planned |
| #5 | Bulk API 2.0 | planned |
| #6 | Metadata & org describe | planned |
| #7 | Incremental local mirror | planned |
| #8 | CSV dedupe & bulk upsert pipeline | planned |
| #9 | CLI, health and follow-up radar | planned |

The full breakdown, including the libraries adopted per slice and the Phase 2
use-case options, lives in [`docs/ROADMAP.md`](docs/ROADMAP.md).

## Development

Requires [uv](https://docs.astral.sh/uv/) and Python 3.10+.

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest -q --cov --cov-report=term-missing
```

## Layout

```text
src/apexbridge/        # Phase 1 library (public, typed, zero hidden globals)
src/apexbridge/workbench/  # Phase 2 product layer (added from PR #7)
tests/                 # pytest suite, one file (or package) per slice
docs/ROADMAP.md        # slice plan and library decisions
docs/adr/              # architecture decision records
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
