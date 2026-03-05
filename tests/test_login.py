from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import parse_qs

import jwt
import pytest
import requests
import responses
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from apexbridge import SalesforceLogin
from apexbridge._urls import SalesforceUrlError
from apexbridge.exceptions import SalesforceAuthenticationFailed

INSTANCE = "https://acme.my.salesforce.com"
TOKEN_URL = "https://login.salesforce.com/services/oauth2/token"
TEST_TOKEN_URL = "https://test.salesforce.com/services/oauth2/token"
JWT_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
SESSION_ID = "00Dxx0000001gPQ!AQ4AQ"
ACCESS_TOKEN = "SECRET-ACCESS-TOKEN"


def _form(request: requests.PreparedRequest) -> dict[str, list[str]]:
    body = request.body
    if isinstance(body, bytes):
        body = body.decode("utf-8")
    assert isinstance(body, str), body
    return parse_qs(body)


def _token_json(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "access_token": ACCESS_TOKEN,
        "instance_url": INSTANCE,
        "token_type": "Bearer",
        "id": "https://login.salesforce.com/id/00Dxx/005xx",
        "issued_at": "1700000000000",
    }
    payload.update(overrides)
    return payload


@pytest.fixture(scope="module")
def rsa_keys() -> tuple[str, str]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    public_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )
    return private_pem, public_pem


@responses.activate
def test_direct_login_makes_no_network_call() -> None:
    login = SalesforceLogin(instance_url=f"{INSTANCE}/", session_id=SESSION_ID)

    assert login.instance_url == INSTANCE
    assert login.instance == INSTANCE
    assert login.session_id == SESSION_ID
    assert not responses.calls


@responses.activate
def test_direct_login_requires_both_halves() -> None:
    with pytest.raises(ValueError, match="provided together"):
        SalesforceLogin(instance_url=INSTANCE)

    with pytest.raises(ValueError, match="provided together"):
        SalesforceLogin(session_id=SESSION_ID)

    assert not responses.calls


def test_empty_session_id_is_rejected() -> None:
    with pytest.raises(ValueError, match="session_id must be a non-empty string"):
        SalesforceLogin(instance_url=INSTANCE, session_id="   ")


@responses.activate
def test_password_login_posts_form_and_appends_security_token() -> None:
    responses.add(responses.POST, TOKEN_URL, json=_token_json(), status=200)

    login = SalesforceLogin(
        username="me@example.com",
        password="pw",
        security_token="tok",
        consumer_key="key",
        consumer_secret="secret",
    )

    assert login.session_id == ACCESS_TOKEN
    assert login.instance_url == INSTANCE
    assert len(responses.calls) == 1
    request = responses.calls[0].request
    assert request.url == TOKEN_URL
    form = _form(request)
    assert form["grant_type"] == ["password"]
    assert form["username"] == ["me@example.com"]
    assert form["password"] == ["pwtok"]
    assert form["client_id"] == ["key"]
    assert form["client_secret"] == ["secret"]


@responses.activate
def test_password_login_without_security_token() -> None:
    responses.add(responses.POST, TOKEN_URL, json=_token_json(), status=200)

    SalesforceLogin(
        username="me@example.com",
        password="pw",
        consumer_key="key",
        consumer_secret="secret",
    )

    assert _form(responses.calls[0].request)["password"] == ["pw"]


@responses.activate
def test_client_credentials_login_sends_no_user_credentials() -> None:
    responses.add(responses.POST, TOKEN_URL, json=_token_json(), status=200)

    login = SalesforceLogin(consumer_key="key", consumer_secret="secret")

    assert login.instance_url == INSTANCE
    form = _form(responses.calls[0].request)
    assert form["grant_type"] == ["client_credentials"]
    assert form["client_id"] == ["key"]
    assert "username" not in form
    assert "password" not in form


@responses.activate
def test_jwt_login_signs_a_verifiable_assertion(rsa_keys: tuple[str, str]) -> None:
    private_pem, public_pem = rsa_keys
    responses.add(responses.POST, TEST_TOKEN_URL, json=_token_json(), status=200)

    SalesforceLogin(
        username="me@example.com",
        consumer_key="key",
        consumer_secret="secret",
        privatekey=private_pem,
        domain="test",
        jwt_expiration=600,
    )

    form = _form(responses.calls[0].request)
    assert form["grant_type"] == [JWT_GRANT]
    assert "client_secret" not in form
    claims = jwt.decode(
        form["assertion"][0],
        public_pem,
        algorithms=["RS256"],
        audience="https://test.salesforce.com",
    )
    assert claims["iss"] == "key"
    assert claims["sub"] == "me@example.com"
    assert 590 <= claims["exp"] - int(time.time()) <= 601


@responses.activate
def test_jwt_login_reads_key_from_file(tmp_path: Path, rsa_keys: tuple[str, str]) -> None:
    private_pem, _ = rsa_keys
    key_file = tmp_path / "server.key"
    key_file.write_text(private_pem, encoding="utf-8")
    responses.add(responses.POST, TOKEN_URL, json=_token_json(), status=200)

    SalesforceLogin(
        username="me@example.com",
        consumer_key="key",
        consumer_secret="secret",
        privatekey_file=key_file,
    )

    assert _form(responses.calls[0].request)["grant_type"] == [JWT_GRANT]


@responses.activate
def test_invalid_private_key_is_reported_before_any_request() -> None:
    with pytest.raises(SalesforceAuthenticationFailed) as caught:
        SalesforceLogin(
            username="me@example.com",
            consumer_key="key",
            consumer_secret="secret",
            privatekey="not-a-pem",
        )

    assert caught.value.code == "invalid_private_key"
    assert not responses.calls


@responses.activate
def test_oauth_error_payload_becomes_authentication_failure() -> None:
    responses.add(
        responses.POST,
        TOKEN_URL,
        json={"error": "invalid_grant", "error_description": "authentication failure"},
        status=400,
    )

    with pytest.raises(SalesforceAuthenticationFailed) as caught:
        SalesforceLogin(
            username="me@example.com",
            password="pw",
            consumer_key="key",
            consumer_secret="secret",
        )

    error = caught.value
    assert error.code == "invalid_grant"
    assert error.status == 400
    assert "authentication failure" in str(error)


@responses.activate
def test_non_json_error_body_is_summarised_and_truncated() -> None:
    responses.add(responses.POST, TOKEN_URL, body="<html>bad gateway</html>", status=502)

    with pytest.raises(SalesforceAuthenticationFailed) as caught:
        SalesforceLogin(consumer_key="key", consumer_secret="secret")

    assert caught.value.code == "http_502"
    assert caught.value.status == 502
    assert "bad gateway" in str(caught.value)


@responses.activate
def test_redirect_from_token_endpoint_is_not_followed() -> None:
    responses.add(
        responses.POST,
        TOKEN_URL,
        status=302,
        headers={"Location": "http://attacker.example/steal"},
    )

    with pytest.raises(SalesforceAuthenticationFailed) as caught:
        SalesforceLogin(consumer_key="key", consumer_secret="secret")

    assert caught.value.code == "http_302"
    assert len(responses.calls) == 1
    assert responses.calls[0].request.url == TOKEN_URL


@responses.activate
def test_transport_error_becomes_authentication_failure() -> None:
    responses.add(responses.POST, TOKEN_URL, body=requests.ConnectionError("connection refused"))

    with pytest.raises(SalesforceAuthenticationFailed) as caught:
        SalesforceLogin(consumer_key="key", consumer_secret="secret")

    assert caught.value.code == "ConnectionError"


@responses.activate
def test_missing_token_field_is_a_malformed_response() -> None:
    responses.add(responses.POST, TOKEN_URL, json={"instance_url": INSTANCE}, status=200)

    with pytest.raises(SalesforceAuthenticationFailed) as caught:
        SalesforceLogin(consumer_key="key", consumer_secret="secret")

    assert caught.value.code == "invalid_response"
    assert "access_token" in str(caught.value)


@responses.activate
def test_non_json_success_body_is_a_malformed_response() -> None:
    responses.add(responses.POST, TOKEN_URL, body="<html>ok</html>", status=200)

    with pytest.raises(SalesforceAuthenticationFailed) as caught:
        SalesforceLogin(consumer_key="key", consumer_secret="secret")

    assert caught.value.code == "invalid_response"
    assert "non-JSON" in str(caught.value)


@responses.activate
def test_malformed_response_never_echoes_the_access_token() -> None:
    responses.add(
        responses.POST,
        TOKEN_URL,
        json={"access_token": ACCESS_TOKEN, "instance_url": "https://attacker.example"},
        status=200,
    )

    with pytest.raises(SalesforceAuthenticationFailed) as caught:
        SalesforceLogin(consumer_key="key", consumer_secret="secret")

    assert caught.value.code == "invalid_response"
    assert ACCESS_TOKEN not in str(caught.value)


@responses.activate
def test_client_id_is_sent_as_call_options_header() -> None:
    responses.add(responses.POST, TOKEN_URL, json=_token_json(), status=200)

    login = SalesforceLogin(consumer_key="key", consumer_secret="secret", client_id="MyApp")

    assert login.headers["Sforce-Call-Options"] == "client_id=MyApp"
    assert responses.calls[0].request.headers["Sforce-Call-Options"] == "client_id=MyApp"


@responses.activate
def test_custom_session_and_proxies_are_reused() -> None:
    session = requests.Session()
    responses.add(responses.POST, TOKEN_URL, json=_token_json(), status=200)

    login = SalesforceLogin(
        consumer_key="key",
        consumer_secret="secret",
        session=session,
        proxies={"https": "http://proxy.internal:8080"},
    )

    assert login.session is session
    assert session.proxies["https"] == "http://proxy.internal:8080"


def test_repr_never_contains_the_session_id() -> None:
    login = SalesforceLogin(instance_url=INSTANCE, session_id=SESSION_ID)

    assert SESSION_ID not in repr(login)
    assert INSTANCE in repr(login)


@pytest.mark.parametrize(
    ("domain", "expected_host"),
    [
        (None, "login.salesforce.com"),
        ("login", "login.salesforce.com"),
        ("test", "test.salesforce.com"),
        ("acme", "acme.my.salesforce.com"),
        ("acme.my.salesforce.com", "acme.my.salesforce.com"),
    ],
)
def test_login_domain_resolution(domain: str | None, expected_host: str) -> None:
    login = SalesforceLogin(instance_url=INSTANCE, session_id=SESSION_ID, domain=domain)

    assert login.login_url == f"https://{expected_host}/services/oauth2/token"


def test_sandbox_flag_selects_test_domain() -> None:
    login = SalesforceLogin(instance_url=INSTANCE, session_id=SESSION_ID, sandbox=True)

    assert login.login_host == "test.salesforce.com"


def test_explicit_domain_wins_over_sandbox_flag() -> None:
    login = SalesforceLogin(
        instance_url=INSTANCE, session_id=SESSION_ID, sandbox=True, domain="acme"
    )

    assert login.login_host == "acme.my.salesforce.com"


@pytest.mark.parametrize(
    "domain",
    [
        "",
        "   ",
        "evil.com",
        "https://login.salesforce.com",
        "acme/path",
        "acme.my.salesforce.com.attacker.example",
        "acme:8443",
    ],
)
def test_invalid_domain_is_rejected(domain: str) -> None:
    with pytest.raises(SalesforceUrlError):
        SalesforceLogin(instance_url=INSTANCE, session_id=SESSION_ID, domain=domain)


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "acme.my.salesforce.com",
        "http://acme.my.salesforce.com",
        "https://attacker.example",
        "https://user:pass@acme.my.salesforce.com",
        "https://acme.my.salesforce.com:8443",
        "https://acme.my.salesforce.com:notaport",
        "https://acme.my.salesforce.com/services/data",
        "https://acme.my.salesforce.com?x=1",
        "https://acme.my.salesforce.com#fragment",
        "https://acme.my.salesforce.com\\@attacker.example",
        "https:///missing-host",
    ],
)
def test_unsafe_instance_urls_are_rejected(bad_url: str) -> None:
    with pytest.raises(SalesforceUrlError):
        SalesforceLogin(instance_url=bad_url, session_id=SESSION_ID)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://acme.my.salesforce.com/", INSTANCE),
        ("HTTPS://ACME.MY.SALESFORCE.COM", INSTANCE),
        ("https://acme.my.salesforce.com:443", INSTANCE),
    ],
)
def test_instance_url_is_canonicalised(raw: str, expected: str) -> None:
    assert SalesforceLogin(instance_url=raw, session_id=SESSION_ID).instance_url == expected


def test_missing_arguments_raise_with_guidance() -> None:
    with pytest.raises(ValueError, match="insufficient login arguments"):
        SalesforceLogin(username="me@example.com")

    with pytest.raises(ValueError, match="insufficient login arguments"):
        SalesforceLogin()


@pytest.mark.parametrize("timeout", [0, -1.0])
def test_non_positive_request_timeout_is_rejected(timeout: float) -> None:
    with pytest.raises(ValueError, match="request_timeout must be positive"):
        SalesforceLogin(instance_url=INSTANCE, session_id=SESSION_ID, request_timeout=timeout)


def test_non_positive_jwt_expiration_is_rejected(rsa_keys: tuple[str, str]) -> None:
    private_pem, _ = rsa_keys

    with pytest.raises(ValueError, match="jwt_expiration must be positive"):
        SalesforceLogin(
            username="me@example.com",
            consumer_key="key",
            consumer_secret="secret",
            privatekey=private_pem,
            jwt_expiration=0,
        )
