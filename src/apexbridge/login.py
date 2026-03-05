"""Authentication for Salesforce APIs.

Four ways to reach an org are supported, in this precedence order:

1. direct ``instance_url`` + ``session_id`` (no network call);
2. connected-app password flow;
3. JWT bearer flow (signed assertion, no interactive secret);
4. OAuth2 client-credentials flow.

Every token request goes to an HTTPS endpoint derived from a validated login
domain, and redirects are never followed, so credentials cannot be replayed to
another host.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path

import jwt
import requests
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from apexbridge._urls import normalise_login_domain, validate_instance_url
from apexbridge.exceptions import SalesforceAuthenticationFailed

__all__ = ["SalesforceLogin"]

_TOKEN_PATH = "/services/oauth2/token"
_JWT_BEARER_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
_ERROR_BODY_LIMIT = 500


class _OAuthTokenResponse(BaseModel):
    """Validated body of a successful Salesforce token response."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    access_token: str = Field(min_length=1)
    instance_url: str
    token_type: str = "Bearer"
    id: str | None = None
    issued_at: str | None = None
    signature: str | None = None
    scope: str | None = None

    @field_validator("instance_url")
    @classmethod
    def _validate_instance_url(cls, value: str) -> str:
        return validate_instance_url(value)


def _validation_summary(error: ValidationError) -> str:
    """Describe validation failures without echoing field values (tokens)."""
    parts: list[str] = []
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"]) or "<root>"
        parts.append(f"{location}: {item['msg']}")
    return "; ".join(parts)


def _parse_oauth_error(response: requests.Response) -> tuple[str, str]:
    """Extract ``(error, description)`` from a failed token response."""
    payload: object
    try:
        payload = response.json()
    except ValueError:
        payload = None

    if isinstance(payload, dict):
        code = payload.get("error") or f"http_{response.status_code}"
        description = payload.get("error_description") or payload.get("message") or ""
        return str(code), str(description)[:_ERROR_BODY_LIMIT]

    return f"http_{response.status_code}", response.text[:_ERROR_BODY_LIMIT]


class SalesforceLogin:
    """Resolve a Salesforce ``instance_url`` and ``session_id``.

    Args:
        username: Salesforce username, required by the password and JWT flows.
        password: Password for the password flow.
        security_token: Appended to ``password`` for the password flow.
        sandbox: Use ``test.salesforce.com`` when ``domain`` is not given.
        domain: ``"login"``, ``"test"``, a My Domain label (``"acme"``), or a
            full ``*.salesforce.com`` login host.
        consumer_key: Connected-app consumer key (OAuth ``client_id``).
        consumer_secret: Connected-app consumer secret.
        privatekey: PEM contents of the JWT signing key.
        privatekey_file: Path to a PEM key, used when ``privatekey`` is absent.
        jwt_expiration: Assertion lifetime in seconds.
        client_id: Sent as ``Sforce-Call-Options: client_id=...`` on every call.
        proxies: Mapping applied to the underlying session.
        session: Existing ``requests.Session`` to use instead of creating one.
        instance_url: Existing instance URL for the direct-session flow.
        session_id: Existing access token for the direct-session flow.
        request_timeout: Timeout in seconds for token requests.

    Raises:
        ValueError: The argument combination is incomplete or inconsistent.
        SalesforceUrlError: A domain or instance URL failed validation.
        SalesforceAuthenticationFailed: Salesforce rejected the credentials or
            returned a malformed token response.
    """

    def __init__(
        self,
        *,
        username: str | None = None,
        password: str | None = None,
        security_token: str | None = None,
        sandbox: bool = False,
        domain: str | None = None,
        consumer_key: str | None = None,
        consumer_secret: str | None = None,
        privatekey: str | None = None,
        privatekey_file: str | Path | None = None,
        jwt_expiration: int = 300,
        client_id: str | None = None,
        proxies: Mapping[str, str] | None = None,
        session: requests.Session | None = None,
        instance_url: str | None = None,
        session_id: str | None = None,
        request_timeout: float = 30.0,
    ) -> None:
        if request_timeout <= 0:
            raise ValueError("request_timeout must be positive")
        if domain is None:
            domain = "test" if sandbox else "login"

        self.domain = domain
        self.login_host = normalise_login_domain(domain)
        self.login_url = f"https://{self.login_host}{_TOKEN_PATH}"
        self.request_timeout = float(request_timeout)

        self.session = session if session is not None else requests.Session()
        if proxies:
            self.session.proxies.update(proxies)

        self.headers: dict[str, str] = {}
        if client_id:
            self.headers["Sforce-Call-Options"] = f"client_id={client_id}"

        if instance_url is not None or session_id is not None:
            self.session_id, self.instance_url = self._direct_login(instance_url, session_id)
        elif username is not None and password is not None and consumer_key and consumer_secret:
            self.session_id, self.instance_url = self._password_login(
                username=username,
                password=password,
                security_token=security_token,
                consumer_key=consumer_key,
                consumer_secret=consumer_secret,
            )
        elif (
            username is not None
            and consumer_key
            and consumer_secret
            and (privatekey is not None or privatekey_file is not None)
        ):
            self.session_id, self.instance_url = self._jwt_login(
                username=username,
                consumer_key=consumer_key,
                privatekey=privatekey,
                privatekey_file=privatekey_file,
                jwt_expiration=jwt_expiration,
            )
        elif consumer_key and consumer_secret:
            self.session_id, self.instance_url = self._client_credentials_login(
                consumer_key=consumer_key,
                consumer_secret=consumer_secret,
            )
        else:
            raise ValueError(
                "insufficient login arguments: provide (instance_url and session_id), "
                "(username, password, consumer_key, consumer_secret), "
                "(username, consumer_key, consumer_secret, privatekey), or "
                "(consumer_key, consumer_secret)"
            )

    @property
    def instance(self) -> str:
        """Canonical instance URL with no trailing slash."""
        return self.instance_url

    def __repr__(self) -> str:
        # Never include tokens or secrets; reprs end up in logs and tracebacks.
        return f"{type(self).__name__}(instance_url={self.instance_url!r}, domain={self.domain!r})"

    def _direct_login(self, instance_url: str | None, session_id: str | None) -> tuple[str, str]:
        if instance_url is None or session_id is None:
            raise ValueError("instance_url and session_id must be provided together")
        if not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        return session_id, validate_instance_url(instance_url)

    def _password_login(
        self,
        *,
        username: str,
        password: str,
        security_token: str | None,
        consumer_key: str,
        consumer_secret: str,
    ) -> tuple[str, str]:
        payload = {
            "grant_type": "password",
            "client_id": consumer_key,
            "client_secret": consumer_secret,
            "username": username,
            "password": f"{password}{security_token or ''}",
        }
        return self._token_login(payload)

    def _client_credentials_login(
        self, *, consumer_key: str, consumer_secret: str
    ) -> tuple[str, str]:
        payload = {
            "grant_type": "client_credentials",
            "client_id": consumer_key,
            "client_secret": consumer_secret,
        }
        return self._token_login(payload)

    def _jwt_login(
        self,
        *,
        username: str,
        consumer_key: str,
        privatekey: str | None,
        privatekey_file: str | Path | None,
        jwt_expiration: int,
    ) -> tuple[str, str]:
        if jwt_expiration <= 0:
            raise ValueError("jwt_expiration must be positive")

        if privatekey is not None:
            key = privatekey
        elif privatekey_file is not None:
            key = Path(privatekey_file).read_text(encoding="utf-8")
        else:
            # Unreachable through the public constructor: the flow selector only
            # enters JWT login when one of the two key arguments is present.
            raise ValueError("JWT login requires privatekey or privatekey_file")  # pragma: no cover

        claims = {
            "iss": consumer_key,
            "sub": username,
            "aud": f"https://{self.login_host}",
            "exp": int(time.time()) + jwt_expiration,
        }
        try:
            assertion = jwt.encode(claims, key, algorithm="RS256")
        except (ValueError, TypeError, jwt.PyJWTError) as exc:
            raise SalesforceAuthenticationFailed(
                "invalid_private_key", f"{type(exc).__name__}: {exc}"
            ) from exc

        return self._token_login({"grant_type": _JWT_BEARER_GRANT, "assertion": assertion})

    def _token_login(self, payload: dict[str, str]) -> tuple[str, str]:
        response = self._post_token(payload)
        try:
            parsed = _OAuthTokenResponse.model_validate(response.json())
        except ValueError as exc:
            # Covers both non-JSON bodies and pydantic ValidationError.
            if isinstance(exc, ValidationError):
                detail = _validation_summary(exc)
            else:
                detail = "token endpoint returned a non-JSON body"
            raise SalesforceAuthenticationFailed("invalid_response", detail) from exc

        return parsed.access_token, parsed.instance_url

    def _post_token(self, payload: dict[str, str]) -> requests.Response:
        try:
            response = self.session.post(
                self.login_url,
                data=payload,
                headers=self.headers,
                timeout=self.request_timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SalesforceAuthenticationFailed(type(exc).__name__, str(exc)) from exc

        if response.status_code != 200:
            code, description = _parse_oauth_error(response)
            raise SalesforceAuthenticationFailed(code, description, response.status_code)

        return response
