"""Seed a Salesforce Developer Edition org with deterministic sample data."""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from apexbridge import Salesforce, SalesforceLogin


def build_seed_records() -> dict[str, list[dict[str, Any]]]:
    """Return fixed sample Account and Contact records for dev-org seeding."""
    return {
        "Account": [
            {
                "Name": "ApexBridge Demo - Acme Robotics",
                "Industry": "Technology",
                "Website": "https://acme-robotics.example.com",
            },
            {
                "Name": "ApexBridge Demo - Northwind Bio",
                "Industry": "Biotechnology",
                "Website": "https://northwind-bio.example.com",
            },
            {
                "Name": "ApexBridge Demo - Meridian Cloud",
                "Industry": "Software",
                "Website": "https://meridian-cloud.example.com",
            },
        ],
        "Contact": [
            {
                "FirstName": "Ada",
                "LastName": "Lovelace",
                "Email": "ada.lovelace@acme-robotics.example.com",
                "Title": "VP of Engineering",
            },
            {
                "FirstName": "Grace",
                "LastName": "Hopper",
                "Email": "grace.hopper@northwind-bio.example.com",
                "Title": "Principal Architect",
            },
            {
                "FirstName": "Alan",
                "LastName": "Turing",
                "Email": "alan.turing@meridian-cloud.example.com",
                "Title": "Staff Research Engineer",
            },
        ],
    }


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Seed a Salesforce Developer Edition org with sample Accounts and Contacts."
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm writing the planned records to Salesforce (dry-run by default).",
    )
    parser.add_argument("--username", default=os.environ.get("SALESFORCE_USERNAME"))
    parser.add_argument("--password", default=os.environ.get("SALESFORCE_PASSWORD"))
    parser.add_argument("--token", default=os.environ.get("SALESFORCE_SECURITY_TOKEN"))
    parser.add_argument("--domain", default=os.environ.get("SALESFORCE_DOMAIN"))
    parser.add_argument("--sandbox", action="store_true", help="Use test.salesforce.com.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Print planned seed records and optionally write them to Salesforce."""
    args = _parse_args(argv)
    records = build_seed_records()

    for sobject, items in records.items():
        print(f"{sobject} ({len(items)} planned):")
        for item in items:
            label = item.get("Name") or f"{item.get('FirstName', '')} {item.get('LastName', '')}"
            print(f"  - {label.strip()}")

    if not args.yes:
        print("Dry run — pass --yes to create these records in Salesforce.")
        return 0

    if not args.username or not args.password:
        print(
            "Missing credentials: set SALESFORCE_USERNAME and SALESFORCE_PASSWORD "
            "(and optionally SALESFORCE_SECURITY_TOKEN).",
            file=sys.stderr,
        )
        return 2

    login = SalesforceLogin(
        username=args.username,
        password=args.password,
        security_token=args.token,
        domain=args.domain,
        sandbox=args.sandbox,
    )
    sf = Salesforce(login=login)

    for sobject, items in records.items():
        sobject_api = getattr(sf, sobject)
        for item in items:
            result = sobject_api.create(item)
            print(f"Created {sobject}: {result.get('id', result)}")

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
