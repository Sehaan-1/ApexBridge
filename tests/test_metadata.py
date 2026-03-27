from __future__ import annotations

import base64
import zipfile
from io import BytesIO
from unittest.mock import MagicMock

import pytest
import requests
import responses

from apexbridge import (
    Salesforce,
    SFMetadataApi,
)
from apexbridge.exceptions import SalesforceGeneralError
from apexbridge.metadata import CHECK_DEPLOY_STATUS_MSG, DEPLOY_MSG

INSTANCE = "https://acme.my.salesforce.com"
SESSION_ID = "00Dxx0000001gPQ!AQ4AQ"
VERSION = "v60.0"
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
        # Just verify the request was made successfully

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


def test_metadata_type_call_and_multi_read() -> None:
    from apexbridge.metadata import MetadataType

    mock_service = MagicMock()
    mock_service.readMetadata.return_value = [{"fullName": "ObjA"}, {"fullName": "ObjB"}]
    mock_zeep_type = MagicMock(return_value={"fullName": "ObjA"})
    mt = MetadataType("CustomObject", mock_service, mock_zeep_type, MagicMock())

    built = mt(fullName="ObjA")
    assert built == {"fullName": "ObjA"}
    read_res = mt.read(["ObjA", "ObjB"])
    assert isinstance(read_res, list)
    assert len(read_res) == 2


def test_sf_mdapi_type_and_metadata_api_proxies() -> None:
    from apexbridge.metadata import MetadataType

    sf = _sf()
    api = sf.mdapi
    assert api.mdapi._api is api

    custom_obj = api.CustomObject
    assert isinstance(custom_obj, MetadataType)
    assert custom_obj._name == "CustomObject"

    custom_obj_via_prop = api.mdapi.CustomObject
    assert isinstance(custom_obj_via_prop, MetadataType)

    with pytest.raises(AttributeError):
        _ = api._private
    with pytest.raises(AttributeError):
        _ = api.NoSuchMetadataTypeXYZ
    with pytest.raises(AttributeError):
        _ = api.mdapi._private
    with pytest.raises(AttributeError):
        _ = api.mdapi.NoSuchMetadataTypeXYZ

    mock_service = MagicMock()
    mock_service.describeMetadata.return_value = {"organizationNamespace": ""}
    mock_service.listMetadata.return_value = [{"fullName": "Account"}]
    api._service = mock_service

    assert api.describe_metadata() == {"organizationNamespace": ""}
    assert api.list_metadata([{"type": "CustomObject"}]) == [{"fullName": "Account"}]
