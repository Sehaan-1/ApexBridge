"""ApexBridge: a typed, security-hardened Salesforce client.

Phase 1 rebuilds the useful public surface of ``simple-salesforce`` slice by
slice. Phase 2 adds a personal CRM workbench on top of it. Everything that
downstream code may rely on is re-exported here, so no consumer needs to import
private modules.
"""

from apexbridge._version import __version__
from apexbridge.api import DEFAULT_API_VERSION, Salesforce, SFType
from apexbridge.bulk2 import (
    Bulk2ColumnDelimiter,
    Bulk2JobState,
    Bulk2LineEnding,
    Bulk2Operation,
    Bulk2ResultsType,
    SFBulk2Type,
)
from apexbridge.crm import (
    Application,
    ApplicationStage,
    Company,
    Contact,
    CRMRepository,
    FollowUp,
    Interaction,
    InteractionType,
)
from apexbridge.exceptions import (
    SalesforceAuthenticationFailed,
    SalesforceError,
    SalesforceExpiredSession,
    SalesforceGeneralError,
    SalesforceMalformedRequest,
    SalesforceMoreThanOneRecord,
    SalesforceRefusedRequest,
    SalesforceResourceNotFound,
)
from apexbridge.format import format_external_id, format_soql
from apexbridge.ingest import ContactRow, Plan, PlanAction, PlanRow, apply_plan, plan_upsert
from apexbridge.login import SalesforceLogin
from apexbridge.metadata import MetadataType, SFMdapiType, SFMetadataApi
from apexbridge.mirror import LocalMirror

__all__ = [
    "DEFAULT_API_VERSION",
    "Application",
    "ApplicationStage",
    "Bulk2ColumnDelimiter",
    "Bulk2JobState",
    "Bulk2LineEnding",
    "Bulk2Operation",
    "Bulk2ResultsType",
    "CRMRepository",
    "Company",
    "Contact",
    "ContactRow",
    "FollowUp",
    "Interaction",
    "InteractionType",
    "LocalMirror",
    "MetadataType",
    "Plan",
    "PlanAction",
    "PlanRow",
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
    "apply_plan",
    "format_external_id",
    "format_soql",
    "plan_upsert",
]
