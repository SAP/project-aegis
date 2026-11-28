"""Record telemetry metrics for Aegis operations.

Ported from SAP Cloud SDK for Python (Apache-2.0),
src/sap_cloud_sdk/core/telemetry/telemetry.py. Differences: tenant is a soft
import of Cloud SDK's get_tenant_id (no hard dependency), and category/outcome
attributes are added (see the ADR's deliberate deviations).
"""

from __future__ import annotations

import logging
from typing import Any

from aegis.telemetry._meter import get_meter
from aegis.telemetry.constants import (
    ATTR_CAPABILITY,
    ATTR_CATEGORY,
    ATTR_DEPRECATED,
    ATTR_FUNCTIONALITY,
    ATTR_OUTCOME,
    ATTR_SAP_TENANT_ID,
    ATTR_SOURCE,
    ERROR_COUNTER_NAME,
    REQUEST_COUNTER_NAME,
)

logger = logging.getLogger("aegis")

_request_counter = None
_error_counter = None


def _get_tenant_id() -> str:
    # Inherit the tenant the agent set via Cloud SDK's set_tenant_id(), if it runs
    # Cloud SDK. No dependency: absent SDK -> "". Never raises into a verdict.
    try:
        from sap_cloud_sdk.core.telemetry import get_tenant_id  # type: ignore[import-not-found]

        return get_tenant_id() or ""
    except Exception:  # noqa: BLE001 — soft, optional dependency
        return ""


def default_attributes(
    capability: str,
    source: str | None,
    functionality: str,
    category: str,
    outcome: str | None = None,
    deprecated: bool = False,
) -> dict[str, Any]:
    """Per-call attributes. Resource attributes come from the agent's provider."""
    attributes: dict[str, Any] = {
        ATTR_SAP_TENANT_ID: _get_tenant_id(),
        ATTR_CAPABILITY: str(capability),
        ATTR_FUNCTIONALITY: functionality,
        ATTR_SOURCE: str(source) if source else "user-facing",
        ATTR_CATEGORY: str(category),
        ATTR_DEPRECATED: deprecated,
    }
    if outcome is not None:
        attributes[ATTR_OUTCOME] = str(outcome)
    return attributes


def _initialize_metrics() -> None:
    global _request_counter, _error_counter
    meter = get_meter()
    if meter is None:
        return
    try:
        _request_counter = meter.create_counter(
            name=REQUEST_COUNTER_NAME,
            description="Number of requests to a specific capability functionality",
            unit="{requests}",
        )
        _error_counter = meter.create_counter(
            name=ERROR_COUNTER_NAME,
            description="Number of errors for a specific capability functionality",
            unit="{errors}",
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("Failed to initialize telemetry metrics: %s", e)


def record_request_metric(
    capability: str,
    source: str | None,
    functionality: str,
    category: str,
    outcome: str,
    deprecated: bool = False,
) -> None:
    global _request_counter
    if _request_counter is None:
        _initialize_metrics()
    if _request_counter is None:
        return
    try:
        _request_counter.add(
            1, default_attributes(capability, source, functionality, category, outcome, deprecated)
        )
    except Exception as e:  # noqa: BLE001 — telemetry must never raise into a verdict
        logger.debug("Failed to record request metric: %s", e)


def record_error_metric(
    capability: str,
    source: str | None,
    functionality: str,
    category: str,
    deprecated: bool = False,
) -> None:
    global _error_counter
    if _error_counter is None:
        _initialize_metrics()
    if _error_counter is None:
        return
    try:
        _error_counter.add(
            1, default_attributes(capability, source, functionality, category, deprecated=deprecated)
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("Failed to record error metric: %s", e)
