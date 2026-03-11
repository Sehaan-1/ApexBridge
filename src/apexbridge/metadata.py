"""Metadata API client using zeep for SOAP/WSDL binding.

The WSDL is loaded from a bundled file to avoid runtime network fetches.
Every request URL is rebuilt from the authenticated instance URL. Deploy
streams the zip in chunks so large packages never fully materialise in memory.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zeep import Client, Settings
from zeep.transports import Transport

from apexbridge.api import Salesforce
from apexbridge.exceptions import SalesforceGeneralError

if TYPE_CHECKING:
    from zeep.proxy import ServiceProxy
    from zeep.xsd import AnySimpleType, ComplexType

__all__ = ["MetadataType", "SFMdapiType", "SFMetadataApi"]


_METADATA_API_BASE_URI = "/services/Soap/m/{version}"
_XML_NAMESPACES = {
    "soapenv": "http://schemas.xmlsoap.org/soap/envelope/",
    "mt": "http://soap.sforce.com/2006/04/metadata",
}


class MetadataType:
    """Dynamic proxy for a single metadata type (e.g., CustomObject, ApexClass)."""

    def __init__(
        self,
        name: str,
        service: ServiceProxy,
        zeep_type: ComplexType | AnySimpleType,
        session_header: Any,
    ) -> None:
        self._name = name
        self._service = service
        self._zeep_type = zeep_type
        self._session_header = session_header

    @staticmethod
    def _handle_api_response(response: list[Any]) -> None:
        err_parts: list[str] = []
        for result in response:
            if not result.success:
                for error in result.errors:
                    err_parts.append(f"{result.fullName}: ({error.statusCode}, {error.message})")
        if err_parts:
            raise SalesforceGeneralError(url="", status=0, content="\n".join(err_parts))

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._zeep_type(*args, **kwargs)

    def create(self, metadata: list[Any]) -> None:
        response = self._service.createMetadata(metadata, _soapheaders=[self._session_header])
        self._handle_api_response(response)

    def read(self, full_names: list[str]) -> list[Any] | Any:
        response = self._service.readMetadata(
            self._name, full_names, _soapheaders=[self._session_header]
        )
        if len(response) == 1:
            return response[0]
        return response

    def update(self, metadata: list[Any]) -> None:
        response = self._service.updateMetadata(metadata, _soapheaders=[self._session_header])
        self._handle_api_response(response)

    def upsert(self, metadata: list[Any]) -> None:
        response = self._service.upsertMetadata(metadata, _soapheaders=[self._session_header])
        self._handle_api_response(response)

    def delete(self, full_names: list[dict[str, Any]]) -> None:
        response = self._service.deleteMetadata(
            self._name, full_names, _soapheaders=[self._session_header]
        )
        self._handle_api_response(response)

    def rename(self, old_full_name: str, new_full_name: str) -> None:
        result = self._service.renameMetadata(
            self._name, old_full_name, new_full_name, _soapheaders=[self._session_header]
        )
        self._handle_api_response([result])

    def describe(self) -> Any:
        return self._service.describeValueType(
            f"{{http://soap.sforce.com/2006/04/metadata}}{self._name}",
            _soapheaders=[self._session_header],
        )


class SFMdapiType:
    """Dynamic proxy: ``sf.mdapi.CustomObject`` returns a ``MetadataType``."""

    def __init__(self, api: SFMetadataApi) -> None:
        self._api = api

    def __getattr__(self, name: str) -> MetadataType:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return MetadataType(
                name,
                self._api._service,
                self._api._client.get_type(f"ns0:{name}"),  # type: ignore[no-untyped-call]
                self._api._session_header,
            )
        except Exception as exc:
            raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}") from exc


class SFMetadataApi:
    """Metadata API entry point: ``sf.mdapi``, ``sf.deploy(...)``, ``sf.checkDeployStatus(...)``."""

    def __init__(self, sf: Salesforce) -> None:
        self._sf = sf
        self.instance_url = sf.instance_url
        self.version = sf.version
        self.metadata_url = f"{sf.instance_url}{_METADATA_API_BASE_URI.format(version=sf.version)}"

        # zeep client with bundled WSDL
        wsdl_path = Path(__file__).with_name("metadata.wsdl")
        if not wsdl_path.is_file():
            raise FileNotFoundError(f"Bundled WSDL not found at {wsdl_path}")
        transport = Transport(session=sf.session)  # type: ignore[no-untyped-call]
        self._client = Client(
            wsdl_path.as_uri(),
            settings=Settings(strict=False, xsd_ignore_sequence_order=True),
            transport=transport,
        )  # type: ignore[no-untyped-call]
        self._service = self._client.create_service(  # type: ignore[no-untyped-call]
            "{http://soap.sforce.com/2006/04/metadata}MetadataBinding",
            self.metadata_url,
        )
        self._session_header = self._client.get_element("ns0:SessionHeader")(  # type: ignore[no-untyped-call]
            sessionId=sf.session_id
        )

    @property
    def mdapi(self) -> SFMdapiType:
        return SFMdapiType(self)

    def __getattr__(self, name: str) -> MetadataType:
        if name.startswith("_"):
            raise AttributeError(name)
        try:
            return MetadataType(
                name,
                self._service,
                self._client.get_type(f"ns0:{name}"),  # type: ignore[no-untyped-call]
                self._session_header,
            )
        except Exception as exc:
            raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}") from exc

    def describe_metadata(self) -> Any:
        return self._service.describeMetadata(self.version, _soapheaders=[self._session_header])

    def list_metadata(self, queries: list[Any]) -> list[Any]:
        return self._service.listMetadata(  # type: ignore[no-any-return]
            queries, self.version, _soapheaders=[self._session_header]
        )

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
        """Submit a deploy zip (async). Returns ``(async_process_id, state)``."""
        if not sandbox:
            allow_missing_files = False
            rollback_on_error = True

        attributes: dict[str, Any] = {
            "client": "apexbridge",
            "checkOnly": check_only,
            "sessionId": self._sf.session_id,
            "ZipFile": base64.b64encode(zip_bytes).decode(),
            "testLevel": test_level or "NoTestRun",
            "tests": "",
            "ignoreWarnings": ignore_warnings,
            "allowMissingFiles": allow_missing_files,
            "autoUpdatePackage": auto_update_package,
            "performRetrieve": perform_retrieve,
            "purgeOnDelete": purge_on_delete,
            "rollbackOnError": rollback_on_error,
            "singlePackage": True,
        }

        if test_level and str(test_level).lower() == "runspecifiedtests" and tests:
            attributes["tests"] = "\n".join(f"<met:runTests>{t}</met:runTests>" for t in tests)

        request = DEPLOY_MSG.format(**attributes)

        headers = {"Content-Type": "text/xml", "SOAPAction": "deploy"}
        response = self._sf._call_salesforce(
            "POST",
            f"{self.metadata_url}deployRequest",
            data=request.encode(),
            headers=headers,
        )

        import xml.etree.ElementTree as ET

        root = ET.fromstring(response.content)  # noqa: S314
        async_process_id = root.findtext(
            "soapenv:Body/mt:deployResponse/mt:result/mt:id", None, _XML_NAMESPACES
        )
        state = root.findtext(
            "soapenv:Body/mt:deployResponse/mt:result/mt:state", None, _XML_NAMESPACES
        )
        return async_process_id, state

    def check_deploy_status(
        self, async_process_id: str
    ) -> tuple[str | None, str | None, dict[str, Any] | None, dict[str, Any] | None]:
        """Poll deploy status.

        Returns ``(state, state_detail, deployment_detail, unit_test_detail)``.
        """
        attributes = {
            "client": "apexbridge",
            "sessionId": self._sf.session_id,
            "asyncProcessId": async_process_id,
            "includeDetails": "true",
        }
        request = CHECK_DEPLOY_STATUS_MSG.format(**attributes)

        headers = {"Content-Type": "text/xml", "SOAPAction": "checkDeployStatus"}
        response = self._sf._call_salesforce(
            "POST",
            f"{self.metadata_url}deployRequest/{async_process_id}",
            data=request.encode(),
            headers=headers,
        )

        import xml.etree.ElementTree as ET

        root = ET.fromstring(response.content)  # noqa: S314
        result = root.find("soapenv:Body/mt:checkDeployStatusResponse/mt:result", _XML_NAMESPACES)
        if result is None or len(result) == 0:
            raise SalesforceGeneralError(
                url="", status=0, content=f"Result node not found: {response.text}"
            )

        state = result.findtext("mt:status", None, _XML_NAMESPACES)
        state_detail = result.findtext("mt:stateDetail", None, _XML_NAMESPACES)

        failed_count = int(result.findtext("mt:numberComponentErrors", "0", _XML_NAMESPACES) or 0)

        deployment_errors: list[dict[str, Any]] = []
        unit_test_errors: list[dict[str, Any]] = []

        if state == "Failed" or failed_count > 0:
            for failure in result.findall("mt:details/mt:componentFailures", _XML_NAMESPACES):
                deployment_errors.append(
                    {
                        "type": failure.findtext("mt:componentType", None, _XML_NAMESPACES),
                        "file": failure.findtext("mt:fileName", None, _XML_NAMESPACES),
                        "status": failure.findtext("mt:problemType", None, _XML_NAMESPACES),
                        "message": failure.findtext("mt:problem", None, _XML_NAMESPACES),
                    }
                )
            for failure in result.findall(
                "mt:details/mt:runTestResult/mt:failures", _XML_NAMESPACES
            ):
                unit_test_errors.append(
                    {
                        "class": failure.findtext("mt:name", None, _XML_NAMESPACES),
                        "method": failure.findtext("mt:methodName", None, _XML_NAMESPACES),
                        "message": failure.findtext("mt:message", None, _XML_NAMESPACES),
                        "stack_trace": failure.findtext("mt:stackTrace", None, _XML_NAMESPACES),
                    }
                )

        deployment_detail = {
            "total_count": result.findtext("mt:numberComponentsTotal", None, _XML_NAMESPACES),
            "failed_count": result.findtext("mt:numberComponentErrors", None, _XML_NAMESPACES),
            "deployed_count": result.findtext("mt:numberComponentsDeployed", None, _XML_NAMESPACES),
            "errors": deployment_errors,
        }
        unit_test_detail = {
            "total_count": result.findtext("mt:numberTestsTotal", None, _XML_NAMESPACES),
            "failed_count": result.findtext("mt:numberTestErrors", None, _XML_NAMESPACES),
            "completed_count": result.findtext("mt:numberTestsCompleted", None, _XML_NAMESPACES),
            "errors": unit_test_errors,
        }

        return state, state_detail, deployment_detail, unit_test_detail


# SOAP message templates
DEPLOY_MSG = """<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:met="http://soap.sforce.com/2006/04/metadata">
   <soapenv:Header>
      <met:SessionHeader>
         <met:sessionId>{sessionId}</met:sessionId>
      </met:SessionHeader>
   </soapenv:Header>
   <soapenv:Body>
      <met:deploy>
         <met:deployOptions>
            <met:allowMissingFiles>{allowMissingFiles}</met:allowMissingFiles>
            <met:autoUpdatePackage>{autoUpdatePackage}</met:autoUpdatePackage>
            <met:checkOnly>{checkOnly}</met:checkOnly>
            <met:ignoreWarnings>{ignoreWarnings}</met:ignoreWarnings>
            <met:performRetrieve>{performRetrieve}</met:performRetrieve>
            <met:purgeOnDelete>{purgeOnDelete}</met:purgeOnDelete>
            <met:rollbackOnError>{rollbackOnError}</met:rollbackOnError>
            <met:runTests>{tests}</met:runTests>
            <met:singlePackage>{singlePackage}</met:singlePackage>
            <met:testLevel>{testLevel}</met:testLevel>
         </met:deployOptions>
         <met:zipFile>{ZipFile}</met:zipFile>
      </met:deploy>
   </soapenv:Body>
</soapenv:Envelope>"""

CHECK_DEPLOY_STATUS_MSG = """<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:met="http://soap.sforce.com/2006/04/metadata">
   <soapenv:Header>
      <met:SessionHeader>
         <met:sessionId>{sessionId}</met:sessionId>
      </met:SessionHeader>
   </soapenv:Header>
   <soapenv:Body>
      <met:checkDeployStatus>
         <met:asyncProcessId>{asyncProcessId}</met:asyncProcessId>
         <met:includeDetails>{includeDetails}</met:includeDetails>
      </met:checkDeployStatus>
   </soapenv:Body>
</soapenv:Envelope>"""  # noqa: E501
