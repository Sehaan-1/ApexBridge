"""Salesforce URL construction and validation.

Every URL that will carry a session is built here from a host that has already
been proven to belong to Salesforce. Callers never hand a raw URL to the HTTP
layer, which is what keeps a crafted ``instance_url`` or redirect path from
turning into an SSRF primitive.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

__all__ = [
    "SALESFORCE_HOST_SUFFIXES",
    "SalesforceUrlError",
    "normalise_login_domain",
    "validate_instance_path",
    "validate_instance_url",
]

_SERVICE_PATH_PREFIX = "/services/data/"

SALESFORCE_HOST_SUFFIXES = (".salesforce.com", ".salesforce.mil", ".cloudforce.com")
_LOGIN_HOSTS = {"login": "login.salesforce.com", "test": "test.salesforce.com"}
_MY_DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_DNS_HOST = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class SalesforceUrlError(ValueError):
    """A host or URL failed validation before it reached the network."""


def _is_salesforce_host(host: str) -> bool:
    return host in _LOGIN_HOSTS.values() or host.endswith(SALESFORCE_HOST_SUFFIXES)


def normalise_login_domain(domain: str) -> str:
    """Map a login domain to the host that serves ``/services/oauth2/token``.

    ``"login"`` and ``"test"`` select production and sandbox. A bare My Domain
    label (``"acme"``) expands to ``acme.my.salesforce.com``; a full
    ``*.salesforce.com`` host is accepted unchanged.
    """
    if not isinstance(domain, str) or not domain.strip():
        raise SalesforceUrlError("domain must be a non-empty string")

    candidate = domain.strip().lower()
    if candidate in _LOGIN_HOSTS:
        return _LOGIN_HOSTS[candidate]
    if _MY_DOMAIN_LABEL.fullmatch(candidate):
        return f"{candidate}.my.salesforce.com"
    if _DNS_HOST.fullmatch(candidate) and _is_salesforce_host(candidate):
        return candidate
    raise SalesforceUrlError(
        f"invalid Salesforce domain {domain!r}: expected 'login', 'test', a My Domain "
        "label, or a host under salesforce.com/salesforce.mil/cloudforce.com"
    )


def validate_instance_url(instance_url: str) -> str:
    """Return a canonical ``https://host`` instance URL or raise.

    Rejects non-HTTPS schemes, embedded credentials, non-default ports, and
    paths, queries, or fragments. The returned value is safe to concatenate
    with ``/services/data/...`` because it cannot contain a path or a second
    authority.
    """
    if not isinstance(instance_url, str) or not instance_url.strip():
        raise SalesforceUrlError("instance_url must be a non-empty string")

    parsed = urlsplit(instance_url.strip())
    if parsed.scheme.lower() != "https":
        raise SalesforceUrlError("instance_url must use https")
    if parsed.username is not None or parsed.password is not None:
        raise SalesforceUrlError("instance_url must not embed credentials")
    if parsed.query or parsed.fragment:
        raise SalesforceUrlError("instance_url must not contain a query or fragment")

    host = (parsed.hostname or "").lower()
    if not host:
        raise SalesforceUrlError("instance_url must include a host")
    if not _DNS_HOST.fullmatch(host) or not _is_salesforce_host(host):
        raise SalesforceUrlError(f"instance_url host {host!r} is not a Salesforce host")

    try:
        port = parsed.port
    except ValueError as exc:
        raise SalesforceUrlError(f"instance_url has an invalid port: {exc}") from exc
    if port not in (None, 443):
        raise SalesforceUrlError("instance_url must use the default https port")

    if parsed.path not in ("", "/"):
        raise SalesforceUrlError("instance_url must not contain a path")

    return f"https://{host}"


def validate_instance_path(path: str) -> str:
    """Validate a same-instance path such as a ``nextRecordsUrl``.

    Only paths under ``/services/data/`` are accepted, and the result can be
    appended to a validated instance URL without a second authority slipping in
    through a host, scheme, backslash, or encoded traversal segment.
    """
    if not isinstance(path, str) or not path.strip():
        raise SalesforceUrlError("path must be a non-empty string")

    candidate = path.strip()
    if "\\" in candidate or any(ch.isspace() or ord(ch) < 0x20 for ch in candidate):
        raise SalesforceUrlError(
            "path must not contain whitespace, control characters, or backslashes"
        )

    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        raise SalesforceUrlError("path must be relative to the authenticated instance")
    if not candidate.startswith(_SERVICE_PATH_PREFIX):
        raise SalesforceUrlError("path must start with /services/data/")
    if parsed.fragment:
        raise SalesforceUrlError("path must not contain a fragment")

    raw_path = candidate.split("?", 1)[0]
    if "//" in raw_path:
        raise SalesforceUrlError("path must not contain an empty segment")
    lowered = raw_path.lower()
    if "%2e" in lowered or "%2f" in lowered or "%5c" in lowered:
        raise SalesforceUrlError("path must not contain encoded traversal characters")
    if any(segment in (".", "..") for segment in raw_path.split("/")):
        raise SalesforceUrlError("path must not contain traversal segments")

    return candidate
