"""CRM domain models for Personal Career & Network CRM.

Models map to LocalMirror tables and provide typed access to CRM data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from apexbridge.mirror import LocalMirror

__all__ = [
    "Application",
    "ApplicationStage",
    "CRMRepository",
    "Company",
    "Contact",
    "FollowUp",
    "Interaction",
    "InteractionType",
]


class InteractionType(str, Enum):
    """Types of interactions with contacts."""

    EMAIL = "email"
    CALL = "call"
    MEETING = "meeting"
    LINKEDIN = "linkedin"
    REFERRAL = "referral"
    OTHER = "other"


class ApplicationStage(str, Enum):
    """Job application stages."""

    RESEARCHING = "researching"
    APPLIED = "applied"
    PHONE_SCREEN = "phone_screen"
    TECHNICAL_INTERVIEW = "technical_interview"
    ONSITE_INTERVIEW = "onsite_interview"
    OFFER = "offer"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


@dataclass(slots=True)
class Contact:
    """A person in the network."""

    id: str = field(default_factory=lambda: f"ctc_{uuid4().hex[:12]}")
    first_name: str = ""
    last_name: str = ""
    email: str = ""
    phone: str = ""
    linkedin_url: str = ""
    title: str = ""
    company_id: str = ""
    notes: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def to_row(self) -> dict[str, Any]:
        return {
            "Id": self.id,
            "FirstName": self.first_name,
            "LastName": self.last_name,
            "Email": self.email,
            "Phone": self.phone,
            "LinkedInUrl": self.linkedin_url,
            "Title": self.title,
            "CompanyId": self.company_id,
            "Notes": self.notes,
            "CreatedAt": self.created_at.isoformat(),
            "UpdatedAt": self.updated_at.isoformat(),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Contact:
        return cls(
            id=row.get("Id", ""),
            first_name=row.get("FirstName", ""),
            last_name=row.get("LastName", ""),
            email=row.get("Email", ""),
            phone=row.get("Phone", ""),
            linkedin_url=row.get("LinkedInUrl", ""),
            title=row.get("Title", ""),
            company_id=row.get("CompanyId", ""),
            notes=row.get("Notes", ""),
            created_at=datetime.fromisoformat(row["CreatedAt"])
            if row.get("CreatedAt")
            else datetime.now(),
            updated_at=datetime.fromisoformat(row["UpdatedAt"])
            if row.get("UpdatedAt")
            else datetime.now(),
        )


@dataclass(slots=True)
class Company:
    """A company/organization."""

    id: str = field(default_factory=lambda: f"cmp_{uuid4().hex[:12]}")
    name: str = ""
    domain: str = ""
    industry: str = ""
    size: str = ""
    location: str = ""
    linkedin_url: str = ""
    notes: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)

    def to_row(self) -> dict[str, Any]:
        return {
            "Id": self.id,
            "Name": self.name,
            "Domain": self.domain,
            "Industry": self.industry,
            "Size": self.size,
            "Location": self.location,
            "LinkedInUrl": self.linkedin_url,
            "Notes": self.notes,
            "CreatedAt": self.created_at.isoformat(),
            "UpdatedAt": self.updated_at.isoformat(),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Company:
        return cls(
            id=row.get("Id", ""),
            name=row.get("Name", ""),
            domain=row.get("Domain", ""),
            industry=row.get("Industry", ""),
            size=row.get("Size", ""),
            location=row.get("Location", ""),
            linkedin_url=row.get("LinkedInUrl", ""),
            notes=row.get("Notes", ""),
            created_at=datetime.fromisoformat(row["CreatedAt"])
            if row.get("CreatedAt")
            else datetime.now(),
            updated_at=datetime.fromisoformat(row["UpdatedAt"])
            if row.get("UpdatedAt")
            else datetime.now(),
        )


@dataclass(slots=True)
class Interaction:
    """An interaction with a contact."""

    id: str = field(default_factory=lambda: f"int_{uuid4().hex[:12]}")
    contact_id: str = ""
    type: InteractionType = InteractionType.OTHER
    subject: str = ""
    body: str = ""
    occurred_at: datetime = field(default_factory=datetime.now)
    created_at: datetime = field(default_factory=datetime.now)

    def to_row(self) -> dict[str, Any]:
        return {
            "Id": self.id,
            "ContactId": self.contact_id,
            "Type": self.type.value,
            "Subject": self.subject,
            "Body": self.body,
            "OccurredAt": self.occurred_at.isoformat(),
            "CreatedAt": self.created_at.isoformat(),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Interaction:
        return cls(
            id=row.get("Id", ""),
            contact_id=row.get("ContactId", ""),
            type=InteractionType(row.get("Type", "other")),
            subject=row.get("Subject", ""),
            body=row.get("Body", ""),
            occurred_at=datetime.fromisoformat(row["OccurredAt"])
            if row.get("OccurredAt")
            else datetime.now(),
            created_at=datetime.fromisoformat(row["CreatedAt"])
            if row.get("CreatedAt")
            else datetime.now(),
        )


@dataclass(slots=True)
class Application:
    """A job application."""

    id: str = field(default_factory=lambda: f"app_{uuid4().hex[:12]}")
    company_id: str = ""
    contact_id: str = ""
    role: str = ""
    stage: ApplicationStage = ApplicationStage.RESEARCHING
    source: str = ""
    applied_at: datetime | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    notes: str = ""
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)

    def to_row(self) -> dict[str, Any]:
        return {
            "Id": self.id,
            "CompanyId": self.company_id,
            "ContactId": self.contact_id,
            "Role": self.role,
            "Stage": self.stage.value,
            "Source": self.source,
            "AppliedAt": self.applied_at.isoformat() if self.applied_at else "",
            "SalaryMin": str(self.salary_min) if self.salary_min is not None else "",
            "SalaryMax": str(self.salary_max) if self.salary_max is not None else "",
            "Notes": self.notes,
            "CreatedAt": self.created_at.isoformat(),
            "UpdatedAt": self.updated_at.isoformat(),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Application:
        return cls(
            id=row.get("Id", ""),
            company_id=row.get("CompanyId", ""),
            contact_id=row.get("ContactId", ""),
            role=row.get("Role", ""),
            stage=ApplicationStage(row.get("Stage", "researching")),
            source=row.get("Source", ""),
            applied_at=datetime.fromisoformat(row["AppliedAt"]) if row.get("AppliedAt") else None,
            salary_min=int(row["SalaryMin"]) if row.get("SalaryMin") else None,
            salary_max=int(row["SalaryMax"]) if row.get("SalaryMax") else None,
            notes=row.get("Notes", ""),
            created_at=datetime.fromisoformat(row["CreatedAt"])
            if row.get("CreatedAt")
            else datetime.now(),
            updated_at=datetime.fromisoformat(row["UpdatedAt"])
            if row.get("UpdatedAt")
            else datetime.now(),
        )


@dataclass(slots=True)
class FollowUp:
    """A follow-up reminder/task."""

    id: str = field(default_factory=lambda: f"fu_{uuid4().hex[:12]}")
    contact_id: str = ""
    application_id: str = ""
    due_at: datetime = field(default_factory=datetime.now)
    subject: str = ""
    body: str = ""
    completed: bool = False
    completed_at: datetime | None = None
    created_at: datetime = field(default_factory=datetime.now)

    def to_row(self) -> dict[str, Any]:
        return {
            "Id": self.id,
            "ContactId": self.contact_id,
            "ApplicationId": self.application_id,
            "DueAt": self.due_at.isoformat(),
            "Subject": self.subject,
            "Body": self.body,
            "Completed": "true" if self.completed else "false",
            "CompletedAt": self.completed_at.isoformat() if self.completed_at else "",
            "CreatedAt": self.created_at.isoformat(),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> FollowUp:
        return cls(
            id=row.get("Id", ""),
            contact_id=row.get("ContactId", ""),
            application_id=row.get("ApplicationId", ""),
            due_at=datetime.fromisoformat(row["DueAt"]) if row.get("DueAt") else datetime.now(),
            subject=row.get("Subject", ""),
            body=row.get("Body", ""),
            completed=row.get("Completed", "false").lower() == "true",
            completed_at=datetime.fromisoformat(row["CompletedAt"])
            if row.get("CompletedAt")
            else None,
            created_at=datetime.fromisoformat(row["CreatedAt"])
            if row.get("CreatedAt")
            else datetime.now(),
        )


# Table schemas for LocalMirror
CONTACT_COLUMNS = [
    "Id",
    "FirstName",
    "LastName",
    "Email",
    "Phone",
    "LinkedInUrl",
    "Title",
    "CompanyId",
    "Notes",
    "CreatedAt",
    "UpdatedAt",
]
COMPANY_COLUMNS = [
    "Id",
    "Name",
    "Domain",
    "Industry",
    "Size",
    "Location",
    "LinkedInUrl",
    "Notes",
    "CreatedAt",
    "UpdatedAt",
]
INTERACTION_COLUMNS = [
    "Id",
    "ContactId",
    "Type",
    "Subject",
    "Body",
    "OccurredAt",
    "CreatedAt",
]
APPLICATION_COLUMNS = [
    "Id",
    "CompanyId",
    "ContactId",
    "Role",
    "Stage",
    "Source",
    "AppliedAt",
    "SalaryMin",
    "SalaryMax",
    "Notes",
    "CreatedAt",
    "UpdatedAt",
]
FOLLOWUP_COLUMNS = [
    "Id",
    "ContactId",
    "ApplicationId",
    "DueAt",
    "Subject",
    "Body",
    "Completed",
    "CompletedAt",
    "CreatedAt",
]


class CRMRepository:
    """Repository for CRM domain models backed by LocalMirror."""

    def __init__(self, mirror: LocalMirror) -> None:
        self.mirror = mirror
        self._ensure_tables()

    def _ensure_tables(self) -> None:
        self.mirror.ensure_table("Contact", CONTACT_COLUMNS)
        self.mirror.ensure_table("Company", COMPANY_COLUMNS)
        self.mirror.ensure_table("Interaction", INTERACTION_COLUMNS)
        self.mirror.ensure_table("Application", APPLICATION_COLUMNS)
        self.mirror.ensure_table("FollowUp", FOLLOWUP_COLUMNS)

    # Contact CRUD
    def create_contact(self, contact: Contact) -> Contact:
        row = contact.to_row()
        cols = ", ".join(row.keys())
        placeholders = ", ".join(["?"] * len(row))
        self.mirror.conn.executemany(
            f"INSERT INTO Contact ({cols}) VALUES ({placeholders})",  # noqa: S608
            [tuple(row.values())],
        )
        return contact

    def get_contact(self, contact_id: str) -> Contact | None:
        df = self.mirror.query(f"SELECT * FROM Contact WHERE Id = '{contact_id}'")  # noqa: S608
        if df.is_empty():
            return None
        return Contact.from_row(df.row(0, named=True))

    def update_contact(self, contact: Contact) -> Contact:
        contact.updated_at = datetime.now()
        row = contact.to_row()
        set_clause = ", ".join(f"{k} = ?" for k in row if k != "Id")
        values = [v for k, v in row.items() if k != "Id"]
        values.append(contact.id)
        self.mirror.conn.execute(
            f"UPDATE Contact SET {set_clause} WHERE Id = ?",  # noqa: S608
            values,
        )
        return contact

    def delete_contact(self, contact_id: str) -> bool:
        # DuckDB 1.x (resolved on Python 3.10) reports rowcount=-1 for DELETE,
        # so check existence instead of relying on the cursor rowcount.
        exists = self.mirror.conn.execute(
            "SELECT 1 FROM Contact WHERE Id = ?", [contact_id]
        ).fetchone()
        if exists is None:
            return False
        self.mirror.conn.execute("DELETE FROM Contact WHERE Id = ?", [contact_id])
        return True

    def list_contacts(
        self, company_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> list[Contact]:
        sql = "SELECT * FROM Contact"
        params: list[Any] = []
        if company_id:
            sql += " WHERE CompanyId = ?"
            params.append(company_id)
        sql += " ORDER BY CreatedAt DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        df = self.mirror.query(sql, params)
        return [Contact.from_row(row) for row in df.iter_rows(named=True)]

    def search_contacts(self, query: str, limit: int = 50) -> list[Contact]:
        sql = """
            SELECT * FROM Contact
            WHERE FirstName ILIKE ? OR LastName ILIKE ? OR Email ILIKE ? OR Title ILIKE ?
            ORDER BY CreatedAt DESC LIMIT ?
        """
        param = f"%{query}%"
        df = self.mirror.query(sql, [param, param, param, param, limit])
        return [Contact.from_row(row) for row in df.iter_rows(named=True)]

    def list_stale_contacts(self, days: int = 30, *, limit: int = 50) -> list[Contact]:
        """Return contacts with no interaction within the last ``days`` days, oldest first."""
        if days < 0:
            raise ValueError("days must be non-negative")
        sql = """
            SELECT c.* FROM Contact c
            LEFT JOIN Interaction i
                ON i.ContactId = c.Id
                AND TRY_CAST(i.OccurredAt AS TIMESTAMP) >= LOCALTIMESTAMP - (? * INTERVAL 1 DAY)
            WHERE i.Id IS NULL
            ORDER BY TRY_CAST(c.CreatedAt AS TIMESTAMP) ASC NULLS LAST, c.Id ASC
            LIMIT ?
        """
        df = self.mirror.query(sql, [days, limit])
        return [Contact.from_row(row) for row in df.iter_rows(named=True)]

    # Company CRUD
    def create_company(self, company: Company) -> Company:
        row = company.to_row()
        cols = ", ".join(row.keys())
        placeholders = ", ".join(["?"] * len(row))
        self.mirror.conn.executemany(
            f"INSERT INTO Company ({cols}) VALUES ({placeholders})",  # noqa: S608
            [tuple(row.values())],
        )
        return company

    def get_company(self, company_id: str) -> Company | None:
        df = self.mirror.query(f"SELECT * FROM Company WHERE Id = '{company_id}'")  # noqa: S608
        if df.is_empty():
            return None
        return Company.from_row(df.row(0, named=True))

    def update_company(self, company: Company) -> Company:
        company.updated_at = datetime.now()
        row = company.to_row()
        set_clause = ", ".join(f"{k} = ?" for k in row if k != "Id")
        values = [v for k, v in row.items() if k != "Id"]
        values.append(company.id)
        self.mirror.conn.execute(
            f"UPDATE Company SET {set_clause} WHERE Id = ?",  # noqa: S608
            values,
        )
        return company

    def list_companies(self, limit: int = 100, offset: int = 0) -> list[Company]:
        df = self.mirror.query(
            "SELECT * FROM Company ORDER BY CreatedAt DESC LIMIT ? OFFSET ?",
            [limit, offset],
        )
        return [Company.from_row(row) for row in df.iter_rows(named=True)]

    # Interaction CRUD
    def create_interaction(self, interaction: Interaction) -> Interaction:
        row = interaction.to_row()
        cols = ", ".join(row.keys())
        placeholders = ", ".join(["?"] * len(row))
        self.mirror.conn.executemany(
            f"INSERT INTO Interaction ({cols}) VALUES ({placeholders})",  # noqa: S608
            [tuple(row.values())],
        )
        return interaction

    def get_interactions_for_contact(self, contact_id: str, limit: int = 50) -> list[Interaction]:
        df = self.mirror.query(
            "SELECT * FROM Interaction WHERE ContactId = ? ORDER BY OccurredAt DESC LIMIT ?",
            [contact_id, limit],
        )
        return [Interaction.from_row(row) for row in df.iter_rows(named=True)]

    # Application CRUD
    def create_application(self, application: Application) -> Application:
        row = application.to_row()
        cols = ", ".join(row.keys())
        placeholders = ", ".join(["?"] * len(row))
        self.mirror.conn.executemany(
            f"INSERT INTO Application ({cols}) VALUES ({placeholders})",  # noqa: S608
            [tuple(row.values())],
        )
        return application

    def get_application(self, application_id: str) -> Application | None:
        df = self.mirror.query(f"SELECT * FROM Application WHERE Id = '{application_id}'")  # noqa: S608
        if df.is_empty():
            return None
        return Application.from_row(df.row(0, named=True))

    def update_application(self, application: Application) -> Application:
        application.updated_at = datetime.now()
        row = application.to_row()
        set_clause = ", ".join(f"{k} = ?" for k in row if k != "Id")
        values = [v for k, v in row.items() if k != "Id"]
        values.append(application.id)
        self.mirror.conn.execute(
            f"UPDATE Application SET {set_clause} WHERE Id = ?",  # noqa: S608
            values,
        )
        return application

    def list_applications(
        self, stage: ApplicationStage | None = None, limit: int = 100, offset: int = 0
    ) -> list[Application]:
        sql = "SELECT * FROM Application"
        params: list[Any] = []
        if stage:
            sql += " WHERE Stage = ?"
            params.append(stage.value)
        sql += " ORDER BY CreatedAt DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        df = self.mirror.query(sql, params)
        return [Application.from_row(row) for row in df.iter_rows(named=True)]

    def get_applications_for_company(self, company_id: str) -> list[Application]:
        df = self.mirror.query(
            "SELECT * FROM Application WHERE CompanyId = ? ORDER BY CreatedAt DESC",
            [company_id],
        )
        return [Application.from_row(row) for row in df.iter_rows(named=True)]

    # FollowUp CRUD
    def create_followup(self, followup: FollowUp) -> FollowUp:
        row = followup.to_row()
        cols = ", ".join(row.keys())
        placeholders = ", ".join(["?"] * len(row))
        self.mirror.conn.executemany(
            f"INSERT INTO FollowUp ({cols}) VALUES ({placeholders})",  # noqa: S608
            [tuple(row.values())],
        )
        return followup

    def get_followup(self, followup_id: str) -> FollowUp | None:
        df = self.mirror.query(f"SELECT * FROM FollowUp WHERE Id = '{followup_id}'")  # noqa: S608
        if df.is_empty():
            return None
        return FollowUp.from_row(df.row(0, named=True))

    def complete_followup(self, followup_id: str) -> FollowUp | None:
        followup = self.get_followup(followup_id)
        if followup:
            followup.completed = True
            followup.completed_at = datetime.now()
            row = followup.to_row()
            set_clause = ", ".join(f"{k} = ?" for k in row if k != "Id")
            values = [v for k, v in row.items() if k != "Id"]
            values.append(followup.id)
            self.mirror.conn.execute(
                f"UPDATE FollowUp SET {set_clause} WHERE Id = ?",  # noqa: S608
                values,
            )
        return followup

    def list_pending_followups(self, limit: int = 50) -> list[FollowUp]:
        df = self.mirror.query(
            "SELECT * FROM FollowUp WHERE Completed = 'false' ORDER BY DueAt ASC LIMIT ?",
            [limit],
        )
        return [FollowUp.from_row(row) for row in df.iter_rows(named=True)]

    def list_overdue_followups(self) -> list[FollowUp]:
        df = self.mirror.query(
            "SELECT * FROM FollowUp "
            "WHERE Completed = 'false' AND CAST(DueAt AS TIMESTAMP) < CURRENT_TIMESTAMP "
            "ORDER BY DueAt ASC"
        )
        return [FollowUp.from_row(row) for row in df.iter_rows(named=True)]

    # Analytics
    def get_pipeline_summary(self) -> dict[str, int]:
        df = self.mirror.query("SELECT Stage, COUNT(*) as cnt FROM Application GROUP BY Stage")
        return {row["Stage"]: row["cnt"] for row in df.iter_rows(named=True)}

    def get_interaction_count_by_type(self) -> dict[str, int]:
        df = self.mirror.query("SELECT Type, COUNT(*) as cnt FROM Interaction GROUP BY Type")
        return {row["Type"]: row["cnt"] for row in df.iter_rows(named=True)}
