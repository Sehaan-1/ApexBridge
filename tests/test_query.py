from __future__ import annotations

from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
import responses

from apexbridge import Salesforce
from apexbridge._urls import SalesforceUrlError
from apexbridge.exceptions import SalesforceGeneralError, SalesforceResourceNotFound

INSTANCE = "https://acme.my.salesforce.com"
SESSION_ID = "00Dxx0000001gPQ!AQ4AQ"
VERSION = "v60.0"
BASE = f"{INSTANCE}/services/data/{VERSION}"
QUERY_URL = f"{BASE}/query/"
QUERY_ALL_URL = f"{BASE}/queryAll/"
SEARCH_URL = f"{BASE}/search/"
NEXT_PATH = f"/services/data/{VERSION}/query/01g000000000001-2000"
NEXT_URL = f"{INSTANCE}{NEXT_PATH}"


def _client() -> Salesforce:
    return Salesforce(instance_url=INSTANCE, session_id=SESSION_ID, version=VERSION)


def _query(request: requests.PreparedRequest) -> dict[str, list[str]]:
    return parse_qs(str(urlsplit(request.url).query))


def _page(*ids: str, done: bool, next_url: str | None = None) -> dict[str, Any]:
    page: dict[str, Any] = {
        "records": [{"Id": record_id} for record_id in ids],
        "totalSize": len(ids),
        "done": done,
    }
    if next_url is not None:
        page["nextRecordsUrl"] = next_url
    return page


@responses.activate
def test_query_sends_soql_and_returns_page() -> None:
    responses.get(QUERY_URL, json=_page("a", done=True))

    result = _client().query("SELECT Id FROM Account")

    assert result["records"] == [{"Id": "a"}]
    request = responses.calls[0].request
    assert request.url is not None
    assert request.url.startswith(QUERY_URL)
    assert _query(request)["q"] == ["SELECT Id FROM Account"]


@responses.activate
def test_query_include_deleted_uses_query_all_endpoint() -> None:
    responses.get(QUERY_ALL_URL, json=_page("a", done=True))

    _client().query("SELECT Id FROM Account", include_deleted=True)

    request = responses.calls[0].request
    assert request.url is not None
    assert request.url.startswith(QUERY_ALL_URL)


@responses.activate
def test_query_rejects_non_object_payload() -> None:
    responses.get(QUERY_URL, json=["unexpected"])

    with pytest.raises(SalesforceGeneralError):
        _client().query("SELECT Id FROM Account")


@responses.activate
def test_query_all_iter_follows_pagination() -> None:
    responses.get(QUERY_URL, json=_page("a", "b", done=False, next_url=NEXT_PATH))
    responses.get(NEXT_URL, json=_page("c", done=True))

    records = list(_client().query_all_iter("SELECT Id FROM Account"))

    assert [record["Id"] for record in records] == ["a", "b", "c"]
    assert len(responses.calls) == 2


@responses.activate
def test_query_all_iter_single_page_stops_immediately() -> None:
    responses.get(QUERY_URL, json=_page("a", done=True))

    assert list(_client().query_all_iter("SELECT Id FROM Account")) == [{"Id": "a"}]
    assert len(responses.calls) == 1


@responses.activate
def test_query_all_combines_pages_and_recounts() -> None:
    responses.get(QUERY_URL, json=_page("a", "b", done=False, next_url=NEXT_PATH))
    responses.get(NEXT_URL, json=_page("c", done=True))

    result = _client().query_all("SELECT Id FROM Account")

    assert result == {
        "records": [{"Id": "a"}, {"Id": "b"}, {"Id": "c"}],
        "totalSize": 3,
        "done": True,
    }


@responses.activate
def test_query_all_iter_propagates_errors_mid_pagination() -> None:
    responses.get(QUERY_URL, json=_page("a", done=False, next_url=NEXT_PATH))
    responses.get(NEXT_URL, status=404, json={"errorCode": "NOT_FOUND"})

    with pytest.raises(SalesforceResourceNotFound):
        list(_client().query_all_iter("SELECT Id FROM Account"))

    assert len(responses.calls) == 2


@responses.activate
def test_query_more_accepts_a_service_path() -> None:
    responses.get(NEXT_URL, json=_page("b", done=True))

    assert _client().query_more(NEXT_PATH)["records"] == [{"Id": "b"}]


@pytest.mark.parametrize(
    "path",
    [
        f"https://evil.example/services/data/{VERSION}/query/01g-2000",
        f"//evil.example/services/data/{VERSION}/query/01g-2000",
        f"/services/other/{VERSION}/query/01g-2000",
        "/services/data/../secret",
        f"/services/data/{VERSION}/query/01g-2000#fragment",
        "",
    ],
)
def test_query_more_rejects_paths_outside_the_instance(path: str) -> None:
    with pytest.raises(SalesforceUrlError):
        _client().query_more(path)

    assert not responses.calls


def test_query_more_rejects_non_strings() -> None:
    with pytest.raises(SalesforceUrlError, match="non-empty string"):
        _client().query_more(cast("Any", 1))


@responses.activate
def test_query_more_allows_query_string_parameters() -> None:
    responses.get(f"{NEXT_URL}?cache=1", json=_page("b", done=True))

    assert _client().query_more(f"{NEXT_PATH}?cache=1")["done"] is True


@responses.activate
def test_search_sends_sosl() -> None:
    responses.get(SEARCH_URL, json={"searchRecords": [{"Id": "a"}]})

    result = _client().search("FIND {Waldo}")

    assert result["searchRecords"] == [{"Id": "a"}]
    assert _query(responses.calls[0].request)["q"] == ["FIND {Waldo}"]


@responses.activate
def test_quick_search_wraps_the_term() -> None:
    responses.get(SEARCH_URL, json={"searchRecords": []})

    _client().quick_search("Waldo")

    assert _query(responses.calls[0].request)["q"] == ["FIND {Waldo}"]


@responses.activate
def test_search_returns_empty_object() -> None:
    responses.get(SEARCH_URL, json={})

    assert _client().search("FIND {Waldo}") == {}
