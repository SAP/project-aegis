"""The agent's OTel meter, or None when telemetry is unavailable or disabled.

Replaces SAP Cloud SDK's core/telemetry/_provider.py: Aegis never installs a
provider or exporter of its own — it records onto whatever MeterProvider the
agent already configured, so Aegis adds no OTel SDK/exporter dependency.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from aegis.telemetry._version import aegis_version
from aegis.telemetry.constants import INSTRUMENTATION_SCOPE

if TYPE_CHECKING:
    from opentelemetry.metrics import Meter

_meter = None


def get_meter() -> "Meter | None":
    """Return the agent's meter, or None when disabled / OTel is absent."""
    global _meter
    if os.getenv("AEGIS_OTEL_DISABLED", "false").lower() == "true":
        return None
    if _meter is None:
        try:
            from opentelemetry import metrics  # provided by the agent, not Aegis
        except ImportError:  # pragma: no cover — opentelemetry-api is a core dep
            return None
        _meter = metrics.get_meter(INSTRUMENTATION_SCOPE, version=aegis_version())
    return _meter
