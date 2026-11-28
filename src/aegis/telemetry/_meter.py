"""The agent's OTel meter, or None when telemetry is unavailable or disabled.

Replaces SAP Cloud SDK's core/telemetry/_provider.py: Aegis never installs a
provider or exporter of its own — it records onto whatever MeterProvider the
agent already configured, so Aegis adds no OTel SDK/exporter dependency.
"""

from __future__ import annotations

import os
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version

from aegis.telemetry.constants import INSTRUMENTATION_SCOPE

_meter = None


def _aegis_version() -> str:
    # Dist name is the placeholder "aegis-placeholder"; fall back if renamed or
    # run from an uninstalled checkout. Version is only a scope label.
    try:
        return _dist_version("aegis-placeholder")
    except PackageNotFoundError:
        return "0.0.0"


def get_meter():
    """Return the agent's meter, or None when disabled / OTel is absent."""
    global _meter
    if os.getenv("AEGIS_OTEL_DISABLED", "false").lower() == "true":
        return None
    if _meter is None:
        try:
            from opentelemetry import metrics  # provided by the agent, not Aegis
        except ImportError:  # pragma: no cover — opentelemetry-api is a core dep
            return None
        _meter = metrics.get_meter(INSTRUMENTATION_SCOPE, version=_aegis_version())
    return _meter
