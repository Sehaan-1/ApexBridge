# Changelog

All notable changes to ApexBridge are documented in this file.

## [0.1.0] - 2026-11-28

### Added
- **Phase 1 Salesforce client (`apexbridge`)**:
  - `SalesforceLogin` supporting direct session/URL, OAuth2 password, JWT bearer (`PyJWT[crypto]`), and OAuth2 client-credentials flows with SSRF-safe URL validation (`_urls.py`) and redirect blocking.
  - `Salesforce` and `SFType` providing SObject CRUD, `describe`, `describe_layout`, `updated`, `deleted`, `apexecute`, transient 5xx/429 retries on idempotent verbs (`tenacity`), and `Salesforce.last_headers` capture for `Sforce-Limit-Info`.
  - SOQL/SOSL engine (`format_soql`, `format_external_id`, `query`, `query_all`, `query_all_iter`, `query_more`, `search`, `quick_search`) with same-instance pagination guardrails.
  - Bulk API 2.0 (`SFBulk2Type`) with constant-memory CSV batching, bounded concurrent uploads, exponential-backoff polling, streaming query downloads, and row-level fallout retrieval.
  - Metadata API (`SFMetadataApi`, `SFMdapiType`, `MetadataType`) using a bundled WSDL with `zeep` plus `deploy` and `check_deploy_status`.
  - Typed exception hierarchy (`SalesforceError` and seven subclasses) and `py.typed` marker.
- **Phase 2 personal CRM workbench**:
  - `LocalMirror` (`mirror.py`) backed by DuckDB and Polars with schema-drift tolerance, per-row `_raw` JSON storage, `_sync_state` watermarks, incremental `updated()`/`deleted()` sync, `_api_usage` accounting, and `LocalMirror.status()`.
  - CRM domain models and DuckDB repository (`crm.py`: `Contact`, `Company`, `Interaction`, `Application`, `FollowUp`, `CRMRepository`, and `list_stale_contacts`).
  - CSV ingestion pipeline (`ingest.py`: `ContactRow` normalisation, `Plan`, `PlanAction`, `PlanRow`, `plan_upsert` with `rapidfuzz` review bands, and `apply_plan` via `sf.bulk2` with fallout CSV output).
  - `apexbridge` CLI (`cli.py`) via `typer` and `rich`: `version`, `query`, `sync`, `export`, `stale`, `contacts`, `companies`, `pipeline`, `ingest plan|apply`, and `schema snapshot|diff`.
  - Dev-org seed script (`scripts/seed_dev_org.py`) gated by `--yes`.

### Changed
- Delivered the Phase 2 workbench in a flat package layout (`src/apexbridge/{mirror,crm,ingest,cli}.py`) rather than an `apexbridge.workbench` subpackage, while preserving the one-way dependency rule from workbench modules to Phase 1 library modules.
- `apexbridge query` runs local DuckDB SQL directly against the offline mirror (deliberate deviation from the original parameterised-SOQL note in the roadmap).
- Raised the test coverage floor (`fail_under`) in `pyproject.toml` to 95% and adopted local quality gates (`ruff check`, `ruff format --check`, `mypy --strict`, `pytest --cov`) as the merge authority while GitHub Actions is disabled.

### Fixed
- Tolerated Salesforce schema drift during `LocalMirror.sync_object` by adding missing CSV columns (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`) and migrating legacy tables to include `_raw`.
- Propagated Salesforce record deletions during incremental sync and rejected ambiguous combinations of `--soql` with `incremental=True`.
- Enforced dry-run by default on `apexbridge ingest apply` (requiring `--apply` to write) and blocked `apply_plan` from writing unresolved `REVIEW` rows.

### Known limitations
- **Live-org sync unverified:** `apexbridge sync`, `LocalMirror.sync_object`, `apply_plan`, and `scripts/seed_dev_org.py` have been verified with mocked HTTP/client responses and local DuckDB, not against a live Salesforce Developer Edition org.
- **Metadata API SOAP paths unverified:** `SFMetadataApi` SOAP/zeep calls have been verified with mocked services and bundled WSDL parsing, not against a live Salesforce org.
- **GitHub Actions disabled:** Account-level billing/spending-limit restrictions prevent GitHub Actions workflows from running; automated multi-version CI matrix runs on Python 3.10–3.13 have not run on GitHub.
- **Local DuckDB SQL surface:** `LocalMirror.query` and `apexbridge query` intentionally accept arbitrary SQL against the local DuckDB file.
