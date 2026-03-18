"""Core Salesforce client and SObject CRUD.

Every request URL is rebuilt from a validated instance URL plus
``/services/data/{version}``. Callers never supply a URL to the transport, and
record IDs and SObject names are validated before they can become path
segments, so a hostile ID cannot escape the authenticated org.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, cast
from urllib.parse import quote

import requests
from tenacity import Retrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from apexbridge._urls import SalesforceUrlError, validate_instance_path, validate_instance_url
from apexbridge.exceptions import (
    SalesforceError,
    SalesforceExpiredSession,
    SalesforceGeneralError,
    SalesforceMalformedRequest,
    SalesforceMoreThanOneRecord,
    SalesforceRefusedRequest,
    SalesforceResourceNotFound,
)
from apexbridge.login import SalesforceLogin

if TYPE_CHECKING:
    from apexbridge.bulk2 import SFBulk2Type
    from apexbridge.metadata import SFMetadataApi

__all__ = ["DEFAULT_API_VERSION", "SFType", "Salesforce"]

DEFAULT_API_VERSION: Final = "v62.0"

_VERSION = re.compile(r"^v\d{1,3}\.\d$")
_SOBJECT_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,79}$")
_SALESFORCE_ID = re.compile(r"^[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?$")

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_RETRYABLE_METHODS = frozenset({"GET", "HEAD", "PUT", "PATCH", "DELETE"})
_MAX_ATTEMPTS = 3
_APEX_METHODS = frozenset({"GET", "POST", "PATCH", "PUT", "DELETE"})


class _RetryableResponseError(Exception):
    """Internal signal: a retryable status that may be attempted again."""

    def __init__(self, response: requests.Response) -> None:
        self.response = response
        super().__init__(f"retryable status {response.status_code}")


class _RetryableTransportError(Exception):
    """Internal signal: a transport failure that may be attempted again."""

    def __init__(self, error: requests.RequestException) -> None:
        self.error = error
        super().__init__(str(error))


def _validate_version(version: str) -> str:
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise SalesforceUrlError(f"invalid API version {version!r}: expected a value like 'v62.0'")
    return version


def _validate_object_name(object_name: str) -> str:
    if not isinstance(object_name, str) or not _SOBJECT_NAME.fullmatch(object_name):
        raise SalesforceUrlError(f"invalid SObject name {object_name!r}")
    return object_name


def _validate_record_id(record_id: str) -> str:
    if not isinstance(record_id, str) or not _SALESFORCE_ID.fullmatch(record_id):
        raise SalesforceUrlError(
            f"invalid Salesforce record ID {record_id!r}: expected 15 or 18 alphanumeric characters"
        )
    return record_id


def _validate_field_name(field_name: str) -> str:
    if not isinstance(field_name, str) or not _SOBJECT_NAME.fullmatch(field_name):
        raise SalesforceUrlError(f"invalid field name {field_name!r}")
    return field_name


def _format_timestamp(value: datetime | str) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise ValueError("timestamps must be a datetime or a non-empty ISO 8601 string")


def _decode(response: requests.Response) -> object:
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError:
        return response.text


def _json_object(response: requests.Response) -> dict[str, Any]:
    payload = _decode(response)
    if not isinstance(payload, dict):
        raise SalesforceGeneralError(url=response.url, status=response.status_code, content=payload)
    return cast("dict[str, Any]", payload)


class SFType:
    """CRUD and describe operations for a single SObject."""

    def __init__(self, client: Salesforce, object_name: str) -> None:
        self._client = client
        self.object_name = _validate_object_name(object_name)
        self.base_url = f"{client.base_url}/sobjects/{quote(self.object_name, safe='')}"

    def __repr__(self) -> str:
        return f"{type(self).__name__}(object_name={self.object_name!r})"

    def _url(self, suffix: str = "") -> str:
        return f"{self.base_url}{suffix}"

    def _call(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        json: object | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> requests.Response:
        return self._client._call_salesforce(method, url, params=params, json=json, headers=headers)

    def create(
        self, data: Mapping[str, Any], *, headers: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        response = self._call("POST", self._url("/"), json=dict(data), headers=headers)
        return _json_object(response)

    def get(self, record_id: str, *, headers: Mapping[str, str] | None = None) -> dict[str, Any]:
        record_id = _validate_record_id(record_id)
        response = self._call("GET", self._url(f"/{record_id}"), headers=headers)
        return _json_object(response)

    def get_by_custom_id(
        self,
        custom_id_field: str,
        custom_id: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        field = _validate_field_name(custom_id_field)
        value = quote(str(custom_id).strip(), safe="")
        if not value:
            raise SalesforceUrlError("custom id must be a non-empty string")
        response = self._call("GET", self._url(f"/{field}/{value}"), headers=headers)
        return _json_object(response)

    def update(
        self,
        record_id: str,
        data: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        record_id = _validate_record_id(record_id)
        self._call("PATCH", self._url(f"/{record_id}"), json=dict(data), headers=headers)

    def upsert(
        self,
        record: Mapping[str, Any],
        external_id_field: str = "Id",
        *,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any] | None:
        field = _validate_field_name(external_id_field)
        if external_id_field not in record:
            raise ValueError(f"record is missing external id field {external_id_field!r}")
        value = quote(str(record[external_id_field]).strip(), safe="")
        if not value:
            raise SalesforceUrlError(f"external id field {external_id_field!r} must not be empty")

        response = self._call(
            "PATCH", self._url(f"/{field}/{value}"), json=dict(record), headers=headers
        )
        payload = _decode(response)
        if payload is None:
            return None
        if not isinstance(payload, dict):
            raise SalesforceGeneralError(
                url=response.url, status=response.status_code, content=payload
            )
        return cast("dict[str, Any]", payload)

    def delete(self, record_id: str, *, headers: Mapping[str, str] | None = None) -> None:
        record_id = _validate_record_id(record_id)
        self._call("DELETE", self._url(f"/{record_id}"), headers=headers)

    def metadata(self, *, headers: Mapping[str, str] | None = None) -> dict[str, Any]:
        response = self._call("GET", self._url("/describe/"), headers=headers)
        return _json_object(response)

    def describe(self, *, headers: Mapping[str, str] | None = None) -> dict[str, Any]:
        return self.metadata(headers=headers)

    def describe_layout(self, *, headers: Mapping[str, str] | None = None) -> dict[str, Any]:
        response = self._call("GET", self._url("/describe/layouts/"), headers=headers)
        return _json_object(response)

    def updated(
        self,
        start: datetime | str,
        end: datetime | str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        response = self._call(
            "GET",
            self._url("/updated/"),
            params={"start": _format_timestamp(start), "end": _format_timestamp(end)},
            headers=headers,
        )
        return _json_object(response)

    def deleted(
        self,
        start: datetime | str,
        end: datetime | str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        response = self._call(
            "GET",
            self._url("/deleted/"),
            params={"start": _format_timestamp(start), "end": _format_timestamp(end)},
            headers=headers,
        )
        return _json_object(response)


class Salesforce:
    """Authenticated entry point for the Salesforce REST API.

    Args:
        instance_url: Validated ``https://host`` instance URL.
        session_id: Access token (``Bearer``) or session ID.
        version: REST API version, for example ``"v62.0"``.
        login: A :class:`~apexbridge.SalesforceLogin` whose instance URL,
            session, session ID, and headers should be reused. Mutually
            exclusive with ``instance_url`` and ``session_id``.
        session: Existing ``requests.Session`` to use instead of creating one.
        headers: Extra headers sent with every request. ``Authorization`` is
            managed by this class and cannot be overridden.
        request_timeout: Timeout in seconds applied to every API request.
    """

    def __init__(
        self,
        instance_url: str | None = None,
        session_id: str | None = None,
        version: str = DEFAULT_API_VERSION,
        *,
        login: SalesforceLogin | None = None,
        session: requests.Session | None = None,
        headers: Mapping[str, str] | None = None,
        request_timeout: float = 30.0,
    ) -> None:
        if request_timeout <= 0:
            raise ValueError("request_timeout must be positive")

        if login is not None:
            if instance_url is not None or session_id is not None:
                raise ValueError("pass either login or instance_url/session_id, not both")
            instance_url = login.instance_url
            session_id = login.session_id
            login_session = login.session
            login_headers: Mapping[str, str] = login.headers
        else:
            if instance_url is None or session_id is None:
                raise ValueError("instance_url and session_id are required")
            login_session = None
            login_headers = {}

        self.instance_url = validate_instance_url(instance_url)
        if not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        self.session_id = session_id
        self.version = _validate_version(version)
        self.base_url = f"{self.instance_url}/services/data/{self.version}"
        self.request_timeout = float(request_timeout)
        self.session = session if session is not None else (login_session or requests.Session())

        merged: dict[str, str] = {
            "Authorization": f"Bearer {self.session_id}",
            "Content-Type": "application/json",
        }
        merged.update(login_headers)
        for key, value in (headers or {}).items():
            if key.lower() == "authorization":
                raise ValueError("Authorization header is managed by Salesforce")
            merged[key] = value
        self.headers = merged
        self.last_headers: Mapping[str, str] = {}

    @classmethod
    def from_login(
        cls,
        login: SalesforceLogin,
        version: str = DEFAULT_API_VERSION,
        *,
        session: requests.Session | None = None,
        headers: Mapping[str, str] | None = None,
        request_timeout: float = 30.0,
    ) -> Salesforce:
        """Build a client that reuses a completed login's session and headers."""
        return cls(
            version=version,
            login=login,
            session=session,
            headers=headers,
            request_timeout=request_timeout,
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(instance_url={self.instance_url!r}, version={self.version!r})"
        )

    @property
    def bulk2(self) -> SFBulk2Type:
        """Access Bulk 2.0 operations via ``sf.bulk2.<SObject>``."""
        from apexbridge.bulk2 import SFBulk2Type

        return SFBulk2Type(self, "")

    @property
    def mdapi(self) -> SFMetadataApi:
        """Access Metadata API via ``sf.mdapi`` and deploy via ``sf.deploy``."""
        from apexbridge.metadata import SFMetadataApi

        return SFMetadataApi(self)

    def deploy(
        self,
        zip_bytes: bytes,
        *,
        sandbox: bool = False,
        check_only: bool = False,
        test_level: str | None = None,
        tests: list[str] | None = None,
        ignore_warnings: bool = False,
        allow_missing_files: bool = False,
        auto_update_package: bool = False,
        perform_retrieve: bool = False,
        purge_on_delete: bool = False,
        rollback_on_error: bool = True,
    ) -> tuple[str | None, str | None]:
        """Submit a metadata deploy zip. Returns ``(async_process_id, state)``."""
        return self.mdapi.deploy(
            zip_bytes,
            sandbox=sandbox,
            check_only=check_only,
            test_level=test_level,
            tests=tests,
            ignore_warnings=ignore_warnings,
            allow_missing_files=allow_missing_files,
            auto_update_package=auto_update_package,
            perform_retrieve=perform_retrieve,
            purge_on_delete=purge_on_delete,
            rollback_on_error=rollback_on_error,
        )

    def check_deploy_status(
        self, async_process_id: str
    ) -> tuple[str | None, str | None, dict[str, Any] | None, dict[str, Any] | None]:
        """Poll deploy status.

        Returns ``(state, state_detail, deployment_detail, unit_test_detail)``.
        """
        return self.mdapi.check_deploy_status(async_process_id)

    def describe(self) -> dict[str, Any]:
        """Return the global describe (list of all SObjects)."""
        response = self._call_salesforce("GET", f"{self.base_url}/sobjects/")
        return _json_object(response)

    def __getattr__(self, name: str) -> SFType:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return SFType(self, name)
        except SalesforceUrlError as exc:
            raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}") from exc

    def apexecute(
        self,
        action: str,
        data: Mapping[str, Any] | None = None,
        method: str = "POST",
        *,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        """Call a custom Apex REST endpoint under ``/apexrest/``.

        ``action`` is a path relative to ``apexrest`` (``"cases/close"``).
        Absolute URLs and traversal segments are rejected before any request.
        """
        verb = method.upper()
        if verb not in _APEX_METHODS:
            raise ValueError(f"unsupported method {method!r}")
        if not action or action != action.strip():
            raise SalesforceUrlError("apexecute action must be a non-empty path")

        path = validate_instance_path(f"/services/data/{self.version}/apexrest/{action}")
        response = self._call_salesforce(
            verb,
            f"{self.instance_url}{path}",
            json=dict(data) if data is not None else None,
            headers=headers,
        )
        return _decode(response)

    def query(
        self,
        query: str,
        include_deleted: bool = False,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Run a SOQL query and return the decoded result page.

        ``include_deleted`` selects ``queryAll/`` so soft-deleted records are
        returned as well.
        """
        endpoint = "queryAll/" if include_deleted else "query/"
        response = self._call_salesforce(
            "GET",
            f"{self.base_url}/{endpoint}",
            params={"q": query},
            headers=headers,
        )
        return _json_object(response)

    def query_more(
        self, next_records_path: str, *, headers: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        """Fetch the next result page from a ``nextRecordsUrl`` path.

        Only same-instance paths under ``/services/data/`` are accepted, so a
        crafted value cannot redirect the session token to another host.
        """
        path = validate_instance_path(next_records_path)
        response = self._call_salesforce("GET", f"{self.instance_url}{path}", headers=headers)
        return _json_object(response)

    def query_all_iter(
        self,
        query: str,
        include_deleted: bool = False,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield every record for ``query`` without materialising all pages."""
        result = self.query(query, include_deleted=include_deleted, headers=headers)
        while True:
            yield from result["records"]
            if result["done"]:
                return
            result = self.query_more(result["nextRecordsUrl"], headers=headers)

    def query_all(
        self,
        query: str,
        include_deleted: bool = False,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return every record for ``query`` in one ``records`` list."""
        records = list(self.query_all_iter(query, include_deleted=include_deleted, headers=headers))
        return {"records": records, "totalSize": len(records), "done": True}

    def search(self, search: str, *, headers: Mapping[str, str] | None = None) -> dict[str, Any]:
        """Run a fully formatted SOSL search, for example ``FIND {Waldo}``."""
        response = self._call_salesforce(
            "GET",
            f"{self.base_url}/search/",
            params={"q": search},
            headers=headers,
        )
        return _json_object(response)

    def quick_search(
        self, search: str, *, headers: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        """Wrap a plain search term in ``FIND {...}`` and run it as SOSL."""
        return self.search(f"FIND {{{search}}}", headers=headers)

    def _ensure_owned_url(self, url: str) -> None:
        if not isinstance(url, str):
            raise SalesforceUrlError("refusing to call a URL outside the authenticated instance")
        # Allow REST API URLs (base_url) and SOAP Metadata API URLs
        metadata_soap_base = f"{self.instance_url}/services/Soap/m/{self.version}"
        if not (url.startswith(f"{self.base_url}/") or url.startswith(f"{metadata_soap_base}")):
            raise SalesforceUrlError("refusing to call a URL outside the authenticated instance")

    def _send(self, method: str, url: str, kwargs: dict[str, Any]) -> requests.Response:
        try:
            response = self.session.request(
                method,
                url,
                allow_redirects=False,
                timeout=self.request_timeout,
                **kwargs,
            )
        except requests.RequestException as exc:
            raise _RetryableTransportError(exc) from exc

        if response.status_code in _RETRYABLE_STATUS:
            raise _RetryableResponseError(response)
        return response

    def _call_salesforce(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        json: object | None = None,
        headers: Mapping[str, str] | None = None,
        data: bytes | None = None,
        stream: bool = False,
    ) -> requests.Response:
        self._ensure_owned_url(url)

        merged = dict(self.headers)
        for key, value in (headers or {}).items():
            if key.lower() == "authorization":
                raise ValueError("Authorization header is managed by Salesforce")
            merged[key] = value

        kwargs: dict[str, Any] = {
            "params": params,
            "json": json,
            "headers": merged,
        }
        if data is not None:
            kwargs["data"] = data
        if stream:
            kwargs["stream"] = True
        verb = method.upper()

        if verb in _RETRYABLE_METHODS:
            retryer: Retrying = Retrying(
                stop=stop_after_attempt(_MAX_ATTEMPTS),
                wait=wait_exponential_jitter(multiplier=0.05, max=1.0),
                retry=retry_if_exception_type((_RetryableResponseError, _RetryableTransportError)),
                reraise=True,
            )
            try:
                response = retryer(self._send, verb, url, kwargs)
            except _RetryableResponseError as exc:
                response = exc.response
            except _RetryableTransportError as exc:
                raise exc.error from exc
        else:
            try:
                response = self._send(verb, url, kwargs)
            except _RetryableResponseError as exc:
                response = exc.response
            except _RetryableTransportError as exc:
                raise exc.error from exc

        if 300 <= response.status_code < 400:
            raise SalesforceGeneralError(
                url=url,
                status=response.status_code,
                content="redirect not followed",
            )
        if response.status_code >= 400:
            self._raise_for_status(response, url)
        self.last_headers = dict(response.headers)
        return response

    @staticmethod
    def _raise_for_status(response: requests.Response, url: str) -> None:
        payload = _decode(response)
        error_code = payload.get("errorCode") if isinstance(payload, dict) else None
        status = response.status_code

        error_class: type[SalesforceError]
        if status == 401:
            error_class = SalesforceExpiredSession
        elif status == 403:
            error_class = SalesforceRefusedRequest
        elif status == 404:
            error_class = SalesforceResourceNotFound
        elif status == 400 and error_code == "MORE_THAN_ONE_RECORD":
            raise SalesforceMoreThanOneRecord(url=url, status=status, content=payload)
        elif status == 400:
            error_class = SalesforceMalformedRequest
        else:
            error_class = SalesforceGeneralError

        raise error_class(url=url, status=status, content=payload)
