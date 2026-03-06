"""SOQL/SOSL value quoting and query templating.

The escaping rules follow Salesforce's documented quoted-string escapes:
``\\``, ``'``, ``"``, newline, carriage return, tab, backspace, and form feed
are backslash-escaped. ``:literal`` is deliberately raw and must only be used
with values the caller already trusts; everything else is quoted by type.

Adapted from ``simple-salesforce``'s ``format.py`` (Apache-2.0); the behaviour
is intentionally compatible so code written against that library keeps working.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from string import Formatter
from typing import Any, Final
from urllib.parse import quote

__all__ = ["format_external_id", "format_soql", "quote_soql_value"]

_SOQL_ESCAPES: Final = str.maketrans(
    {
        "\\": "\\\\",
        "'": "\\'",
        '"': '\\"',
        "\n": "\\n",
        "\r": "\\r",
        "\t": "\\t",
        "\b": "\\b",
        "\f": "\\f",
    }
)
_SOQL_LIKE_ESCAPES: Final = str.maketrans({"%": "\\%", "_": "\\_"})


class _SoqlFormatter(Formatter):
    """Apply value quoting unless the placeholder asks for ``literal``/``like``."""

    def format_field(self, value: Any, format_spec: str) -> str:
        if not format_spec:
            return quote_soql_value(value)
        if format_spec == "literal":
            # Raw injection by explicit request, not an escaping path.
            return str(value)
        if format_spec == "like":
            return str(value).translate(_SOQL_ESCAPES).translate(_SOQL_LIKE_ESCAPES)
        return str(super().format_field(value, format_spec))


def format_soql(query: str, *args: Any, **kwargs: Any) -> str:
    """Insert quoted values into a SOQL format string.

    Placeholders use ``str.format`` syntax: ``{name}`` quotes by type,
    ``{name:like}`` escapes a LIKE fragment without quoting, and
    ``{name:literal}`` inserts the value verbatim.
    """
    return _SoqlFormatter().vformat(query, args, kwargs)


def quote_soql_value(value: Any) -> str:
    """Quote and escape one value, or a list of values, for SOQL."""
    if isinstance(value, str):
        return "'" + value.translate(_SOQL_ESCAPES) + "'"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple, set)):
        return "(" + ",".join(quote_soql_value(member) for member in value) + ")"
    if isinstance(value, datetime):
        # Salesforce rejects naive datetimes and sub-second precision.
        return value.replace(microsecond=0).astimezone(tz=timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raise ValueError(f"unquotable SOQL value type: {type(value).__name__}")


def format_external_id(field: str, value: str | bytes) -> str:
    """Build the ``field/value`` path segment used by get and upsert calls."""
    return field + "/" + quote(value, safe="")
