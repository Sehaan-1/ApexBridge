from __future__ import annotations

import csv
import io
import os
import tempfile

import pytest
import responses

from apexbridge import (
    Bulk2ColumnDelimiter,
    Bulk2JobState,
    Bulk2LineEnding,
    Bulk2Operation,
    Bulk2ResultsType,
    Salesforce,
    SFBulk2Type,
)
from apexbridge.bulk2 import (
    _Bulk2Client,
    _count_csv_records,
    _dicts_to_csv,
    _split_csv_constant_memory,
)
from apexbridge.exceptions import SalesforceGeneralError

INSTANCE = "https://acme.my.salesforce.com"
SESSION_ID = "00Dxx0000001gPQ!AQ4AQ"
VERSION = "v60.0"
BASE_INGEST = f"{INSTANCE}/services/data/{VERSION}/jobs/ingest"
BASE_QUERY = f"{INSTANCE}/services/data/{VERSION}/jobs/query"


def _sf() -> Salesforce:
    return Salesforce(instance_url=INSTANCE, session_id=SESSION_ID, version=VERSION)


def _client() -> _Bulk2Client:
    return _Bulk2Client(_sf())


@responses.activate
def test_create_ingest_job() -> None:
    responses.post(
        BASE_INGEST,
        json={"id": "750xx000000001", "state": "Open", "operation": "insert", "object": "Account"},
        status=201,
    )
    job = _client().create_job(Bulk2Operation.insert, object_name="Account")
    assert job["id"] == "750xx000000001"
    assert job["state"] == Bulk2JobState.open


@responses.activate
def test_create_query_job() -> None:
    responses.post(
        BASE_QUERY,
        json={"id": "750xx000000002", "state": "InProgress", "operation": "query"},
        status=201,
    )
    job = _client().create_job(Bulk2Operation.query, query="SELECT Id FROM Account")
    assert job["id"] == "750xx000000002"
    assert job["state"] == Bulk2JobState.in_progress


@responses.activate
def test_create_job_rejects_missing_args() -> None:
    with pytest.raises(ValueError, match="object_name"):
        _client().create_job(Bulk2Operation.insert)
    with pytest.raises(ValueError, match="query"):
        _client().create_job(Bulk2Operation.query)


@responses.activate
def test_get_job() -> None:
    responses.get(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "JobComplete"})
    assert _client().get_job("750xx", is_query=False)["state"] == Bulk2JobState.job_complete


@responses.activate
def test_close_job() -> None:
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    assert _client().close_job("750xx")["state"] == Bulk2JobState.upload_complete


@responses.activate
def test_abort_job() -> None:
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "Aborted"})
    assert _client().abort_job("750xx", is_query=False)["state"] == Bulk2JobState.aborted


@responses.activate
def test_upload_batch() -> None:
    responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
    _client().upload_batch("750xx", "Id,Name\n001xx,Acme\n")


@responses.activate
def test_upload_batch_rejects_oversize() -> None:
    big = "x" * (101 * 1024 * 1024)
    with pytest.raises(ValueError, match="100 MB"):
        _client().upload_batch("750xx", big)


@responses.activate
def test_wait_for_job_completes() -> None:
    responses.get(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "JobComplete"})
    job = _client().wait_for_job("750xx", is_query=False, wait=0.01, timeout=10)
    assert job["state"] == Bulk2JobState.job_complete


@responses.activate
def test_wait_for_job_raises_on_failure() -> None:
    responses.get(
        f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "Failed", "errorMessage": "boom"}
    )
    with pytest.raises(SalesforceGeneralError, match="boom"):
        _client().wait_for_job("750xx", is_query=False, wait=0.01, timeout=10)


@responses.activate
def test_wait_for_job_times_out() -> None:
    responses.get(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "InProgress"})
    with pytest.raises(TimeoutError):
        _client().wait_for_job("750xx", is_query=False, wait=0.01, timeout=0.02)


@responses.activate
def test_wait_for_job_aborted() -> None:
    responses.get(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "Aborted"})
    with pytest.raises(SalesforceGeneralError):
        _client().wait_for_job("750xx", is_query=False, wait=0.01, timeout=10)


@responses.activate
def test_get_query_results() -> None:
    responses.get(
        f"{BASE_QUERY}/750xx/results",
        body="Id,Name\n001xx,Acme\n",
        headers={"Sforce-Locator": "loc1", "Sforce-NumberOfRecords": "1"},
    )
    result = _client().get_query_results("750xx", max_records=100)
    assert result["locator"] == "loc1"
    assert result["number_of_records"] == 1
    assert result["records"] == "Id,Name\n001xx,Acme\n"


@responses.activate
def test_get_query_results_null_locator_normalised() -> None:
    responses.get(
        f"{BASE_QUERY}/750xx/results",
        body="Id,Name\n001xx,Acme\n",
        headers={"Sforce-Locator": "null", "Sforce-NumberOfRecords": "1"},
    )
    assert _client().get_query_results("750xx")["locator"] == ""


@responses.activate
def test_download_query_results_writes_file() -> None:
    with tempfile.TemporaryDirectory() as d:
        responses.get(
            f"{BASE_QUERY}/750xx/results",
            body="Id,Name\n001xx,Acme\n",
            headers={"Sforce-Locator": "", "Sforce-NumberOfRecords": "1"},
            stream=True,
        )
        result = _client().download_query_results("750xx", d)
        assert os.path.isfile(result["file"])
        with open(result["file"], encoding="utf-8") as f:
            assert f.read() == "Id,Name\n001xx,Acme\n"


@responses.activate
def test_get_ingest_results() -> None:
    responses.get(f"{BASE_INGEST}/750xx/failedResults", body="Id,Error\n001xx,Bad\n")
    assert _client().get_ingest_results("750xx", Bulk2ResultsType.failed) == "Id,Error\n001xx,Bad\n"


@responses.activate
def test_download_ingest_results() -> None:
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "failed.csv")
        responses.get(f"{BASE_INGEST}/750xx/failedResults", body="Id,Error\n", stream=True)
        _client().download_ingest_results("750xx", Bulk2ResultsType.failed, path)
        assert os.path.isfile(path)


def test_count_csv_records() -> None:
    data = "Id,Name\n001,Acme\n002,Globex\n"
    assert _count_csv_records(data, Bulk2ColumnDelimiter.COMMA, Bulk2LineEnding.LF) == 2


def test_dicts_to_csv() -> None:
    csv_data = _dicts_to_csv(
        [{"Id": "001", "Name": "Acme"}, {"Id": "002", "Name": "Globex"}],
        Bulk2ColumnDelimiter.COMMA,
        Bulk2LineEnding.LF,
    )
    reader = csv.reader(io.StringIO(csv_data))
    rows = list(reader)
    assert rows[0] == ["Id", "Name"]
    assert rows[1] == ["001", "Acme"]
    assert rows[2] == ["002", "Globex"]


def test_dicts_to_csv_empty() -> None:
    assert _dicts_to_csv([], Bulk2ColumnDelimiter.COMMA, Bulk2LineEnding.LF) == ""


def test_split_csv_constant_memory_single_batch() -> None:
    data = "Id,Name\n001,Acme\n002,Globex\n"
    chunks = list(
        _split_csv_constant_memory(
            data,
            batch_size=10,
            delimiter=Bulk2ColumnDelimiter.COMMA,
            line_ending=Bulk2LineEnding.LF,
        )
    )
    assert len(chunks) == 1
    assert chunks[0][0] == 2
    assert "Acme" in chunks[0][1]


def test_split_csv_constant_memory_multiple_batches() -> None:
    data = "Id,Name\n" + "\n".join(f"00{i},Acme" for i in range(1, 6)) + "\n"
    chunks = list(
        _split_csv_constant_memory(
            data, batch_size=2, delimiter=Bulk2ColumnDelimiter.COMMA, line_ending=Bulk2LineEnding.LF
        )
    )
    assert len(chunks) == 3
    assert sum(c[0] for c in chunks) == 5


def test_split_csv_constant_memory_empty() -> None:
    # empty CSV (only header) yields nothing
    data = "Id,Name\n"
    chunks = list(
        _split_csv_constant_memory(
            data,
            batch_size=10,
            delimiter=Bulk2ColumnDelimiter.COMMA,
            line_ending=Bulk2LineEnding.LF,
        )
    )
    assert chunks == []


def test_delimiter_and_line_ending_enums() -> None:
    from apexbridge.bulk2 import _get_delimiter, _get_line_ending

    assert _get_delimiter(Bulk2ColumnDelimiter.COMMA) == ","
    assert _get_delimiter("TAB") == "\t"
    assert _get_line_ending(Bulk2LineEnding.LF) == "\n"
    assert _get_line_ending("CRLF") == "\r\n"


@responses.activate
def test_sf_bulk2_dynamic_attribute() -> None:
    sf = _sf()
    assert isinstance(sf.bulk2.Account, SFBulk2Type)
    assert sf.bulk2.Account.object_name == "Account"


@responses.activate
def test_bulk2_insert_records() -> None:
    sf = _sf()
    responses.post(
        BASE_INGEST,
        json={"id": "750xx", "state": "Open", "operation": "insert", "object": "Account"},
        status=201,
    )
    responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "InProgress",
            "numberRecordsProcessed": 2,
            "numberRecordsFailed": 0,
        },
    )
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "JobComplete",
            "numberRecordsProcessed": 2,
            "numberRecordsFailed": 0,
        },
    )

    result = sf.bulk2.Account.insert(records=[{"Name": "Acme"}, {"Name": "Globex"}])
    assert len(result) == 1
    assert result[0]["numberRecordsTotal"] == 2
    assert result[0]["numberRecordsProcessed"] == 2
    assert result[0]["numberRecordsFailed"] == 0


@responses.activate
def test_bulk2_insert_csv_file() -> None:
    sf = _sf()
    responses.post(
        BASE_INGEST,
        json={"id": "750xx", "state": "Open", "operation": "insert", "object": "Account"},
        status=201,
    )
    responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "InProgress",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "JobComplete",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )

    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
        f.write("Id,Name\n001,Acme\n")
        path = f.name
    try:
        result = sf.bulk2.Account.insert(csv_file=path)
        assert result[0]["numberRecordsTotal"] == 1
    finally:
        os.unlink(path)


@responses.activate
def test_bulk2_insert_rejects_both_args() -> None:
    sf = _sf()
    with pytest.raises(ValueError, match="exactly one"):
        sf.bulk2.Account.insert(records=[{"Name": "Acme"}], csv_file="file.csv")


@responses.activate
def test_bulk2_upsert_requires_external_id_field() -> None:
    sf = _sf()
    responses.post(
        BASE_INGEST,
        json={
            "id": "750xx",
            "state": "Open",
            "operation": "upsert",
            "object": "Account",
            "externalIdFieldName": "ExtId__c",
        },
        status=201,
    )
    responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "InProgress",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "JobComplete",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )

    result = sf.bulk2.Account.upsert(
        records=[{"ExtId__c": "E1", "Name": "Acme"}], external_id_field="ExtId__c"
    )
    assert result[0]["numberRecordsTotal"] == 1


@responses.activate
def test_bulk2_delete_validates_id_only() -> None:
    sf = _sf()
    with pytest.raises(ValueError, match="only the Id column"):
        sf.bulk2.Account.delete(records=[{"Id": "001", "Name": "Acme"}])


@responses.activate
def test_bulk2_delete_id_only_succeeds() -> None:
    sf = _sf()
    responses.post(
        BASE_INGEST,
        json={"id": "750xx", "state": "Open", "operation": "delete", "object": "Account"},
        status=201,
    )
    responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "InProgress",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "JobComplete",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )

    result = sf.bulk2.Account.delete(records=[{"Id": "001"}])
    assert result[0]["numberRecordsTotal"] == 1


@responses.activate
def test_bulk2_hard_delete_validates_id_only() -> None:
    sf = _sf()
    with pytest.raises(ValueError, match="only the Id column"):
        sf.bulk2.Account.hard_delete(records=[{"Id": "001", "Name": "Acme"}])


@responses.activate
def test_bulk2_query_streams_results() -> None:
    sf = _sf()
    responses.post(
        BASE_QUERY, json={"id": "750xx", "state": "InProgress", "operation": "query"}, status=201
    )
    responses.get(f"{BASE_QUERY}/750xx", json={"id": "750xx", "state": "JobComplete"})
    responses.get(
        f"{BASE_QUERY}/750xx/results",
        body="Id,Name\n001,Acme\n",
        headers={"Sforce-Locator": "loc1", "Sforce-NumberOfRecords": "1"},
    )
    responses.get(
        f"{BASE_QUERY}/750xx/results",
        body="Id,Name\n002,Globex\n",
        headers={"Sforce-Locator": "", "Sforce-NumberOfRecords": "1"},
    )

    pages = list(sf.bulk2.Account.query("SELECT Id, Name FROM Account"))
    assert len(pages) == 2
    assert "Acme" in pages[0]
    assert "Globex" in pages[1]


@responses.activate
def test_bulk2_query_all_streams_results() -> None:
    sf = _sf()
    responses.post(
        BASE_QUERY, json={"id": "750xx", "state": "InProgress", "operation": "queryAll"}, status=201
    )
    responses.get(f"{BASE_QUERY}/750xx", json={"id": "750xx", "state": "JobComplete"})
    responses.get(
        f"{BASE_QUERY}/750xx/results",
        body="Id\n001\n",
        headers={"Sforce-Locator": "", "Sforce-NumberOfRecords": "1"},
    )

    pages = list(sf.bulk2.Account.query_all("SELECT Id FROM Account"))
    assert len(pages) == 1


@responses.activate
def test_bulk2_download_writes_files() -> None:
    sf = _sf()
    with tempfile.TemporaryDirectory() as d:
        responses.post(
            BASE_QUERY,
            json={"id": "750xx", "state": "InProgress", "operation": "query"},
            status=201,
        )
        responses.get(f"{BASE_QUERY}/750xx", json={"id": "750xx", "state": "JobComplete"})
        responses.get(
            f"{BASE_QUERY}/750xx/results",
            body="Id,Name\n001,Acme\n",
            headers={"Sforce-Locator": "", "Sforce-NumberOfRecords": "1"},
            stream=True,
        )

        results = sf.bulk2.Account.download("SELECT Id, Name FROM Account", d)
        assert len(results) == 1
        assert os.path.isfile(results[0]["file"])
        with open(results[0]["file"], encoding="utf-8") as f:
            assert "Acme" in f.read()


@responses.activate
def test_bulk2_get_failed_records() -> None:
    sf = _sf()
    responses.get(f"{BASE_INGEST}/750xx/failedResults", body="Id,Error\n001,Bad\n")
    assert sf.bulk2.Account.get_failed_records("750xx") == "Id,Error\n001,Bad\n"


@responses.activate
def test_bulk2_get_failed_records_to_file() -> None:
    sf = _sf()
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "failed.csv")
        responses.get(f"{BASE_INGEST}/750xx/failedResults", body="Id,Error\n001,Bad\n", stream=True)
        assert sf.bulk2.Account.get_failed_records("750xx", file=path) is None
        with open(path, encoding="utf-8") as f:
            assert f.read() == "Id,Error\n001,Bad\n"


@responses.activate
def test_bulk2_get_all_ingest_records_parses_csv() -> None:
    sf = _sf()
    responses.get(
        f"{BASE_INGEST}/750xx/successfulResults", body="Id,sf__Created,Name\n001,true,Acme\n"
    )
    responses.get(f"{BASE_INGEST}/750xx/failedResults", body="Id,sf__Error,Name\n002,Bad,Globex\n")
    responses.get(f"{BASE_INGEST}/750xx/unprocessedRecords", body="Id,Name\n003,Initech\n")

    result = sf.bulk2.Account.get_all_ingest_records("750xx")
    assert result["successfulRecords"] == [{"Id": "001", "sf__Created": "true", "Name": "Acme"}]
    assert result["failedRecords"] == [{"Id": "002", "sf__Error": "Bad", "Name": "Globex"}]
    assert result["unprocessedRecords"] == [{"Id": "003", "Name": "Initech"}]


@responses.activate
def test_bulk2_concurrency_uploads_in_parallel() -> None:
    sf = _sf()
    responses.post(
        BASE_INGEST,
        json={"id": "750xx", "state": "Open", "operation": "insert", "object": "Account"},
        status=201,
    )
    for _ in range(3):
        responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "InProgress",
            "numberRecordsProcessed": 3,
            "numberRecordsFailed": 0,
        },
    )
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "JobComplete",
            "numberRecordsProcessed": 3,
            "numberRecordsFailed": 0,
        },
    )

    records = [{"Name": f"Acme{i}"} for i in range(3)]
    result = sf.bulk2.Account.insert(records=records, batch_size=1, concurrency=3)
    assert len(result) == 3
    assert sum(r["numberRecordsTotal"] for r in result) == 3


@responses.activate
def test_bulk2_abort_on_exception() -> None:
    sf = _sf()
    responses.post(
        BASE_INGEST,
        json={"id": "750xx", "state": "Open", "operation": "insert", "object": "Account"},
        status=201,
    )
    responses.put(f"{BASE_INGEST}/750xx/batches", body=Exception("boom"))
    responses.get(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "Open"})
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "Aborted"})

    with pytest.raises(Exception, match="boom"):
        sf.bulk2.Account.insert(records=[{"Name": "Acme"}])


@responses.activate
def test_sf_bulk2_property_on_salesforce() -> None:
    sf = _sf()
    assert hasattr(sf, "bulk2")
    assert isinstance(sf.bulk2, SFBulk2Type)
    assert sf.bulk2.object_name == ""
    assert isinstance(sf.bulk2.Account, SFBulk2Type)


def test_bulk2_enums_exposed() -> None:
    assert Bulk2Operation.insert.value == "insert"
    assert Bulk2JobState.job_complete.value == "JobComplete"
    assert Bulk2ColumnDelimiter.COMMA.value == "COMMA"
    assert Bulk2LineEnding.LF.value == "LF"
    assert Bulk2ResultsType.failed.value == "failedResults"


@responses.activate
def test_sf_bulk2_update() -> None:
    sf = _sf()
    responses.post(
        BASE_INGEST,
        json={"id": "750xx", "state": "Open", "operation": "update", "object": "Account"},
        status=201,
    )
    responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "InProgress",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "JobComplete",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )

    result = sf.bulk2.Account.update(records=[{"Id": "001", "Name": "Acme Updated"}])
    assert result[0]["numberRecordsTotal"] == 1


@responses.activate
def test_sf_bulk2_hard_delete() -> None:
    sf = _sf()
    responses.post(
        BASE_INGEST,
        json={"id": "750xx", "state": "Open", "operation": "hardDelete", "object": "Account"},
        status=201,
    )
    responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "InProgress",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )
    responses.get(
        f"{BASE_INGEST}/750xx",
        json={
            "id": "750xx",
            "state": "JobComplete",
            "numberRecordsProcessed": 1,
            "numberRecordsFailed": 0,
        },
    )

    result = sf.bulk2.Account.hard_delete(records=[{"Id": "001"}])
    assert result[0]["numberRecordsTotal"] == 1


@responses.activate
def test_sf_bulk2_get_unprocessed_records() -> None:
    sf = _sf()
    responses.get(f"{BASE_INGEST}/750xx/unprocessedRecords", body="Id,Name\n003,Initech\n")
    assert sf.bulk2.Account.get_unprocessed_records("750xx") == "Id,Name\n003,Initech\n"


@responses.activate
def test_sf_bulk2_get_successful_records() -> None:
    sf = _sf()
    responses.get(
        f"{BASE_INGEST}/750xx/successfulResults", body="Id,sf__Created,Name\n001,true,Acme\n"
    )
    assert (
        sf.bulk2.Account.get_successful_records("750xx") == "Id,sf__Created,Name\n001,true,Acme\n"
    )
