"""Telemetry for Aegis: span tracing (existing) + usage metrics (Cloud SDK port)."""

from aegis.telemetry._tracing import start_span
from aegis.telemetry.constants import Capability, Category, Outcome
from aegis.telemetry.metrics_decorator import mutate_outcome, record_metrics, validate_outcome

__all__ = [
    "start_span",
    "record_metrics",
    "mutate_outcome",
    "validate_outcome",
    "Capability",
    "Category",
    "Outcome",
]
