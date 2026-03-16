from __future__ import annotations

import importlib.metadata
import importlib.resources

import apexbridge

EXPECTED_PUBLIC_NAMES = {
    "Application",
    "ApplicationStage",
    "Bulk2ColumnDelimiter",
    "Bulk2JobState",
    "Bulk2LineEnding",
    "Bulk2Operation",
    "Bulk2ResultsType",
    "Company",
    "Contact",
    "CRMRepository",
    "DEFAULT_API_VERSION",
    "FollowUp",
    "Interaction",
    "InteractionType",
    "LocalMirror",
    "MetadataType",
    "SFBulk2Type",
    "SFMdapiType",
    "SFMetadataApi",
    "SFType",
    "Salesforce",
    "SalesforceAuthenticationFailed",
    "SalesforceError",
    "SalesforceExpiredSession",
    "SalesforceGeneralError",
    "SalesforceLogin",
    "SalesforceMalformedRequest",
    "SalesforceMoreThanOneRecord",
    "SalesforceRefusedRequest",
    "SalesforceResourceNotFound",
    "__version__",
    "format_external_id",
    "format_soql",
}


def test_version_matches_distribution_metadata() -> None:
    assert importlib.metadata.version("apexbridge") == apexbridge.__version__


def test_public_surface_is_complete() -> None:
    assert set(apexbridge.__all__) == EXPECTED_PUBLIC_NAMES
    for name in apexbridge.__all__:
        assert hasattr(apexbridge, name)


def test_py_typed_marker_ships_with_package() -> None:
    marker = importlib.resources.files("apexbridge").joinpath("py.typed")

    assert marker.is_file()
