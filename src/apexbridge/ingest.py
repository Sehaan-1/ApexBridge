"""CSV contact ingestion, normalization, dry-run planning, and Bulk 2.0 apply."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, field_validator
from rapidfuzz import fuzz

from apexbridge.crm import Contact, CRMRepository

if TYPE_CHECKING:
    from apexbridge.api import Salesforce

__all__ = [
    "ContactRow",
    "Plan",
    "PlanAction",
    "PlanRow",
    "apply_plan",
    "plan_upsert",
]

_HEADER_ALIASES: dict[str, str] = {
    "firstname": "first_name",
    "first_name": "first_name",
    "lastname": "last_name",
    "last_name": "last_name",
    "email": "email",
    "phone": "phone",
    "title": "title",
    "accountname": "account_name",
    "account_name": "account_name",
}

_SF_CONTACT_FIELDS: dict[str, str] = {
    "first_name": "FirstName",
    "last_name": "LastName",
    "email": "Email",
    "phone": "Phone",
    "title": "Title",
}


class ContactRow(BaseModel):
    """Normalized CSV row representing a contact to upsert."""

    first_name: str = ""
    last_name: str = ""
    email: str = ""
    phone: str = ""
    title: str = ""
    account_name: str = ""

    @field_validator(
        "first_name",
        "last_name",
        "email",
        "phone",
        "title",
        "account_name",
        mode="before",
    )
    @classmethod
    def _coerce_str(cls, value: object) -> str:
        if value is None:
            return ""
        return str(value)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("phone")
    @classmethod
    def _normalize_phone(cls, value: str) -> str:
        return "".join(ch for ch in value if ch.isdigit())

    @field_validator("first_name", "last_name", "title", "account_name")
    @classmethod
    def _collapse_whitespace(cls, value: str) -> str:
        return " ".join(value.split())

    @property
    def full_name(self) -> str:
        """Return normalized full name."""
        return f"{self.first_name} {self.last_name}".strip()


class PlanAction(str, Enum):
    """Action assigned to a CSV row during upsert planning."""

    CREATE = "create"
    UPDATE = "update"
    SKIP = "skip"
    REVIEW = "review"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class PlanRow:
    """One planned action for a normalized CSV contact row."""

    action: PlanAction
    row: ContactRow
    match_id: str | None = None
    reason: str = ""


@dataclass
class Plan:
    """Dry-run upsert plan produced from a CSV file."""

    rows: list[PlanRow]

    def counts(self) -> dict[str, int]:
        """Return row counts keyed by action name."""
        summary = {action.value: 0 for action in PlanAction}
        for plan_row in self.rows:
            summary[plan_row.action.value] += 1
        return summary


def _map_csv_row(raw: dict[str | None, str | None]) -> ContactRow:
    mapped: dict[str, str] = {}
    for key, value in raw.items():
        if key is None:
            continue
        normalized_key = key.strip().lower().replace(" ", "_")
        target = _HEADER_ALIASES.get(normalized_key) or _HEADER_ALIASES.get(
            normalized_key.replace("_", "")
        )
        if target is not None and (target not in mapped or not mapped[target]):
            mapped[target] = "" if value is None else value
    return ContactRow(**mapped)


def _load_all_contacts(repo: CRMRepository) -> list[Contact]:
    contacts: list[Contact] = []
    offset = 0
    page_size = 1000
    while True:
        batch = repo.list_contacts(limit=page_size, offset=offset)
        contacts.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return contacts


def plan_upsert(
    csv_path: str | Path,
    repo: CRMRepository,
    *,
    threshold: int = 85,
) -> Plan:
    """Plan creates, updates, skips, and fuzzy review matches for a contact CSV."""
    contacts = _load_all_contacts(repo)
    email_index: dict[str, Contact] = {}
    named_contacts: list[tuple[str, Contact]] = []

    for contact in contacts:
        norm_email = contact.email.strip().lower()
        if norm_email and norm_email not in email_index:
            email_index[norm_email] = contact
        full_name = " ".join(contact.full_name.split())
        if full_name:
            named_contacts.append((full_name, contact))

    planned: list[PlanRow] = []
    with Path(csv_path).open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        for raw_row in reader:
            row = _map_csv_row(raw_row)
            if not row.first_name and not row.last_name:
                planned.append(PlanRow(PlanAction.SKIP, row, None, "missing first and last name"))
                continue

            if row.email and row.email in email_index:
                matched = email_index[row.email]
                planned.append(PlanRow(PlanAction.UPDATE, row, matched.id, "exact email match"))
                continue

            best_score = 0.0
            best_contact: Contact | None = None
            row_name = row.full_name
            for candidate_name, candidate in named_contacts:
                score = float(fuzz.token_set_ratio(row_name, candidate_name))
                if score > best_score:
                    best_score = score
                    best_contact = candidate

            if best_contact is not None and best_score >= threshold:
                planned.append(
                    PlanRow(
                        PlanAction.REVIEW,
                        row,
                        best_contact.id,
                        f"fuzzy name match ({best_score:.0f}%)",
                    )
                )
            else:
                planned.append(PlanRow(PlanAction.CREATE, row, None, "no match"))

    return Plan(rows=planned)


def _row_to_sf_dict(row: ContactRow) -> dict[str, str]:
    payload: dict[str, str] = {}
    for field_name, sf_name in _SF_CONTACT_FIELDS.items():
        value = getattr(row, field_name)
        if value:
            payload[sf_name] = value
    return payload


def _format_fallout_row(record: dict[str, str], *, default_code: str) -> dict[str, str]:
    raw_error = record.get("sf__Error") or record.get("error") or record.get("Error") or ""
    if ":" in raw_error:
        code, _, message = raw_error.partition(":")
        error_code = code.strip() or default_code
        error_message = message.strip() or raw_error.strip()
    elif raw_error:
        error_code = raw_error.strip()
        error_message = raw_error.strip()
    else:
        error_code = default_code
        error_message = default_code

    original = {
        k: v for k, v in record.items() if not k.startswith("sf__") and k not in {"error", "Error"}
    }
    return {
        "original_row": json.dumps(original, sort_keys=True),
        "error_code": error_code,
        "error_message": error_message,
    }


def _execute_bulk_op(
    bulk: Any,
    operation: str,
    records: list[dict[str, str]],
) -> tuple[int, int, list[dict[str, str]]]:
    if not records:
        return 0, 0, []

    results = (
        bulk.insert(records=records) if operation == "insert" else bulk.update(records=records)
    )
    by_job: dict[str, dict[str, Any]] = {}
    for res in results:
        job_id = str(res.get("job_id") or "")
        if job_id and job_id not in by_job:
            by_job[job_id] = dict(res)

    succeeded = 0
    failed_count = 0
    fallout_rows: list[dict[str, str]] = []
    saw_ingest_rows = False

    for job_id in by_job:
        ingest_records = bulk.get_all_ingest_records(job_id)
        succ = ingest_records.get("successfulRecords") or []
        fail = ingest_records.get("failedRecords") or []
        unproc = ingest_records.get("unprocessedRecords") or []
        if succ or fail or unproc:
            saw_ingest_rows = True
        succeeded += len(succ)
        failed_count += len(fail) + len(unproc)
        for rec in fail:
            fallout_rows.append(_format_fallout_row(rec, default_code="FAILED"))
        for rec in unproc:
            fallout_rows.append(_format_fallout_row(rec, default_code="UNPROCESSED"))

    if not saw_ingest_rows:
        processed = sum(int(res.get("numberRecordsProcessed") or 0) for res in by_job.values())
        failed_count = sum(int(res.get("numberRecordsFailed") or 0) for res in by_job.values())
        succeeded = max(0, processed - failed_count)

    return succeeded, failed_count, fallout_rows


def apply_plan(
    plan: Plan,
    sf: Salesforce,
    sobject: str = "Contact",
    *,
    fallout_path: str | Path | None = None,
) -> dict[str, int]:
    """Execute a dry-run Plan against Salesforce via Bulk 2.0.

    Raises ``ValueError`` if any row in the plan requires review or if an
    update row has no ``match_id``.
    """
    review_rows = sum(1 for item in plan.rows if item.action is PlanAction.REVIEW)
    if review_rows:
        raise ValueError(
            f"Plan contains {review_rows} row(s) requiring review; resolve before applying."
        )

    insert_records: list[dict[str, str]] = []
    update_records: list[dict[str, str]] = []

    for item in plan.rows:
        if item.action is PlanAction.CREATE:
            insert_records.append(_row_to_sf_dict(item.row))
        elif item.action is PlanAction.UPDATE:
            if not item.match_id:
                raise ValueError("UPDATE row is missing match_id.")
            update_records.append({"Id": item.match_id, **_row_to_sf_dict(item.row)})

    bulk = getattr(sf.bulk2, sobject)
    created, ins_failed, ins_fallout = _execute_bulk_op(bulk, "insert", insert_records)
    updated, upd_failed, upd_fallout = _execute_bulk_op(bulk, "update", update_records)
    all_fallout = ins_fallout + upd_fallout

    if fallout_path is not None:
        out_path = Path(fallout_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(
                handle, fieldnames=["original_row", "error_code", "error_message"]
            )
            writer.writeheader()
            writer.writerows(all_fallout)

    return {"created": created, "updated": updated, "failed": ins_failed + upd_failed}
