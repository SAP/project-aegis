"""Telemetry constants and types.

Ported from SAP Cloud SDK for Python (Apache-2.0),
src/sap_cloud_sdk/core/telemetry/constants.py — renamed for Aegis, with
category/outcome added (see the ADR's deliberate deviations).
"""

from __future__ import annotations

import enum

# Metric names
REQUEST_COUNTER_NAME = "sap.aegis.capability.requests"
ERROR_COUNTER_NAME = "sap.aegis.capability.errors"

# Attribute keys
ATTR_SAP_TENANT_ID = "sap.tenancy.tenant_id"
ATTR_CAPABILITY = "sap.aegis.capability"
ATTR_FUNCTIONALITY = "sap.aegis.functionality"
ATTR_SOURCE = "sap.aegis.source"
ATTR_CATEGORY = "sap.aegis.category"
ATTR_OUTCOME = "sap.aegis.outcome"
ATTR_DEPRECATED = "sap.aegis.deprecated"

INSTRUMENTATION_SCOPE = "aegis"


class Capability(enum.StrEnum):
    VALIDATOR = "validator"
    ENGINE = "engine"


class Category(enum.StrEnum):
    PROMPT_INJECTION = "prompt_injection"
    JAILBREAK = "jailbreak"
    PII = "pii"
    SECRETS = "secrets"
    TOXICITY = "toxicity"
    OTHER = "other"


class Outcome(enum.StrEnum):
    PASS = "pass"
    BLOCK = "block"
    MUTATE = "mutate"
