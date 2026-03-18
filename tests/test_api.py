from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
import responses

from apexbridge import DEFAULT_API_VERSION, Salesforce, SalesforceLogin, SFType
from apexbridge._urls import SalesforceUrlError, validate_instance_path
from apexbridge.exceptions import (
    SalesforceError,
    SalesforceExpiredSession,
    SalesforceGeneralError,
    SalesforceMalformedRequest,
    SalesforceMoreThanOneRecord,
    SalesforceRefusedRequest,
    SalesforceResourceNotFound,
)

INSTANCE = "https://acme.my.salesforce.com"
SESSION_ID = "00Dxx0000001gPQ!AQ4AQ"
VERSION = "v60.0"
BASE = f"{INSTANCE}/services/data/{VERSION}"
ACCOUNT_URL = f"{BASE}/sobjects/Account"
RECORD_ID = "001xx000003DGb2AAG"
RECORD_URL = f"{ACCOUNT_URL}/{RECORD_ID}"


def _client(**overrides: Any) -> Salesforce:
    params: dict[str, Any] = {
        "instance_url": INSTANCE,
        "session_id": SESSION_ID,
        "version": VERSION,
    }
    params.update(overrides)
    return Salesforce(**params)


def _json_body(request: requests.PreparedRequest) -> dict[str, Any]:
    body = request.body
    if isinstance(body, bytes):
        body = body.decode("utf-8")
    assert isinstance(body, str)
    return cast("dict[str, Any]", json.loads(body))


def _query(request: requests.PreparedRequest) -> dict[str, list[str]]:
    return parse_qs(str(urlsplit(request.url).query))


def test_constructor_builds_base_url_and_auth_headers() -> None:
    sf = _client()

    assert sf.instance_url == INSTANCE
    assert sf.base_url == BASE
    assert sf.version == VERSION
    assert sf.session_id == SESSION_ID
    assert sf.headers == {
        "Authorization": f"Bearer {SESSION_ID}",
        "Content-Type": "application/json",
    }
    assert isinstance(sf.session, requests.Session)


def test_constructor_uses_default_version() -> None:
    sf = Salesforce(instance_url=INSTANCE, session_id=SESSION_ID)

    assert sf.version == DEFAULT_API_VERSION
    assert sf.base_url.endswith(f"/services/data/{DEFAULT_API_VERSION}")


@pytest.mark.parametrize(
    ("instance_url", "session_id"),
    [(INSTANCE, None), (None, SESSION_ID), (None, None)],
)
def test_constructor_requires_both_halves(instance_url: str | None, session_id: str | None) -> None:
    with pytest.raises(ValueError, match="required"):
        Salesforce(instance_url=instance_url, session_id=session_id)


def test_constructor_rejects_blank_session_id() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        _client(session_id="   ")


@pytest.mark.parametrize(
    "instance_url",
    [
        "http://acme.my.salesforce.com",
        "https://evil.example.com",
        "https://acme.my.salesforce.com/path",
    ],
)
def test_constructor_rejects_untrusted_instance_url(instance_url: str) -> None:
    with pytest.raises(SalesforceUrlError):
        _client(instance_url=instance_url)


@pytest.mark.parametrize("version", ["62.0", "v62", "v62.0/../secret", ""])
def test_constructor_rejects_invalid_version(version: str) -> None:
    with pytest.raises(SalesforceUrlError, match="API version"):
        _client(version=version)


def test_constructor_rejects_non_string_version() -> None:
    with pytest.raises(SalesforceUrlError, match="API version"):
        _client(version=cast("Any", 62))


@pytest.mark.parametrize("timeout", [0, -1.0])
def test_constructor_rejects_non_positive_timeout(timeout: float) -> None:
    with pytest.raises(ValueError, match="positive"):
        _client(request_timeout=timeout)


def test_constructor_accepts_injected_session() -> None:
    session = requests.Session()
    sf = _client(session=session)

    assert sf.session is session


def test_constructor_rejects_login_and_explicit_credentials() -> None:
    login = SalesforceLogin(instance_url=INSTANCE, session_id=SESSION_ID)
    with pytest.raises(ValueError, match="not both"):
        Salesforce(instance_url=INSTANCE, session_id=SESSION_ID, login=login)


@responses.activate
def test_from_login_reuses_session_and_headers_without_network() -> None:
    login = SalesforceLogin(instance_url=INSTANCE, session_id=SESSION_ID, client_id="cid")
    sf = Salesforce.from_login(login, version=VERSION)

    assert sf.session is login.session
    assert sf.session_id == login.session_id
    assert sf.instance_url == login.instance_url
    assert sf.headers["Sforce-Call-Options"] == "client_id=cid"
    assert not responses.calls


def test_from_login_honours_explicit_session() -> None:
    login = SalesforceLogin(instance_url=INSTANCE, session_id=SESSION_ID)
    session = requests.Session()

    assert Salesforce.from_login(login, session=session).session is session


def test_custom_headers_are_merged() -> None:
    sf = _client(headers={"X-Trace": "abc"})

    assert sf.headers["X-Trace"] == "abc"
    assert sf.headers["Authorization"] == f"Bearer {SESSION_ID}"


@pytest.mark.parametrize("key", ["Authorization", "authorization"])
def test_authorization_header_cannot_be_overridden(key: str) -> None:
    with pytest.raises(ValueError, match="managed by Salesforce"):
        _client(headers={key: "Bearer other"})


def test_repr_never_contains_the_session_id() -> None:
    sf = _client()

    assert SESSION_ID not in repr(sf)
    assert SESSION_ID not in repr(sf.Account)


def test_dynamic_attribute_returns_sftype() -> None:
    sobject = _client().Account

    assert isinstance(sobject, SFType)
    assert sobject.object_name == "Account"
    assert sobject.base_url == ACCOUNT_URL


@pytest.mark.parametrize("name", ["Not-An-Object", "Account/../Contact", "1Account", ""])
def test_dynamic_attribute_rejects_invalid_names(name: str) -> None:
    with pytest.raises(AttributeError):
        getattr(_client(), name)


def test_private_attributes_are_not_proxied() -> None:
    assert not hasattr(_client(), "_missing")


def test_sftype_rejects_invalid_object_name() -> None:
    with pytest.raises(SalesforceUrlError, match="SObject name"):
        SFType(_client(), "Account/../Contact")

    with pytest.raises(SalesforceUrlError, match="SObject name"):
        SFType(_client(), cast("Any", 5))


@responses.activate
def test_create_posts_json_and_returns_payload() -> None:
    payload = {"id": RECORD_ID, "success": True, "errors": []}
    responses.post(f"{ACCOUNT_URL}/", json=payload, status=201)

    result = _client().Account.create({"Name": "Acme"})

    assert result == payload
    request = responses.calls[0].request
    assert request.method == "POST"
    assert _json_body(request) == {"Name": "Acme"}
    assert request.headers["Authorization"] == f"Bearer {SESSION_ID}"


@responses.activate
def test_create_rejects_non_object_response() -> None:
    responses.post(f"{ACCOUNT_URL}/", json=["unexpected"], status=201)

    with pytest.raises(SalesforceGeneralError):
        _client().Account.create({"Name": "Acme"})


@responses.activate
def test_get_returns_record() -> None:
    responses.get(RECORD_URL, json={"Id": RECORD_ID, "Name": "Acme"})

    assert _client().Account.get(RECORD_ID)["Name"] == "Acme"
    assert responses.calls[0].request.method == "GET"


@pytest.mark.parametrize("record_id", ["", "short", "001/../002", "001xx000003DGb2AAG/extra"])
def test_record_id_validation_blocks_path_injection(record_id: str) -> None:
    with pytest.raises(SalesforceUrlError, match="record ID"):
        _client().Account.get(record_id)

    assert not responses.calls


@responses.activate
def test_get_by_custom_id_quotes_the_value() -> None:
    responses.get(f"{ACCOUNT_URL}/External_Id__c/a%2Fb%3Fc%3Dd", json={"Id": RECORD_ID})

    assert _client().Account.get_by_custom_id("External_Id__c", "a/b?c=d")["Id"] == RECORD_ID


@pytest.mark.parametrize("field", ["External/../Id", "1Bad", ""])
def test_get_by_custom_id_rejects_invalid_field(field: str) -> None:
    with pytest.raises(SalesforceUrlError, match="field name"):
        _client().Account.get_by_custom_id(field, "value")


def test_get_by_custom_id_rejects_blank_value() -> None:
    with pytest.raises(SalesforceUrlError, match="custom id"):
        _client().Account.get_by_custom_id("External_Id__c", "   ")


@responses.activate
def test_update_sends_patch_and_returns_none() -> None:
    responses.patch(RECORD_URL, status=204, body="")

    _client().Account.update(RECORD_ID, {"Name": "New"})
    request = responses.calls[0].request
    assert request.method == "PATCH"
    assert _json_body(request) == {"Name": "New"}


def test_update_validates_record_id() -> None:
    with pytest.raises(SalesforceUrlError, match="record ID"):
        _client().Account.update("bad", {"Name": "New"})


@responses.activate
def test_upsert_patches_external_id_field() -> None:
    responses.patch(
        f"{ACCOUNT_URL}/External_Id__c/EXT-1",
        json={"id": RECORD_ID, "success": True, "errors": []},
        status=201,
    )

    result = _client().Account.upsert({"External_Id__c": "EXT-1", "Name": "Acme"}, "External_Id__c")

    assert result is not None
    assert result["id"] == RECORD_ID
    assert _json_body(responses.calls[0].request)["External_Id__c"] == "EXT-1"


@responses.activate
def test_upsert_returns_none_without_a_body() -> None:
    responses.patch(f"{ACCOUNT_URL}/External_Id__c/EXT-1", status=204, body="")

    assert _client().Account.upsert({"External_Id__c": "EXT-1"}, "External_Id__c") is None


@responses.activate
def test_upsert_rejects_non_object_response() -> None:
    responses.patch(f"{ACCOUNT_URL}/External_Id__c/EXT-1", body="plain text", status=200)

    with pytest.raises(SalesforceGeneralError):
        _client().Account.upsert({"External_Id__c": "EXT-1"}, "External_Id__c")


def test_upsert_requires_the_external_id_field() -> None:
    with pytest.raises(ValueError, match="missing external id field"):
        _client().Account.upsert({"Name": "Acme"}, "External_Id__c")


def test_upsert_rejects_blank_external_id() -> None:
    with pytest.raises(SalesforceUrlError, match="must not be empty"):
        _client().Account.upsert({"External_Id__c": "   "}, "External_Id__c")


def test_upsert_rejects_invalid_field() -> None:
    with pytest.raises(SalesforceUrlError, match="field name"):
        _client().Account.upsert({"bad": "1"}, cast("Any", 5))


@responses.activate
def test_delete_sends_delete_and_returns_none() -> None:
    responses.delete(RECORD_URL, status=204, body="")

    _client().Account.delete(RECORD_ID)
    assert responses.calls[0].request.method == "DELETE"


def test_delete_validates_record_id() -> None:
    with pytest.raises(SalesforceUrlError, match="record ID"):
        _client().Account.delete("bad")


@responses.activate
def test_metadata_describes_the_object() -> None:
    responses.get(f"{ACCOUNT_URL}/describe/", json={"name": "Account"})

    assert _client().Account.metadata() == {"name": "Account"}


@responses.activate
def test_describe_aliases_metadata() -> None:
    responses.get(f"{ACCOUNT_URL}/describe/", json={"name": "Account"})

    assert _client().Account.describe() == {"name": "Account"}


@responses.activate
def test_describe_layout_hits_layout_endpoint() -> None:
    responses.get(f"{ACCOUNT_URL}/describe/layouts/", json={"layouts": []})

    assert _client().Account.describe_layout() == {"layouts": []}


@responses.activate
def test_updated_formats_datetime_bounds() -> None:
    responses.get(f"{ACCOUNT_URL}/updated/", json={"ids": []})

    _client().Account.updated(
        datetime(2024, 1, 1, tzinfo=timezone.utc),
        datetime(2024, 1, 2, tzinfo=timezone.utc),
    )

    query = _query(responses.calls[0].request)
    assert query["start"] == ["2024-01-01T00:00:00+00:00"]
    assert query["end"] == ["2024-01-02T00:00:00+00:00"]


@responses.activate
def test_updated_accepts_iso_strings() -> None:
    responses.get(f"{ACCOUNT_URL}/updated/", json={"ids": []})

    _client().Account.updated("2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")

    assert _query(responses.calls[0].request)["start"] == ["2024-01-01T00:00:00Z"]


@pytest.mark.parametrize("bound", ["", "   ", cast("Any", 5)])
def test_updated_rejects_invalid_timestamps(bound: Any) -> None:
    with pytest.raises(ValueError, match="timestamps"):
        _client().Account.updated(bound, "2024-01-02T00:00:00Z")

    assert not responses.calls


@responses.activate
def test_deleted_formats_bounds() -> None:
    responses.get(f"{ACCOUNT_URL}/deleted/", json={"deletedRecords": []})

    _client().Account.deleted("2024-01-01T00:00:00Z", "2024-01-02T00:00:00Z")

    assert _query(responses.calls[0].request)["end"] == ["2024-01-02T00:00:00Z"]


@responses.activate
def test_apexecute_posts_to_apexrest() -> None:
    responses.post(f"{BASE}/apexrest/cases/close", json={"ok": True})

    assert _client().apexecute("cases/close", {"Id": RECORD_ID}) == {"ok": True}
    request = responses.calls[0].request
    assert request.url == f"{BASE}/apexrest/cases/close"
    assert _json_body(request) == {"Id": RECORD_ID}


@responses.activate
def test_apexecute_get_without_body_returns_none() -> None:
    responses.get(f"{BASE}/apexrest/status", status=200, body="")

    assert _client().apexecute("status", method="GET") is None


def test_apexecute_rejects_unsupported_method() -> None:
    with pytest.raises(ValueError, match="unsupported method"):
        _client().apexecute("cases", method="TRACE")


@pytest.mark.parametrize("action", ["", " leading", "../admin", "/leading-slash"])
def test_apexecute_rejects_untrusted_actions(action: str) -> None:
    with pytest.raises((SalesforceUrlError, ValueError)):
        _client().apexecute(action)

    assert not responses.calls


def test_call_salesforce_rejects_foreign_urls() -> None:
    with pytest.raises(SalesforceUrlError, match="outside the authenticated instance"):
        _client()._call_salesforce("GET", "https://evil.example/steal")

    with pytest.raises(SalesforceUrlError, match="outside the authenticated instance"):
        _client()._call_salesforce("GET", cast("Any", None))

    assert not responses.calls


def test_per_call_authorization_override_is_rejected() -> None:
    with pytest.raises(ValueError, match="managed by Salesforce"):
        _client().Account.get(RECORD_ID, headers={"Authorization": "Bearer other"})


@responses.activate
def test_per_call_headers_are_merged() -> None:
    responses.get(RECORD_URL, json={"Id": RECORD_ID})

    _client().Account.get(RECORD_ID, headers={"X-Trace": "abc"})

    request = responses.calls[0].request
    assert request.headers["X-Trace"] == "abc"
    assert request.headers["Authorization"] == f"Bearer {SESSION_ID}"


@responses.activate
def test_redirects_are_not_followed() -> None:
    responses.get(RECORD_URL, status=302, headers={"Location": "https://evil.example/"})

    with pytest.raises(SalesforceGeneralError, match="redirect not followed"):
        _client().Account.get(RECORD_ID)

    assert len(responses.calls) == 1


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (401, {"errorCode": "INVALID_SESSION_ID"}, SalesforceExpiredSession),
        (403, {"errorCode": "REQUEST_LIMIT_EXCEEDED"}, SalesforceRefusedRequest),
        (404, {"errorCode": "NOT_FOUND"}, SalesforceResourceNotFound),
        (400, {"errorCode": "MALFORMED_QUERY"}, SalesforceMalformedRequest),
        (400, {"errorCode": "MORE_THAN_ONE_RECORD"}, SalesforceMoreThanOneRecord),
        (500, {"errorCode": "UNKNOWN_EXCEPTION"}, SalesforceGeneralError),
    ],
)
@responses.activate
def test_salesforce_errors_map_to_exception_classes(
    status: int, payload: dict[str, Any], expected: type[SalesforceError]
) -> None:
    responses.get(RECORD_URL, status=status, json=payload)

    with pytest.raises(expected) as info:
        _client().Account.get(RECORD_ID)

    assert info.value.status == status
    assert info.value.content == payload
    assert info.value.url == RECORD_URL


@responses.activate
def test_non_json_error_body_is_preserved() -> None:
    responses.get(RECORD_URL, status=500, body="<html>boom</html>", content_type="text/html")

    with pytest.raises(SalesforceGeneralError) as info:
        _client().Account.get(RECORD_ID)

    assert info.value.content == "<html>boom</html>"


@responses.activate
def test_idempotent_requests_retry_transient_statuses() -> None:
    responses.get(RECORD_URL, status=503, json={"errorCode": "UNAVAILABLE"})
    responses.get(RECORD_URL, json={"Id": RECORD_ID})

    assert _client().Account.get(RECORD_ID) == {"Id": RECORD_ID}
    assert len(responses.calls) == 2


@responses.activate
def test_create_does_not_retry_transient_statuses() -> None:
    responses.post(f"{ACCOUNT_URL}/", status=500, json={"errorCode": "UNKNOWN_EXCEPTION"})

    with pytest.raises(SalesforceGeneralError):
        _client().Account.create({"Name": "Acme"})

    assert len(responses.calls) == 1


@responses.activate
def test_idempotent_requests_retry_transport_errors() -> None:
    responses.get(RECORD_URL, body=requests.ConnectionError("boom"))
    responses.get(RECORD_URL, json={"Id": RECORD_ID})

    assert _client().Account.get(RECORD_ID) == {"Id": RECORD_ID}
    assert len(responses.calls) == 2


@responses.activate
def test_transport_errors_propagate_after_retries() -> None:
    for _ in range(3):
        responses.get(RECORD_URL, body=requests.ConnectionError("boom"))

    with pytest.raises(requests.ConnectionError, match="boom"):
        _client().Account.get(RECORD_ID)

    assert len(responses.calls) == 3


@responses.activate
def test_create_transport_errors_propagate_without_retry() -> None:
    responses.post(f"{ACCOUNT_URL}/", body=requests.ConnectionError("down"))

    with pytest.raises(requests.ConnectionError, match="down"):
        _client().Account.create({"Name": "Acme"})

    assert len(responses.calls) == 1


@responses.activate
def test_retries_exhaust_and_raise_the_last_status_error() -> None:
    for _ in range(3):
        responses.get(RECORD_URL, status=502, json={"errorCode": "BAD_GATEWAY"})

    with pytest.raises(SalesforceGeneralError) as info:
        _client().Account.get(RECORD_ID)

    assert info.value.status == 502
    assert len(responses.calls) == 3


@pytest.mark.parametrize(
    "path",
    [
        "/services/data/v60.0/query/01g-2000",
        "/services/data/v62.0/query?q=SELECT+Id+FROM+Account",
        "/services/data/v60.0/sobjects/Account/describe/",
    ],
)
def test_validate_instance_path_accepts_service_paths(path: str) -> None:
    assert validate_instance_path(path) == path


@pytest.mark.parametrize(
    "path",
    [
        "",
        "   ",
        "services/data/v60.0",
        "https://evil.example/services/data/v60.0",
        "//evil.example/services/data/v60.0",
        "/services/other/v60.0",
        "/services/data/../secret",
        "/services/data/v60.0/%2e%2e/secret",
        "/services/data/v60.0%2f..%2fsecret",
        "\\services\\data\\v60.0",
        "/services/data/v60.0/query#fragment",
        "/services/data//query",
        "/services/data/v60.0/que ry",
        "/services/data/v60.0/que\u0000ry",
    ],
)
def test_validate_instance_path_rejects_untrusted_paths(path: str) -> None:
    with pytest.raises(SalesforceUrlError):
        validate_instance_path(path)


def test_validate_instance_path_rejects_non_strings() -> None:
    with pytest.raises(SalesforceUrlError, match="non-empty string"):
        validate_instance_path(cast("Any", 123))


@responses.activate
def test_call_salesforce_exposes_limit_header() -> None:
    sf = _client()
    assert sf.last_headers == {}
    responses.get(
        f"{BASE}/sobjects/",
        json={"sobjects": []},
        headers={"Sforce-Limit-Info": "api-usage=100/15000"},
    )
    sf.describe()
    assert sf.last_headers.get("Sforce-Limit-Info") == "api-usage=100/15000"
