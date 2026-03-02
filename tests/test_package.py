from __future__ import annotations

import importlib.metadata
import importlib.resources
import subprocess
import sys

import apexbridge

EXPECTED_PUBLIC_NAMES = {
    "SalesforceAuthenticationFailed",
    "SalesforceError",
    "SalesforceExpiredSession",
    "SalesforceGeneralError",
    "SalesforceMalformedRequest",
    "SalesforceMoreThanOneRecord",
    "SalesforceRefusedRequest",
    "SalesforceResourceNotFound",
    "__version__",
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


def test_core_import_does_not_pull_in_an_http_stack() -> None:
    script = (
        "import sys, apexbridge;"
        "loaded = {'requests', 'httpx', 'urllib3'} & set(sys.modules);"
        "assert not loaded, loaded"
    )

    subprocess.run([sys.executable, "-c", script], check=True)
