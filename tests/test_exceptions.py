from __future__ import annotations

import pickle

import pytest

import apexbridge
from apexbridge import exceptions as exc

URL = "https://acme.my.salesforce.com/services/data/v62.0/sobjects/Contact/003000000000001"
PAYLOAD = (
    '[{"errorCode": "REQUIRED_FIELD_MISSING", '
    '"message": "Required fields are missing: [LastName]"}]'
)


def test_base_error_exposes_rest_payload_fields() -> None:
    error = exc.SalesforceError(url=URL, status=400, resource_name="Contact", content=PAYLOAD)

    assert error.url == URL
    assert error.status == 400
    assert error.resource_name == "Contact"
    assert error.content == PAYLOAD
    assert str(error) == f"Unknown error occurred for {URL}. Response content: {PAYLOAD}"


def test_base_error_defaults_are_safe() -> None:
    error = exc.SalesforceError()

    assert error.url == ""
    assert error.status == 400
    assert error.resource_name == ""
    assert error.content is None
    assert str(error) == "Unknown error occurred for . Response content: None"


@pytest.mark.parametrize(
    ("error_type", "expected"),
    [
        (
            exc.SalesforceGeneralError,
            f"SalesforceGeneralError for {URL}. Response content: {PAYLOAD}",
        ),
        (
            exc.SalesforceMoreThanOneRecord,
            f"More than one record for {URL}. Response content: {PAYLOAD}",
        ),
        (exc.SalesforceMalformedRequest, f"Malformed request {URL}. Response content: {PAYLOAD}"),
        (exc.SalesforceExpiredSession, f"Expired session for {URL}. Response content: {PAYLOAD}"),
        (exc.SalesforceRefusedRequest, f"Request refused for {URL}. Response content: {PAYLOAD}"),
    ],
)
def test_subclasses_keep_upstream_message_wording(
    error_type: type[exc.SalesforceError], expected: str
) -> None:
    error = error_type(url=URL, status=500, resource_name="Contact", content=PAYLOAD)

    assert str(error) == expected
    assert error.status == 500


def test_resource_not_found_names_the_missing_resource() -> None:
    error = exc.SalesforceResourceNotFound(
        url=URL, status=404, resource_name="Contact", content="not found"
    )

    assert str(error) == "Resource Contact Not Found. Response content: not found"


def test_auth_failure_uses_oauth_code_and_message() -> None:
    error = exc.SalesforceAuthenticationFailed("invalid_grant", "authentication failure")

    assert error.code == "invalid_grant"
    assert error.message == "authentication failure"
    assert error.status == 401
    assert str(error) == "invalid_grant: authentication failure"


def test_auth_failure_accepts_an_http_status_code() -> None:
    error = exc.SalesforceAuthenticationFailed(400, "Bad Request")

    assert error.status == 400
    assert str(error) == "400: Bad Request"


@pytest.mark.parametrize(
    "error_type",
    [
        exc.SalesforceError,
        exc.SalesforceAuthenticationFailed,
        exc.SalesforceExpiredSession,
        exc.SalesforceGeneralError,
        exc.SalesforceMalformedRequest,
        exc.SalesforceMoreThanOneRecord,
        exc.SalesforceRefusedRequest,
        exc.SalesforceResourceNotFound,
    ],
)
def test_every_error_is_a_salesforce_error(error_type: type[exc.SalesforceError]) -> None:
    assert issubclass(error_type, exc.SalesforceError)
    assert issubclass(error_type, Exception)


def test_base_class_catches_specific_errors() -> None:
    with pytest.raises(apexbridge.SalesforceError) as caught:
        raise exc.SalesforceExpiredSession(url=URL, status=401, content="expired")

    assert caught.value.status == 401
    assert caught.value.content == "expired"


def test_repr_keeps_debug_fields_visible() -> None:
    error = exc.SalesforceMalformedRequest(
        url=URL, status=400, resource_name="Contact", content="bad field"
    )

    assert repr(error) == (
        f"SalesforceMalformedRequest(url={URL!r}, status=400, "
        "resource_name='Contact', content='bad field')"
    )


@pytest.mark.parametrize(
    "error",
    [
        exc.SalesforceError(url=URL, status=400, resource_name="Contact", content=PAYLOAD),
        exc.SalesforceResourceNotFound(
            url=URL, status=404, resource_name="Widget__c", content="missing"
        ),
    ],
)
def test_errors_pickle_without_losing_fields(error: exc.SalesforceError) -> None:
    restored = pickle.loads(pickle.dumps(error))

    assert type(restored) is type(error)
    assert repr(restored) == repr(error)
    assert restored.args == error.args


def test_auth_failure_pickles_code_and_message() -> None:
    error = exc.SalesforceAuthenticationFailed("invalid_client", "client is unknown")

    restored = pickle.loads(pickle.dumps(error))

    assert isinstance(restored, exc.SalesforceAuthenticationFailed)
    assert restored.code == "invalid_client"
    assert restored.message == "client is unknown"
    assert restored.status == error.status
    assert str(restored) == str(error)
