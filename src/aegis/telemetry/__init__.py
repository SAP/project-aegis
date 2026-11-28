"""Telemetry for Aegis: span tracing (existing) + usage metrics (Cloud SDK port)."""

from aegis.telemetry._tracing import start_span
from aegis.telemetry.constants import Capability, Category, Outcome

__all__ = ["start_span", "Capability", "Category", "Outcome"]
