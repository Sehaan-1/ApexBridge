"""CSV contact ingestion, normalization, dry-run planning, and Bulk 2.0 apply."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, field_validator
from rapidfuzz import fuzz

from apexbridge.crm import Contact, CRMRepository

__all__ = [
    "ContactRow",
    "Plan",
    "PlanAction",
    "PlanRow",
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
