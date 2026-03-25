"""Tests for scripts/seed_dev_org.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "seed_dev_org.py"


def _load_seed_module() -> ModuleType:
    if not SCRIPT_PATH.is_file():
        raise ModuleNotFoundError(f"Missing seed script: {SCRIPT_PATH}")
    spec = importlib.util.spec_from_file_location("seed_dev_org", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_seed_records_is_deterministic_and_shaped() -> None:
    mod = _load_seed_module()
    records = mod.build_seed_records()
    assert set(records) == {"Account", "Contact"}
    assert len(records["Account"]) == 3
    assert all("Name" in account for account in records["Account"])
    assert len(records["Contact"]) >= 3
    assert all("LastName" in contact for contact in records["Contact"])
    assert mod.build_seed_records() == records


def test_seed_script_dry_run_without_yes_does_not_write(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_seed_module()
    for name in (
        "SALESFORCE_USERNAME",
        "SALESFORCE_PASSWORD",
        "SALESFORCE_SECURITY_TOKEN",
        "SALESFORCE_DOMAIN",
    ):
        monkeypatch.delenv(name, raising=False)

    def _fail_if_called(*args: Any, **kwargs: Any) -> object:
        raise AssertionError("Salesforce must not be contacted without --yes")

    monkeypatch.setattr(mod, "SalesforceLogin", _fail_if_called)
    monkeypatch.setattr(mod, "Salesforce", _fail_if_called)

    exit_code = mod.main([])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Dry run" in captured.out
    assert "Account" in captured.out
    assert "Contact" in captured.out


def test_seed_script_yes_requires_credentials(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_seed_module()
    for name in (
        "SALESFORCE_USERNAME",
        "SALESFORCE_PASSWORD",
        "SALESFORCE_SECURITY_TOKEN",
        "SALESFORCE_DOMAIN",
    ):
        monkeypatch.delenv(name, raising=False)

    exit_code = mod.main(["--yes"])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "Missing credentials" in captured.err or "Missing credentials" in captured.out


def test_seed_script_yes_creates_records(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = _load_seed_module()
    created: dict[str, list[dict[str, Any]]] = {"Account": [], "Contact": []}

    class _FakeSObject:
        def __init__(self, sobject: str) -> None:
            self._sobject = sobject

        def create(self, data: dict[str, Any]) -> dict[str, Any]:
            created[self._sobject].append(dict(data))
            idx = len(created[self._sobject])
            prefix = "001" if self._sobject == "Account" else "003"
            return {"id": f"{prefix}00000000000{idx}AAA", "success": True}

    class _FakeSalesforce:
        def __init__(self, **kwargs: Any) -> None:
            self.Account = _FakeSObject("Account")
            self.Contact = _FakeSObject("Contact")

    monkeypatch.setattr(mod, "SalesforceLogin", lambda **kw: object())
    monkeypatch.setattr(mod, "Salesforce", _FakeSalesforce)
    monkeypatch.setenv("SALESFORCE_USERNAME", "u@example.com")
    monkeypatch.setenv("SALESFORCE_PASSWORD", "secret")

    exit_code = mod.main(["--yes"])
    captured = capsys.readouterr()
    expected = mod.build_seed_records()
    assert exit_code == 0
    assert len(created["Account"]) == len(expected["Account"])
    assert len(created["Contact"]) == len(expected["Contact"])
    assert "Created" in captured.out
