"""Tests for CRM domain models and repository."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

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


def test_contact_creation_and_serialization() -> None:
    contact = Contact(
        first_name="John",
        last_name="Doe",
        email="john.doe@example.com",
        phone="+1-555-1234",
        linkedin_url="https://linkedin.com/in/johndoe",
        title="Senior Engineer",
        company_id="cmp_abc123",
        notes="Met at conference",
    )

    assert contact.full_name == "John Doe"
    row = contact.to_row()
    assert row["FirstName"] == "John"
    assert row["LastName"] == "Doe"
    assert row["Email"] == "john.doe@example.com"

    restored = Contact.from_row(row)
    assert restored.first_name == "John"
    assert restored.last_name == "Doe"
    assert restored.email == "john.doe@example.com"
    assert restored.company_id == "cmp_abc123"


def test_company_creation_and_serialization() -> None:
    company = Company(
        name="Acme Corp",
        domain="acme.com",
        industry="Technology",
        size="500-1000",
        location="San Francisco, CA",
        linkedin_url="https://linkedin.com/company/acme",
        notes="Great company",
    )

    row = company.to_row()
    assert row["Name"] == "Acme Corp"
    assert row["Domain"] == "acme.com"

    restored = Company.from_row(row)
    assert restored.name == "Acme Corp"
    assert restored.industry == "Technology"


def test_interaction_creation_and_serialization() -> None:
    interaction = Interaction(
        contact_id="ctc_abc123",
        type=InteractionType.EMAIL,
        subject="Follow up on interview",
        body="Thanks for the chat today...",
        occurred_at=datetime(2024, 1, 15, 10, 30),
    )

    row = interaction.to_row()
    assert row["ContactId"] == "ctc_abc123"
    assert row["Type"] == "email"
    assert row["Subject"] == "Follow up on interview"

    restored = Interaction.from_row(row)
    assert restored.contact_id == "ctc_abc123"
    assert restored.type == InteractionType.EMAIL
    assert restored.occurred_at == datetime(2024, 1, 15, 10, 30)


def test_application_creation_and_serialization() -> None:
    app = Application(
        company_id="cmp_abc123",
        contact_id="ctc_abc123",
        role="Senior Software Engineer",
        stage=ApplicationStage.PHONE_SCREEN,
        source="LinkedIn",
        applied_at=datetime(2024, 1, 10),
        salary_min=120000,
        salary_max=150000,
        notes="Referred by Jane",
    )

    row = app.to_row()
    assert row["CompanyId"] == "cmp_abc123"
    assert row["Role"] == "Senior Software Engineer"
    assert row["Stage"] == "phone_screen"
    assert row["SalaryMin"] == "120000"
    assert row["SalaryMax"] == "150000"

    restored = Application.from_row(row)
    assert restored.company_id == "cmp_abc123"
    assert restored.stage == ApplicationStage.PHONE_SCREEN
    assert restored.salary_min == 120000
    assert restored.salary_max == 150000


def test_followup_creation_and_serialization() -> None:
    followup = FollowUp(
        contact_id="ctc_abc123",
        application_id="app_abc123",
        due_at=datetime(2024, 1, 20, 9, 0),
        subject="Send thank you note",
        body="Follow up after phone screen",
    )

    row = followup.to_row()
    assert row["ContactId"] == "ctc_abc123"
    assert row["ApplicationId"] == "app_abc123"
    assert row["Subject"] == "Send thank you note"
    assert row["Completed"] == "false"

    restored = FollowUp.from_row(row)
    assert restored.contact_id == "ctc_abc123"
    assert restored.application_id == "app_abc123"
    assert restored.completed is False

    # Test completed followup
    followup.completed = True
    followup.completed_at = datetime(2024, 1, 18, 14, 0)
    row = followup.to_row()
    assert row["Completed"] == "true"
    assert row["CompletedAt"] == "2024-01-18T14:00:00"


def test_crm_repository_contact_crud() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)

        # Create
        contact = Contact(first_name="Alice", last_name="Smith", email="alice@example.com")
        created = repo.create_contact(contact)
        assert created.id == contact.id

        # Get
        fetched = repo.get_contact(contact.id)
        assert fetched is not None
        assert fetched.first_name == "Alice"
        assert fetched.email == "alice@example.com"

        # Update
        fetched.last_name = "Johnson"
        updated = repo.update_contact(fetched)
        assert updated.last_name == "Johnson"
        assert updated.updated_at >= fetched.updated_at

        # Verify update
        fetched = repo.get_contact(contact.id)
        assert fetched is not None
        assert fetched.last_name == "Johnson"

        # List
        contacts = repo.list_contacts()
        assert len(contacts) == 1
        assert contacts[0].id == contact.id

        # Search
        results = repo.search_contacts("alice")
        assert len(results) == 1
        results = repo.search_contacts("johnson")
        assert len(results) == 1
        results = repo.search_contacts("nonexistent")
        assert len(results) == 0

        # Delete
        deleted = repo.delete_contact(contact.id)
        assert deleted is True
        assert repo.get_contact(contact.id) is None
        assert repo.delete_contact(contact.id) is False


def test_crm_repository_company_crud() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)

        company = Company(name="TechCorp", domain="techcorp.com", industry="Software")
        repo.create_company(company)

        fetched = repo.get_company(company.id)
        assert fetched is not None
        assert fetched.name == "TechCorp"

        companies = repo.list_companies()
        assert len(companies) == 1


def test_crm_repository_interactions() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)

        contact = Contact(first_name="Bob", last_name="Wilson", email="bob@example.com")
        repo.create_contact(contact)

        interaction = Interaction(
            contact_id=contact.id,
            type=InteractionType.MEETING,
            subject="Initial meeting",
            body="Discussed role",
            occurred_at=datetime.now(),
        )
        repo.create_interaction(interaction)

        interactions = repo.get_interactions_for_contact(contact.id)
        assert len(interactions) == 1
        assert interactions[0].type == InteractionType.MEETING
        assert interactions[0].subject == "Initial meeting"


def test_crm_repository_application_crud() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)

        company = Company(name="StartupXYZ", domain="startupxyz.com")
        repo.create_company(company)

        contact = Contact(
            first_name="Carol",
            last_name="Davis",
            email="carol@startupxyz.com",
            company_id=company.id,
        )
        repo.create_contact(contact)

        app = Application(
            company_id=company.id,
            contact_id=contact.id,
            role="Backend Engineer",
            stage=ApplicationStage.APPLIED,
            source="Company website",
        )
        repo.create_application(app)

        fetched = repo.get_application(app.id)
        assert fetched is not None
        assert fetched.role == "Backend Engineer"
        assert fetched.stage == ApplicationStage.APPLIED

        # Update stage
        fetched.stage = ApplicationStage.PHONE_SCREEN
        repo.update_application(fetched)

        fetched = repo.get_application(app.id)
        assert fetched is not None
        assert fetched.stage == ApplicationStage.PHONE_SCREEN

        # List by stage
        apps = repo.list_applications(stage=ApplicationStage.PHONE_SCREEN)
        assert len(apps) == 1

        # List by company
        apps = repo.get_applications_for_company(company.id)
        assert len(apps) == 1


def test_crm_repository_followup_crud() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)

        contact = Contact(first_name="Dave", last_name="Brown", email="dave@example.com")
        repo.create_contact(contact)

        app = Application(company_id="cmp_1", contact_id=contact.id, role="DevOps")
        repo.create_application(app)

        followup = FollowUp(
            contact_id=contact.id,
            application_id=app.id,
            due_at=datetime.now() + timedelta(days=1),
            subject="Follow up on application",
        )
        repo.create_followup(followup)

        # Pending followups
        pending = repo.list_pending_followups()
        assert len(pending) == 1
        assert pending[0].subject == "Follow up on application"
        assert pending[0].completed is False

        # Complete followup
        completed = repo.complete_followup(followup.id)
        assert completed is not None
        assert completed.completed is True
        assert completed.completed_at is not None

        # No longer pending
        pending = repo.list_pending_followups()
        assert len(pending) == 0


def test_crm_repository_overdue_followups() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)

        contact = Contact(first_name="Eve", last_name="White", email="eve@example.com")
        repo.create_contact(contact)

        # Overdue followup
        overdue = FollowUp(
            contact_id=contact.id,
            due_at=datetime.now() - timedelta(days=1),
            subject="Overdue task",
        )
        repo.create_followup(overdue)

        # Future followup
        future = FollowUp(
            contact_id=contact.id,
            due_at=datetime.now() + timedelta(days=5),
            subject="Future task",
        )
        repo.create_followup(future)

        overdue_list = repo.list_overdue_followups()
        assert len(overdue_list) == 1
        assert overdue_list[0].subject == "Overdue task"


def test_crm_repository_analytics() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)

        # Create applications at different stages
        stages = [
            ApplicationStage.RESEARCHING,
            ApplicationStage.APPLIED,
            ApplicationStage.PHONE_SCREEN,
            ApplicationStage.PHONE_SCREEN,
            ApplicationStage.OFFER,
        ]
        for stage in stages:
            app = Application(company_id="cmp_1", role=f"Role {stage.value}", stage=stage)
            repo.create_application(app)

        summary = repo.get_pipeline_summary()
        assert summary["researching"] == 1
        assert summary["applied"] == 1
        assert summary["phone_screen"] == 2
        assert summary["offer"] == 1

        # Create interactions
        contact = Contact(first_name="Test", last_name="User", email="test@example.com")
        repo.create_contact(contact)

        for itype in [
            InteractionType.EMAIL,
            InteractionType.EMAIL,
            InteractionType.CALL,
            InteractionType.MEETING,
        ]:
            interaction = Interaction(contact_id=contact.id, type=itype, subject="Test")
            repo.create_interaction(interaction)

        counts = repo.get_interaction_count_by_type()
        assert counts["email"] == 2
        assert counts["call"] == 1
        assert counts["meeting"] == 1


def test_crm_repository_contact_company_relationship() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)

        company = Company(name="BigCorp", domain="bigcorp.com")
        repo.create_company(company)

        contact1 = Contact(
            first_name="Alice", last_name="A", email="a@bigcorp.com", company_id=company.id
        )
        contact2 = Contact(
            first_name="Bob", last_name="B", email="b@bigcorp.com", company_id=company.id
        )
        contact3 = Contact(
            first_name="Carol", last_name="C", email="c@other.com", company_id="other"
        )
        repo.create_contact(contact1)
        repo.create_contact(contact2)
        repo.create_contact(contact3)

        # Filter by company
        contacts = repo.list_contacts(company_id=company.id)
        assert len(contacts) == 2
        assert all(c.company_id == company.id for c in contacts)


def test_crm_repository_pagination() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)

        for i in range(15):
            contact = Contact(first_name=f"User{i}", last_name="Test", email=f"user{i}@example.com")
            repo.create_contact(contact)

        page1 = repo.list_contacts(limit=10, offset=0)
        assert len(page1) == 10

        page2 = repo.list_contacts(limit=10, offset=10)
        assert len(page2) == 5

        # No overlap
        ids1 = {c.id for c in page1}
        ids2 = {c.id for c in page2}
        assert ids1.isdisjoint(ids2)


def test_list_stale_contacts_excludes_recently_touched() -> None:
    with LocalMirror(":memory:") as mirror:
        repo = CRMRepository(mirror)
        now = datetime.now()

        fresh = repo.create_contact(Contact(first_name="A", last_name="Fresh"))
        repo.create_interaction(
            Interaction(contact_id=fresh.id, type=InteractionType.EMAIL, occurred_at=now)
        )

        old_touch = repo.create_contact(
            Contact(
                first_name="B",
                last_name="OldTouch",
                created_at=now - timedelta(days=60),
            )
        )
        repo.create_interaction(
            Interaction(
                contact_id=old_touch.id,
                type=InteractionType.CALL,
                occurred_at=now - timedelta(days=45),
            )
        )

        never_touched = repo.create_contact(
            Contact(
                first_name="C",
                last_name="Quiet",
                created_at=now - timedelta(days=10),
            )
        )

        stale = repo.list_stale_contacts(days=30)
        assert [c.id for c in stale] == [old_touch.id, never_touched.id]

        limited = repo.list_stale_contacts(days=30, limit=1)
        assert [c.id for c in limited] == [old_touch.id]

        with pytest.raises(ValueError, match="non-negative"):
            repo.list_stale_contacts(days=-1)
