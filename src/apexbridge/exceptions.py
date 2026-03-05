"""Exception hierarchy shared by every ApexBridge layer.

The names, inheritance, and message wording intentionally match
``simple-salesforce`` so that code and tests written against that library keep
working after switching imports. Callers can branch on ``status`` (the HTTP
status code) or on ``content`` (the raw Salesforce error payload) without
parsing prose.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "SalesforceAuthenticationFailed",
    "SalesforceError",
    "SalesforceExpiredSession",
    "SalesforceGeneralError",
    "SalesforceMalformedRequest",
    "SalesforceMoreThanOneRecord",
    "SalesforceRefusedRequest",
    "SalesforceResourceNotFound",
]


class SalesforceError(Exception):
    """Base class for every error raised by :mod:`apexbridge`.

    Args:
        url: Request URL that produced the error.
        status: HTTP status code returned by Salesforce.
        resource_name: SObject, metadata component, or job identifier involved.
        content: Raw response body or Salesforce error payload. Kept unparsed so
            callers can inspect ``errorCode`` themselves.
    """

    default_message = "Unknown error occurred for {url}. Response content: {content}"

    def __init__(
        self,
        url: str = "",
        status: int = 400,
        resource_name: str = "",
        content: object = None,
    ) -> None:
        self.url = url
        self.status = status
        self.resource_name = resource_name
        self.content = content
        super().__init__(self._render_message())

    def _render_message(self) -> str:
        """Format ``default_message`` with the fields available on the error."""
        return self.default_message.format(
            url=self.url,
            status=self.status,
            resource_name=self.resource_name,
            name=self.resource_name,
            content=self.content,
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(url={self.url!r}, status={self.status!r}, "
            f"resource_name={self.resource_name!r}, content={self.content!r})"
        )

    def __reduce__(self) -> tuple[type[SalesforceError], tuple[Any, ...]]:
        # Default Exception pickling re-invokes the constructor with ``args``,
        # which is lossy for subclasses whose signature differs from the base.
        return type(self), (self.url, self.status, self.resource_name, self.content)


class SalesforceGeneralError(SalesforceError):
    """Salesforce returned an error that has no more specific classification."""

    default_message = "SalesforceGeneralError for {url}. Response content: {content}"


class SalesforceMoreThanOneRecord(SalesforceError):
    """A query expected a single record but matched more than one."""

    default_message = "More than one record for {url}. Response content: {content}"


class SalesforceMalformedRequest(SalesforceError):
    """The request body, path, or parameters were rejected as invalid."""

    default_message = "Malformed request {url}. Response content: {content}"


class SalesforceExpiredSession(SalesforceError):
    """The access token or session ID is no longer valid."""

    default_message = "Expired session for {url}. Response content: {content}"


class SalesforceRefusedRequest(SalesforceError):
    """Salesforce refused the request, typically a permission or licence limit."""

    default_message = "Request refused for {url}. Response content: {content}"


class SalesforceResourceNotFound(SalesforceError):
    """The requested SObject, record, or metadata component does not exist."""

    default_message = "Resource {name} Not Found. Response content: {content}"


class SalesforceAuthenticationFailed(SalesforceError):
    """Credential or token exchange failed.

    ``code`` is an OAuth ``error`` string for HTTP failures or an integer status
    code, matching how ``simple-salesforce`` reports login failures.
    """

    def __init__(
        self, code: str | int = "unknown", message: str = "", status: int | None = None
    ) -> None:
        self.code = code
        self.message = message
        effective_status = (
            status if status is not None else (code if isinstance(code, int) else 401)
        )
        super().__init__(url="", status=effective_status, resource_name="", content=message)

    def _render_message(self) -> str:
        return f"{self.code}: {self.message}"

    def __reduce__(self) -> tuple[type[SalesforceError], tuple[Any, ...]]:
        return type(self), (self.code, self.message, self.status)
