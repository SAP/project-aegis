"""Compatibility test: sap-aegis running in the same process as sap-cloud-sdk.

Runs only in the ``pytest (sap-cloud-sdk compat)`` CI job. The job's install step proves
the two packages resolve together. This test proves they work together: an aegis guard
span is recorded as a child of the sap-cloud-sdk span it runs under.

Other jobs do not install sap-cloud-sdk, so this module skips when the package is missing.
It checks only that the package is installed, without importing it, so a package that is
installed but broken is not mistaken for a missing one: the scenario fails to import it,
and the test fails instead of skipping.

The scenario runs in a fresh interpreter for two reasons:

1. The global tracer provider can be set only once per process, so setting it in the
   pytest process would leak into ``tests/unit/test_telemetry.py``.
2. A fresh process matches an application, which configures tracing once at startup.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys

import pytest

# Not pytest.importorskip: it also skips when the package is installed but fails to
# import, which would hide a broken sap-cloud-sdk release in the compat job.
if importlib.util.find_spec("sap_cloud_sdk") is None:
    pytest.skip("requires sap-cloud-sdk (installed in the sap-cloud-sdk compat CI job)", allow_module_level=True)

_SCENARIO = """
import asyncio

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sap_cloud_sdk.core.telemetry import invoke_agent_span

from aegis import Guard
from aegis.validators.detection import ContentFilter

exporter = InMemorySpanExporter()
provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(exporter))
trace.set_tracer_provider(provider)


async def main():
    guard = Guard("compat").use(ContentFilter(blocked_topics=["password"]))
    # Use the yielded span, not a lookup by name, so a change to sap-cloud-sdk's span
    # naming cannot break this test.
    with invoke_agent_span("sap", agent_name="compat-agent") as agent_span:
        result = await guard.validate(value="hello")
    assert not result.has_failures, result.failures
    agent_context = agent_span.get_span_context()

    spans = {span.name: span for span in exporter.get_finished_spans()}
    assert "guard.compat.validate" in spans, sorted(spans)
    guard_span = spans["guard.compat.validate"]

    assert guard_span.parent is not None, "aegis span has no parent"
    assert guard_span.parent.span_id == agent_context.span_id, "aegis span is not a child of the agent span"
    assert guard_span.context.trace_id == agent_context.trace_id, "aegis span is in a different trace"


asyncio.run(main())
"""


def test_aegis_span_nests_under_sap_cloud_sdk_span():
    # 1. -I (isolated mode) keeps the working directory and PYTHON* variables off the
    #    child's import path, so it imports only the installed packages.
    # 2. A failed assertion makes the child exit non-zero, and its output is shown below.
    #    A hang raises TimeoutExpired after 120 seconds, which fails the test.
    completed = subprocess.run(
        [sys.executable, "-I", "-c", _SCENARIO],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
