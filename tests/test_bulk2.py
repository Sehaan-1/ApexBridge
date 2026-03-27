from __future__ import annotations

import base64
import csv
import io
import os
import tempfile
import zipfile
from io import BytesIO
from unittest.mock import MagicMock

import pytest
import requests
import responses

from apexbridge import (
    Bulk2ColumnDelimiter,
    Bulk2JobState,
    Bulk2LineEnding,
    Bulk2Operation,
    Bulk2ResultsType,
    Salesforce,
    SFBulk2Type,
    SFMetadataApi,
)
from apexbridge.bulk2 import (
    _Bulk2Client,
    _count_csv_records,
    _dicts_to_csv,
    _split_csv_constant_memory,
)
from apexbridge.exceptions import SalesforceGeneralError
from apexbridge.metadata import CHECK_DEPLOY_STATUS_MSG, DEPLOY_MSG

INSTANCE = "https://acme.my.salesforce.com"
SESSION_ID = "00Dxx0000001gPQ!AQ4AQ"
VERSION = "v60.0"
BASE_INGEST = f"{INSTANCE}/services/data/{VERSION}/jobs/ingest"
BASE_QUERY = f"{INSTANCE}/services/data/{VERSION}/jobs/query"
METADATA_URL = f"{INSTANCE}/services/Soap/m/{VERSION}"


def _sf() -> Salesforce:
    return Salesforce(instance_url=INSTANCE, session_id=SESSION_ID, version=VERSION)


def _metadata_api() -> SFMetadataApi:
    return SFMetadataApi(_sf())


def _zip_bytes(files: dict[str, str]) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            zf.writestr(path, content)
    return buf.getvalue()


@responses.activate
def test_mdapi_property_returns_sfmetadataapi() -> None:
    sf = _sf()
    assert isinstance(sf.mdapi, SFMetadataApi)


@responses.activate
def test_deploy_submits_zip_and_returns_id_state() -> None:
    sf = _sf()
    zip_data = _zip_bytes({"package.xml": "<Package/>"})

    def request_callback(request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
        assert request.body is not None
        body = request.body.decode() if isinstance(request.body, bytes) else request.body
        assert "deploy" in body
        assert SESSION_ID in body
        response_xml = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <mt:deployResponse xmlns:mt="http://soap.sforce.com/2006/04/metadata">
      <mt:result>
        <mt:id>0Afxx0000000001</mt:id>
        <mt:state>Pending</mt:state>
      </mt:result>
    </mt:deployResponse>
  </soapenv:Body>
</soapenv:Envelope>"""
        return 200, {"Content-Type": "text/xml"}, response_xml

    responses.add_callback(
        responses.POST,
        f"{METADATA_URL}deployRequest",
        callback=request_callback,
        content_type="text/xml",
    )

    async_id, state = sf.deploy(zip_data)
    assert async_id == "0Afxx0000000001"
    assert state == "Pending"


@responses.activate
def test_deploy_respects_sandbox_flag() -> None:
    sf = _sf()
    zip_data = _zip_bytes({"package.xml": "<Package/>"})

    def request_callback(request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
        body = request.body.decode() if isinstance(request.body, bytes) else request.body
        assert body is not None
        response_xml = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <mt:deployResponse xmlns:mt="http://soap.sforce.com/2006/04/metadata">
      <mt:result>
        <mt:id>0Afxx0000000002</mt:id>
        <mt:state>Pending</mt:state>
      </mt:result>
    </mt:deployResponse>
  </soapenv:Body>
</soapenv:Envelope>"""
        return 200, {"Content-Type": "text/xml"}, response_xml

    responses.add_callback(
        responses.POST,
        f"{METADATA_URL}deployRequest",
        callback=request_callback,
        content_type="text/xml",
    )

    async_id, _state = sf.deploy(zip_data, sandbox=True)
    assert async_id == "0Afxx0000000002"


@responses.activate
def test_deploy_includes_tests_when_runspecifiedtests() -> None:
    sf = _sf()
    zip_data = _zip_bytes({"package.xml": "<Package/>"})

    def request_callback(request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
        body = request.body.decode() if isinstance(request.body, bytes) else request.body
        assert body is not None
        assert "MyTestClass" in body
        response_xml = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <mt:deployResponse xmlns:mt="http://soap.sforce.com/2006/04/metadata">
      <mt:result>
        <mt:id>0Afxx0000000003</mt:id>
        <mt:state>Pending</mt:state>
      </mt:result>
    </mt:deployResponse>
  </soapenv:Body>
</soapenv:Envelope>"""
        return 200, {"Content-Type": "text/xml"}, response_xml

    responses.add_callback(
        responses.POST,
        f"{METADATA_URL}deployRequest",
        callback=request_callback,
        content_type="text/xml",
    )

    async_id, _state = sf.deploy(zip_data, test_level="RunSpecifiedTests", tests=["MyTestClass"])
    assert async_id == "0Afxx0000000003"


@responses.activate
def test_check_deploy_status_parses_response() -> None:
    sf = _sf()
    async_id = "0Afxx0000000001"

    response_xml = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <mt:checkDeployStatusResponse xmlns:mt="http://soap.sforce.com/2006/04/metadata">
      <mt:result>
        <mt:status>Succeeded</mt:status>
        <mt:stateDetail>All components deployed successfully</mt:stateDetail>
        <mt:numberComponentsTotal>10</mt:numberComponentsTotal>
        <mt:numberComponentErrors>0</mt:numberComponentErrors>
        <mt:numberComponentsDeployed>10</mt:numberComponentsDeployed>
        <mt:numberTestsTotal>5</mt:numberTestsTotal>
        <mt:numberTestErrors>0</mt:numberTestErrors>
        <mt:numberTestsCompleted>5</mt:numberTestsCompleted>
      </mt:result>
    </mt:checkDeployStatusResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

    responses.add(
        responses.POST,
        f"{METADATA_URL}deployRequest/{async_id}",
        body=response_xml,
        content_type="text/xml",
    )

    state, state_detail, dep_detail, test_detail = sf.check_deploy_status(async_id)
    assert state == "Succeeded"
    assert state_detail == "All components deployed successfully"
    assert dep_detail is not None
    assert test_detail is not None
    assert dep_detail["total_count"] == "10"
    assert dep_detail["failed_count"] == "0"
    assert dep_detail["deployed_count"] == "10"
    assert test_detail["total_count"] == "5"
    assert test_detail["failed_count"] == "0"
    assert test_detail["completed_count"] == "5"


@responses.activate
def test_check_deploy_status_parses_failures() -> None:
    sf = _sf()
    async_id = "0Afxx0000000002"

    response_xml = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <mt:checkDeployStatusResponse xmlns:mt="http://soap.sforce.com/2006/04/metadata">
      <mt:result>
        <mt:status>Failed</mt:status>
        <mt:stateDetail>Component failure</mt:stateDetail>
        <mt:numberComponentsTotal>5</mt:numberComponentsTotal>
        <mt:numberComponentErrors>2</mt:numberComponentErrors>
        <mt:numberComponentsDeployed>3</mt:numberComponentsDeployed>
        <mt:details>
          <mt:componentFailures>
            <mt:componentType>CustomObject</mt:componentType>
            <mt:fileName>objects/MyObject.object</mt:fileName>
            <mt:problemType>InvalidField</mt:problemType>
            <mt:problem>Field MyField__c does not exist</mt:problem>
          </mt:componentFailures>
          <mt:componentFailures>
            <mt:componentType>ApexClass</mt:componentType>
            <mt:fileName>classes/MyClass.cls</mt:fileName>
            <mt:problemType>CompileError</mt:problemType>
            <mt:problem>Variable does not exist</mt:problem>
          </mt:componentFailures>
        </mt:details>
        <mt:details>
          <mt:runTestResult>
            <mt:failures>
              <mt:name>MyTestClass</mt:name>
              <mt:methodName>testMethod</mt:methodName>
              <mt:message>Assertion failed</mt:message>
              <mt:stackTrace>Class.MyTestClass.testMethod</mt:stackTrace>
            </mt:failures>
          </mt:runTestResult>
        </mt:details>
      </mt:result>
    </mt:checkDeployStatusResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

    responses.add(
        responses.POST,
        f"{METADATA_URL}deployRequest/{async_id}",
        body=response_xml,
        content_type="text/xml",
    )

    state, state_detail, dep_detail, test_detail = sf.check_deploy_status(async_id)
    assert state == "Failed"
    assert state_detail == "Component failure"
    assert dep_detail is not None
    assert test_detail is not None
    assert len(dep_detail["errors"]) == 2
    assert dep_detail["errors"][0]["type"] == "CustomObject"
    assert dep_detail["errors"][0]["file"] == "objects/MyObject.object"
    assert len(test_detail["errors"]) == 1
    assert test_detail["errors"][0]["class"] == "MyTestClass"
    assert test_detail["errors"][0]["method"] == "testMethod"


@responses.activate
def test_check_deploy_status_raises_on_missing_result_node() -> None:
    sf = _sf()
    response_xml = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
  <soapenv:Body>
    <mt:checkDeployStatusResponse xmlns:mt="http://soap.sforce.com/2006/04/metadata">
      <mt:result/>
    </mt:checkDeployStatusResponse>
  </soapenv:Body>
</soapenv:Envelope>"""

    responses.add(
        responses.POST,
        f"{METADATA_URL}deployRequest/0Afxx0000000001",
        body=response_xml,
        content_type="text/xml",
    )

    with pytest.raises(SalesforceGeneralError, match="Result node not found"):
        sf.check_deploy_status("0Afxx0000000001")


def test_check_deploy_status_msg_template() -> None:
    rendered = CHECK_DEPLOY_STATUS_MSG.format(
        client="apexbridge",
        sessionId=SESSION_ID,
        asyncProcessId="0Afxx0000000001",
        includeDetails="true",
    )
    assert SESSION_ID in rendered
    assert "0Afxx0000000001" in rendered
    assert "includeDetails>true</met:includeDetails>" in rendered


def test_deploy_msg_template() -> None:
    zip_b64 = base64.b64encode(b"test").decode()
    rendered = DEPLOY_MSG.format(
        sessionId=SESSION_ID,
        allowMissingFiles="False",
        autoUpdatePackage="False",
        checkOnly="False",
        ignoreWarnings="False",
        performRetrieve="False",
        purgeOnDelete="False",
        rollbackOnError="True",
        singlePackage="True",
        testLevel="NoTestRun",
        tests="",
        ZipFile=zip_b64,
    )
    assert SESSION_ID in rendered
    assert zip_b64 in rendered
    assert "<met:deploy>" in rendered


@responses.activate
def test_sf_describe_calls_rest_api() -> None:
    sf = _sf()
    responses.get(
        f"{INSTANCE}/services/data/{VERSION}/sobjects/",
        json={"sobjects": [{"name": "Account"}]},
    )
    result = sf.describe()
    assert result["sobjects"][0]["name"] == "Account"


@responses.activate
def test_sf_mdapi_property_and_deploy_method() -> None:
    sf = _sf()
    assert hasattr(sf, "mdapi")
    assert isinstance(sf.mdapi, SFMetadataApi)
    assert hasattr(sf, "deploy")
    assert hasattr(sf, "check_deploy_status")


def test_metadata_type_creation() -> None:
    """Test MetadataType can be instantiated with mocked zeep components."""
    from apexbridge.metadata import MetadataType

    mock_service = MagicMock()
    mock_zeep_type = MagicMock()
    mock_session_header = MagicMock()

    mt = MetadataType("CustomObject", mock_service, mock_zeep_type, mock_session_header)
    assert mt._name == "CustomObject"
    assert mt._service is mock_service
    assert mt._zeep_type is mock_zeep_type
    assert mt._session_header is mock_session_header


def test_metadata_type_handle_api_response() -> None:
    """Test _handle_api_response raises on failure."""
    from apexbridge.metadata import MetadataType

    error = MagicMock()
    error.statusCode = "INVALID_FIELD"
    error.message = "Field does not exist"
    result = MagicMock()
    result.success = False
    result.fullName = "MyObject"
    result.errors = [error]

    with pytest.raises(SalesforceGeneralError, match="INVALID_FIELD"):
        MetadataType._handle_api_response([result])


def test_metadata_type_handle_api_response_success() -> None:
    """Test _handle_api_response doesn't raise on success."""
    from apexbridge.metadata import MetadataType

    result = MagicMock()
    result.success = True

    # Should not raise
    MetadataType._handle_api_response([result])


def test_metadata_type_crud_methods_call_service() -> None:
    """Test that CRUD methods call the appropriate service methods."""
    from apexbridge.metadata import MetadataType

    mock_service = MagicMock()
    mock_zeep_type = MagicMock()
    mock_session_header = MagicMock()
    mt = MetadataType("CustomObject", mock_service, mock_zeep_type, mock_session_header)

    # Test create
    mt.create([MagicMock()])
    mock_service.createMetadata.assert_called_once()

    # Test read
    mock_service.readMetadata.reset_mock()
    mock_service.readMetadata.return_value = [MagicMock()]
    mt.read(["MyObject"])
    mock_service.readMetadata.assert_called_once()

    # Test update
    mock_service.updateMetadata.reset_mock()
    mt.update([MagicMock()])
    mock_service.updateMetadata.assert_called_once()

    # Test upsert
    mock_service.upsertMetadata.reset_mock()
    mt.upsert([MagicMock()])
    mock_service.upsertMetadata.assert_called_once()

    # Test delete
    mock_service.deleteMetadata.reset_mock()
    mt.delete([{"fullName": "MyObject"}])
    mock_service.deleteMetadata.assert_called_once()

    # Test rename
    mock_service.renameMetadata.reset_mock()
    mock_service.renameMetadata.return_value = MagicMock(success=True)
    mt.rename("Old", "New")
    mock_service.renameMetadata.assert_called_once()

    # Test describe
    mock_service.describeValueType.reset_mock()
    mock_service.describeValueType.return_value = MagicMock()
    mt.describe()
    mock_service.describeValueType.assert_called_once()


@responses.activate
def test_bulk2_create_ingest_job() -> None:
    responses.post(
        BASE_INGEST,
        json={"id": "750xx000000001", "state": "Open", "operation": "insert", "object": "Account"},
        status=201,
    )
    job = _Bulk2Client(_sf()).create_job(Bulk2Operation.insert, object_name="Account")
    assert job["id"] == "750xx000000001"
    assert job["state"] == Bulk2JobState.open


@responses.activate
def test_bulk2_create_query_job() -> None:
    responses.post(
        BASE_QUERY,
        json={"id": "750xx000000002", "state": "InProgress", "operation": "query"},
        status=201,
    )
    job = _Bulk2Client(_sf()).create_job(Bulk2Operation.query, query="SELECT Id FROM Account")
    assert job["id"] == "750xx000000002"
    assert job["state"] == Bulk2JobState.in_progress


@responses.activate
def test_bulk2_get_job() -> None:
    responses.get(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "JobComplete"})
    assert (
        _Bulk2Client(_sf()).get_job("750xx", is_query=False)["state"] == Bulk2JobState.job_complete
    )


@responses.activate
def test_bulk2_close_job() -> None:
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    assert _Bulk2Client(_sf()).close_job("750xx")["state"] == Bulk2JobState.upload_complete


@responses.activate
def test_bulk2_abort_job() -> None:
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "Aborted"})
    assert _Bulk2Client(_sf()).abort_job("750xx", is_query=False)["state"] == Bulk2JobState.aborted


@responses.activate
def test_bulk2_upload_batch() -> None:
    responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
    _Bulk2Client(_sf()).upload_batch("750xx", "Id,Name\n001xx,Acme\n")


@responses.activate
def test_bulk2_upload_batch_rejects_oversize() -> None:
    big = "x" * (101 * 1024 * 1024)
    with pytest.raises(ValueError, match="100 MB"):
        _Bulk2Client(_sf()).upload_batch("750xx", big)


@responses.activate
def test_bulk2_wait_for_job_completes() -> None:
    responses.get(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "JobComplete"})
    job = _Bulk2Client(_sf()).wait_for_job("750xx", is_query=False, wait=0.01, timeout=10)
    assert job["state"] == Bulk2JobState.job_complete


@responses.activate
def test_bulk2_wait_for_job_raises_on_failure() -> None:
    responses.get(
        f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "Failed", "errorMessage": "boom"}
    )
    with pytest.raises(SalesforceGeneralError, match="boom"):
        _Bulk2Client(_sf()).wait_for_job("750xx", is_query=False, wait=0.01, timeout=10)


@responses.activate
def test_bulk2_wait_for_job_times_out() -> None:
    responses.get(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "InProgress"})
    with pytest.raises(TimeoutError):
        _Bulk2Client(_sf()).wait_for_job("750xx", is_query=False, wait=0.01, timeout=0.02)


@responses.activate
def test_bulk2_wait_for_job_aborted() -> None:
    responses.get(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "Aborted"})
    with pytest.raises(SalesforceGeneralError):
        _Bulk2Client(_sf()).wait_for_job("750xx", is_query=False, wait=0.01, timeout=10)


@responses.activate
def test_bulk2_get_query_results() -> None:
    responses.get(
        f"{BASE_QUERY}/750xx/results",
        body="Id,Name\n001xx,Acme\n",
        headers={"Sforce-Locator": "loc1", "Sforce-NumberOfRecords": "1"},
    )
    result = _Bulk2Client(_sf()).get_query_results("750xx", max_records=100)
    assert result["locator"] == "loc1"
    assert result["number_of_records"] == 1
    assert result["records"] == "Id,Name\n001xx,Acme\n"


@responses.activate
def test_bulk2_get_query_results_null_locator_normalised() -> None:
    responses.get(
        f"{BASE_QUERY}/750xx/results",
        body="Id,Name\n001xx,Acme\n",
        headers={"Sforce-Locator": "null", "Sforce-NumberOfRecords": "1"},
    )
    assert _Bulk2Client(_sf()).get_query_results("750xx")["locator"] == ""


@responses.activate
def test_bulk2_download_query_results_writes_file() -> None:
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as d:
        responses.get(
            f"{BASE_QUERY}/750xx/results",
            body="Id,Name\n001xx,Acme\n",
            headers={"Sforce-Locator": "", "Sforce-NumberOfRecords": "1"},
            stream=True,
        )
        result = _Bulk2Client(_sf()).download_query_results("750xx", d)
        assert os.path.isfile(result["file"])
        with open(result["file"], encoding="utf-8") as f:
            assert f.read() == "Id,Name\n001xx,Acme\n"


@responses.activate
def test_bulk2_get_ingest_results() -> None:
    responses.get(f"{BASE_INGEST}/750xx/failedResults", body="Id,Error\n001xx,Bad\n")
    assert (
        _Bulk2Client(_sf()).get_ingest_results("750xx", Bulk2ResultsType.failed)
        == "Id,Error\n001xx,Bad\n"
    )


@responses.activate
def test_bulk2_download_ingest_results() -> None:
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as d:
        path = os.path.join(d, "failed.csv")
        responses.get(f"{BASE_INGEST}/750xx/failedResults", body="Id,Error\n", stream=True)
        _Bulk2Client(_sf()).download_ingest_results("750xx", Bulk2ResultsType.failed, path)
        assert os.path.isfile(path)


def test_bulk2_count_csv_records() -> None:
    data = "Id,Name\n001,Acme\n002,Globex\n"
    assert _count_csv_records(data, Bulk2ColumnDelimiter.COMMA, Bulk2LineEnding.LF) == 2


def test_bulk2_dicts_to_csv() -> None:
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


def test_bulk2_dicts_to_csv_empty() -> None:
    assert _dicts_to_csv([], Bulk2ColumnDelimiter.COMMA, Bulk2LineEnding.LF) == ""


def test_bulk2_split_csv_constant_memory_single_batch() -> None:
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


def test_bulk2_split_csv_constant_memory_multiple_batches() -> None:
    data = "Id,Name\n" + "\n".join(f"00{i},Acme" for i in range(1, 6)) + "\n"
    chunks = list(
        _split_csv_constant_memory(
            data, batch_size=2, delimiter=Bulk2ColumnDelimiter.COMMA, line_ending=Bulk2LineEnding.LF
        )
    )
    assert len(chunks) == 3
    assert sum(c[0] for c in chunks) == 5


def test_bulk2_split_csv_constant_memory_empty() -> None:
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


def test_bulk2_delimiter_and_line_ending_enums() -> None:
    from apexbridge.bulk2 import _get_delimiter, _get_line_ending

    assert _get_delimiter(Bulk2ColumnDelimiter.COMMA) == ","
    assert _get_delimiter("TAB") == "\t"
    assert _get_line_ending(Bulk2LineEnding.LF) == "\n"
    assert _get_line_ending("CRLF") == "\r\n"


@responses.activate
def test_bulk2_sf_bulk2_dynamic_attribute() -> None:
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
    from tempfile import TemporaryDirectory

    sf = _sf()
    with TemporaryDirectory() as d:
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
    from tempfile import TemporaryDirectory

    sf = _sf()
    with TemporaryDirectory() as d:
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


def test_bulk2_split_csv_empty_handles_stopiteration() -> None:
    """Test empty CSV (only header) yields nothing."""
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


@responses.activate
def test_bulk2_set_job_state() -> None:
    responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
    assert _Bulk2Client(_sf()).close_job("750xx")["state"] == Bulk2JobState.upload_complete


@responses.activate
def test_bulk2_get_job_query() -> None:
    responses.get(f"{BASE_QUERY}/750xx", json={"id": "750xx", "state": "JobComplete"})
    assert (
        _Bulk2Client(_sf()).get_job("750xx", is_query=True)["state"] == Bulk2JobState.job_complete
    )


@responses.activate
def test_bulk2_get_ingest_results_all_types() -> None:
    responses.get(f"{BASE_INGEST}/750xx/successfulResults", body="Id,sf__Created\n001,true\n")
    responses.get(f"{BASE_INGEST}/750xx/failedResults", body="Id,Error\n001,Bad\n")
    responses.get(f"{BASE_INGEST}/750xx/unprocessedRecords", body="Id\n001\n")

    client = _Bulk2Client(_sf())
    assert (
        client.get_ingest_results("750xx", Bulk2ResultsType.successful)
        == "Id,sf__Created\n001,true\n"
    )
    assert client.get_ingest_results("750xx", Bulk2ResultsType.failed) == "Id,Error\n001,Bad\n"
    assert client.get_ingest_results("750xx", Bulk2ResultsType.unprocessed) == "Id\n001\n"


@responses.activate
def test_bulk2_download_ingest_results_all_types() -> None:
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as d:
        path = os.path.join(d, "results.csv")
        responses.get(f"{BASE_INGEST}/750xx/successfulResults", body="Id\n001\n", stream=True)
        _Bulk2Client(_sf()).download_ingest_results("750xx", Bulk2ResultsType.successful, path)
        assert os.path.isfile(path)


def test_bulk2_delimiter_enums() -> None:
    from apexbridge.bulk2 import _get_delimiter, _get_line_ending

    assert _get_delimiter(Bulk2ColumnDelimiter.COMMA) == ","
    assert _get_delimiter(Bulk2ColumnDelimiter.TAB) == "\t"
    assert _get_delimiter(Bulk2ColumnDelimiter.SEMICOLON) == ";"
    assert _get_line_ending(Bulk2LineEnding.LF) == "\n"
    assert _get_line_ending(Bulk2LineEnding.CRLF) == "\r\n"


def test_bulk2_split_csv_totally_empty() -> None:
    chunks = list(
        _split_csv_constant_memory(
            "",
            batch_size=10,
            delimiter=Bulk2ColumnDelimiter.COMMA,
            line_ending=Bulk2LineEnding.LF,
        )
    )
    assert chunks == []


@responses.activate
def test_bulk2_delete_job_and_validation_errors() -> None:
    sf = _sf()
    client = _Bulk2Client(sf)

    responses.delete(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "Aborted"})
    deleted = client.delete_job("750xx", is_query=False)
    assert deleted["state"] == Bulk2JobState.aborted

    with pytest.raises(ValueError, match="query is required"):
        client.create_job(Bulk2Operation.query)
    with pytest.raises(ValueError, match="object_name is required"):
        client.create_job(Bulk2Operation.insert)

    responses.put(f"{BASE_INGEST}/750xx/batches", status=200, body="Bad CSV")
    with pytest.raises(SalesforceGeneralError, match="Bad CSV"):
        client.upload_batch("750xx", "Id\n001\n")


@responses.activate
def test_bulk2_download_query_results_locator_and_invalid_dir(tmp_path: os.PathLike[str]) -> None:
    sf = _sf()
    client = _Bulk2Client(sf)
    with pytest.raises(ValueError, match="not a directory"):
        client.download_query_results("750xx", os.fspath(tmp_path) + "_missing")

    responses.get(
        f"{BASE_QUERY}/750xx/results",
        body="Id,Name\n001,Acme\n",
        headers={"Sforce-Locator": "null", "Sforce-NumberOfRecords": "1"},
        stream=True,
    )
    res = client.download_query_results("750xx", os.fspath(tmp_path), locator="loc1")
    assert res["locator"] == ""
    assert res["number_of_records"] == 1
    assert os.path.isfile(res["file"])


@responses.activate
def test_bulk2_private_attr_and_not_open_job_and_cleanup_error() -> None:
    sf = _sf()
    with pytest.raises(AttributeError):
        _ = sf.bulk2._private

    responses.post(
        BASE_INGEST,
        json={"id": "750xx", "state": "Aborted", "operation": "insert", "object": "Account"},
        status=201,
    )
    responses.get(f"{BASE_INGEST}/750xx", status=500, body="server error")
    with pytest.raises(SalesforceGeneralError, match="job not open"):
        sf.bulk2.Account.insert(records=[{"Name": "Acme"}])


@responses.activate
def test_bulk2_ingest_csv_file_and_update_delete_hard_delete(tmp_path: os.PathLike[str]) -> None:
    sf = _sf()

    def _mock_ingest_cycle(op: str) -> None:
        responses.post(
            BASE_INGEST,
            json={"id": "750xx", "state": "Open", "operation": op, "object": "Account"},
            status=201,
        )
        responses.put(f"{BASE_INGEST}/750xx/batches", status=201)
        responses.patch(f"{BASE_INGEST}/750xx", json={"id": "750xx", "state": "UploadComplete"})
        responses.get(
            f"{BASE_INGEST}/750xx",
            json={
                "id": "750xx",
                "state": "JobComplete",
                "numberRecordsProcessed": 1,
                "numberRecordsFailed": 0,
            },
        )

    upsert_csv = os.path.join(os.fspath(tmp_path), "upsert.csv")
    with open(upsert_csv, "w", encoding="utf-8") as f:
        f.write("External__c,Name\nEXT1,Acme\n")
    _mock_ingest_cycle("upsert")
    res_upsert = sf.bulk2.Account.upsert(csv_file=upsert_csv, external_id_field="External__c")
    assert res_upsert[0]["numberRecordsProcessed"] == 1

    update_csv = os.path.join(os.fspath(tmp_path), "update.csv")
    with open(update_csv, "w", encoding="utf-8") as f:
        f.write("Id,Name\n001,Acme\n")
    _mock_ingest_cycle("update")
    assert (
        sf.bulk2.Account.update(records=[{"Id": "001", "Name": "Acme"}])[0][
            "numberRecordsProcessed"
        ]
        == 1
    )
    _mock_ingest_cycle("update")
    assert sf.bulk2.Account.update(csv_file=update_csv)[0]["numberRecordsProcessed"] == 1

    id_csv = os.path.join(os.fspath(tmp_path), "ids.csv")
    with open(id_csv, "w", encoding="utf-8") as f:
        f.write("Id\n001\n")
    _mock_ingest_cycle("delete")
    assert sf.bulk2.Account.delete(csv_file=id_csv)[0]["numberRecordsProcessed"] == 1

    _mock_ingest_cycle("hardDelete")
    assert sf.bulk2.Account.hard_delete(csv_file=id_csv)[0]["numberRecordsProcessed"] == 1

    bad_id_csv = os.path.join(os.fspath(tmp_path), "bad_ids.csv")
    with open(bad_id_csv, "w", encoding="utf-8") as f:
        f.write("Id,Name\n001,Acme\n")
    with pytest.raises(ValueError, match="only the Id column"):
        sf.bulk2.Account.hard_delete(csv_file=bad_id_csv)

    for fn in (
        sf.bulk2.Account.upsert,
        sf.bulk2.Account.update,
        sf.bulk2.Account.delete,
        sf.bulk2.Account.hard_delete,
    ):
        with pytest.raises(ValueError, match="exactly one"):
            fn()


@responses.activate
def test_bulk2_query_all_and_download_multi_page_and_file_results(
    tmp_path: os.PathLike[str],
) -> None:
    sf = _sf()
    responses.post(
        BASE_QUERY,
        json={"id": "750q1", "state": "Open", "operation": "queryAll"},
        status=201,
    )
    responses.get(f"{BASE_QUERY}/750q1", json={"id": "750q1", "state": "JobComplete"})
    responses.get(
        f"{BASE_QUERY}/750q1/results",
        body="Id\n001\n",
        headers={"Sforce-Locator": "page2", "Sforce-NumberOfRecords": "1"},
    )
    responses.get(
        f"{BASE_QUERY}/750q1/results",
        body="Id\n002\n",
        headers={"Sforce-Locator": "", "Sforce-NumberOfRecords": "1"},
    )
    pages = list(sf.bulk2.Account.query_all("SELECT Id FROM Account"))
    assert pages == ["Id\n001\n", "Id\n002\n"]

    responses.post(
        BASE_QUERY,
        json={"id": "750q2", "state": "Open", "operation": "query"},
        status=201,
    )
    responses.get(f"{BASE_QUERY}/750q2", json={"id": "750q2", "state": "JobComplete"})
    responses.get(
        f"{BASE_QUERY}/750q2/results",
        body="Id\n001\n",
        headers={"Sforce-Locator": "page2", "Sforce-NumberOfRecords": "1"},
        stream=True,
    )
    responses.get(
        f"{BASE_QUERY}/750q2/results",
        body="Id\n002\n",
        headers={"Sforce-Locator": "", "Sforce-NumberOfRecords": "1"},
        stream=True,
    )
    dl_results = sf.bulk2.Account.download("SELECT Id FROM Account", os.fspath(tmp_path))
    assert len(dl_results) == 2

    unproc_path = os.path.join(os.fspath(tmp_path), "unproc.csv")
    succ_path = os.path.join(os.fspath(tmp_path), "succ.csv")
    responses.get(f"{BASE_INGEST}/750xx/unprocessedRecords", body="Id\n003\n", stream=True)
    responses.get(f"{BASE_INGEST}/750xx/successfulResults", body="Id\n001\n", stream=True)
    assert sf.bulk2.Account.get_unprocessed_records("750xx", file=unproc_path) is None
    assert sf.bulk2.Account.get_successful_records("750xx", file=succ_path) is None
    assert os.path.isfile(unproc_path)
    assert os.path.isfile(succ_path)

    responses.get(f"{BASE_INGEST}/750empty/successfulResults", body="")
    responses.get(f"{BASE_INGEST}/750empty/failedResults", body="")
    responses.get(f"{BASE_INGEST}/750empty/unprocessedRecords", body="")
    parsed = sf.bulk2.Account.get_all_ingest_records("750empty")
    assert parsed == {"successfulRecords": [], "failedRecords": [], "unprocessedRecords": []}
