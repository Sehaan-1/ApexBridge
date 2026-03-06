from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, cast

import pytest

from apexbridge import format_external_id, format_soql
from apexbridge.format import quote_soql_value


def test_strings_are_quoted_and_escaped() -> None:
    assert quote_soql_value("O'Reilly\\Co\n") == "'O\\'Reilly\\\\Co\\n'"
    assert quote_soql_value('say "hi"') == "'say \\\"hi\\\"'"


@pytest.mark.parametrize(
    ("raw", "escaped"),
    [("\r", "\\r"), ("\t", "\\t"), ("\b", "\\b"), ("\f", "\\f")],
)
def test_control_characters_are_escaped(raw: str, escaped: str) -> None:
    assert quote_soql_value(raw) == f"'{escaped}'"


def test_scalars_are_rendered_by_type() -> None:
    assert quote_soql_value(True) == "true"
    assert quote_soql_value(False) == "false"
    assert quote_soql_value(None) == "null"
    assert quote_soql_value(42) == "42"
    assert quote_soql_value(3.5) == "3.5"


def test_sequences_are_expanded() -> None:
    assert quote_soql_value(["Acme", "Globex"]) == "('Acme','Globex')"
    assert quote_soql_value((1, None, True)) == "(1,null,true)"
    assert quote_soql_value({"only"}) == "('only')"


def test_datetime_is_normalised_to_utc_without_microseconds() -> None:
    value = datetime(2024, 5, 1, 14, 0, 0, 123456, tzinfo=timezone(timedelta(hours=2)))

    assert quote_soql_value(value) == "2024-05-01T12:00:00+00:00"


def test_date_is_rendered_as_iso_date() -> None:
    assert quote_soql_value(date(2024, 5, 1)) == "2024-05-01"


@pytest.mark.parametrize("value", [{"a": 1}, object()])
def test_unquotable_values_are_rejected(value: Any) -> None:
    with pytest.raises(ValueError, match="unquotable"):
        quote_soql_value(value)


def test_format_soql_quotes_by_type() -> None:
    rendered = format_soql(
        "SELECT Id FROM Account WHERE Name = {name} AND Active__c = {active} "
        "AND Employees >= {count} AND Parent = {parent}",
        name="O'Reilly",
        active=True,
        count=10,
        parent=None,
    )

    assert rendered == (
        "SELECT Id FROM Account WHERE Name = 'O\\'Reilly' AND Active__c = true "
        "AND Employees >= 10 AND Parent = null"
    )


def test_format_soql_supports_positional_arguments() -> None:
    assert format_soql("SELECT {0:literal} FROM Account LIMIT {1}", "Id", 5) == (
        "SELECT Id FROM Account LIMIT 5"
    )


def test_format_soql_quotes_lists() -> None:
    rendered = format_soql("SELECT Id FROM Account WHERE Name IN {names}", names=["Acme", "Globex"])

    assert rendered == "SELECT Id FROM Account WHERE Name IN ('Acme','Globex')"


def test_literal_spec_inserts_raw_values() -> None:
    assert format_soql("SELECT {field:literal} FROM Account", field="Name") == (
        "SELECT Name FROM Account"
    )
    assert format_soql("LIMIT {limit:literal}", limit=10) == "LIMIT 10"


def test_like_spec_escapes_wildcards_without_quoting() -> None:
    assert format_soql("WHERE Name LIKE {term:like}", term="50%_off'") == (
        "WHERE Name LIKE 50\\%\\_off\\'"
    )


def test_escaped_braces_are_left_alone() -> None:
    assert format_soql("SELECT Id FROM Account WHERE Name = '{{literal}}'") == (
        "SELECT Id FROM Account WHERE Name = '{literal}'"
    )


def test_missing_placeholder_raises_key_error() -> None:
    with pytest.raises(KeyError):
        format_soql("SELECT Id FROM Account WHERE Name = {missing}")


def test_format_external_id_quotes_the_value() -> None:
    assert format_external_id("External_Id__c", "a/b c") == "External_Id__c/a%2Fb%20c"


def test_format_external_id_accepts_bytes() -> None:
    assert format_external_id("External_Id__c", b"a b") == "External_Id__c/a%20b"


def test_quote_soql_value_accepts_any_typed_input() -> None:
    assert quote_soql_value(cast("Any", "x")) == "'x'"
