"""Telemetry for Aegis: span tracing (existing) + usage metrics (Cloud SDK port)."""

from aegis.telemetry._tracing import start_span
from aegis.telemetry.constants import Capability, Category, Outcome
from aegis.telemetry.metrics_decorator import record_metrics

__all__ = ["start_span", "record_metrics", "Capability", "Category", "Outcome"]
