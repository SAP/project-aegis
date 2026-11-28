# Aegis Usage Counters Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add OTel delta counters that record which validator ran and with what outcome, emitted at the guard chokepoints onto whatever MeterProvider the agent already installed.

**Architecture:** Extend the existing `src/aegis/telemetry.py` (which today only does tracing) with a meter, two counters, and two total (never-raising) record helpers. Call those helpers once in `Guard._run_one` and once per branch in `MutationGuard._run_all`. No new dependency — `opentelemetry-api` is already a core dep; the SDK used in tests is the existing `telemetry` extra.

**Tech Stack:** Python 3.13, `opentelemetry-api` (metrics), pytest (`asyncio_mode = auto`), `uv`.

**Test runner for every step below:** `uv run --extra dev --extra telemetry pytest ...`
(The `telemetry` extra provides `opentelemetry-sdk`, which the in-memory metric reader needs.)

---

## File structure

| File | Change | Responsibility |
| --- | --- | --- |
| `src/aegis/telemetry.py` | Modify | Add meter, `sap.aegis.validator.requests` / `.errors` counters, `record_validator_run` / `record_validator_error`, tenant lookup, and a version helper that replaces the hardcoded `"0.2.0"`. |
| `src/aegis/guard.py` | Modify (`_run_one`, lines 95-120) | Record a run (pass/block) and an error (on exception) per validator. |
| `src/aegis/mutation_guard.py` | Modify (`_run_all`, lines 82-129) | Record a run (pass/block/mutate) and an error per validator. |
| `tests/unit/test_telemetry.py` | Modify | New `TestTelemetryMetrics` class: unit tests for the helpers + end-to-end tests through both guards. |

**Conventions fixed now so later tasks match:**
- Helper names: `record_validator_run(name: str, outcome: str) -> None`, `record_validator_error(name: str) -> None`.
- `outcome` values: `"pass"`, `"block"`, `"mutate"`.
- Attribute keys: `"functionality"`, `"outcome"`, `"sap.tenancy.tenant_id"`.
- Counter names: `"sap.aegis.validator.requests"`, `"sap.aegis.validator.errors"`.

---

## Task 1: Telemetry helpers in `src/aegis/telemetry.py`

**Files:**
- Modify: `src/aegis/telemetry.py`
- Test: `tests/unit/test_telemetry.py`

- [ ] **Step 1: Write the failing unit tests**

Append to `tests/unit/test_telemetry.py`:

```python
def _requests_points(reader, name="sap.aegis.validator.requests"):
    """Flatten every data point for a metric out of an InMemoryMetricReader."""
    data = reader.get_metrics_data()
    points = []
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                if metric.name == name:
                    points.extend(metric.data.data_points)
    return points


class TestTelemetryMetrics:
    """Verify the usage counters record the right attributes and never raise."""

    @pytest.fixture
    def reader(self):
        pytest.importorskip("opentelemetry.sdk.metrics")
        from opentelemetry import metrics
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import InMemoryMetricReader

        import aegis.telemetry as tel

        reader = InMemoryMetricReader()
        # set_meter_provider is first-call-wins per process; this file is the only
        # meter-provider setter, and the span tests only set a *tracer* provider.
        metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
        # Rebind the module's cached meter/counters to this provider.
        tel._meter = tel._requests_counter = tel._errors_counter = None
        return reader

    def test_run_records_outcome(self, reader):
        from aegis.telemetry import record_validator_run

        record_validator_run("URun", "pass")
        record_validator_run("URun", "block")

        points = _requests_points(reader)
        outcomes = {
            p.attributes.get("outcome")
            for p in points
            if p.attributes.get("functionality") == "URun"
        }
        assert {"pass", "block"} <= outcomes

    def test_error_records(self, reader):
        from aegis.telemetry import record_validator_error

        record_validator_error("UErr")

        points = _requests_points(reader, "sap.aegis.validator.errors")
        assert any(p.attributes.get("functionality") == "UErr" for p in points)

    def test_disabled_env_is_noop(self, reader, monkeypatch):
        from aegis.telemetry import record_validator_run

        monkeypatch.setenv("AEGIS_OTEL_DISABLED", "true")
        import aegis.telemetry as tel

        tel._meter = tel._requests_counter = tel._errors_counter = None
        record_validator_run("UDisabled", "pass")

        points = _requests_points(reader)
        assert not any(p.attributes.get("functionality") == "UDisabled" for p in points)

    def test_record_never_raises_even_with_no_provider(self):
        # Helpers are total: they must return None, never propagate, regardless of state.
        from aegis.telemetry import record_validator_error, record_validator_run

        assert record_validator_run("UX", "pass") is None
        assert record_validator_error("UX") is None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestTelemetryMetrics -v`
Expected: FAIL — `ImportError: cannot import name 'record_validator_run' from 'aegis.telemetry'`.

- [ ] **Step 3: Implement the helpers**

Replace the current head of `src/aegis/telemetry.py` (the `try/except` that builds `_tracer` with the hardcoded `"0.2.0"`) and add the metrics section. The full new top of the file:

```python
from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
from typing import Any

logger = logging.getLogger("aegis")


def _aegis_version() -> str:
    # ponytail: the dist name is the placeholder "aegis-placeholder"; fall back
    # if it is ever renamed or run from an uninstalled checkout. The version is
    # only an instrumentation-scope label, so a fallback is harmless.
    try:
        return _dist_version("aegis-placeholder")
    except PackageNotFoundError:
        return "0.0.0"


_VERSION = _aegis_version()

try:
    from opentelemetry import trace

    _tracer = trace.get_tracer("aegis", _VERSION)
except ImportError:  # pragma: no cover — defensive fallback
    _tracer = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Usage metrics (recorded at the guard chokepoints)
# ---------------------------------------------------------------------------

_meter = None
_requests_counter = None
_errors_counter = None


def _telemetry_disabled() -> bool:
    return os.getenv("AEGIS_OTEL_DISABLED", "false").lower() == "true"


def _counters():
    """The (requests, errors) counters, or (None, None) when telemetry is off.

    opentelemetry-api always imports (it is a core dep) and is a no-op when no
    MeterProvider is configured, so there is no ImportError to guard here.
    """
    global _meter, _requests_counter, _errors_counter
    if _telemetry_disabled():
        return None, None
    if _requests_counter is None:
        from opentelemetry import metrics

        _meter = metrics.get_meter("aegis", _VERSION)
        _requests_counter = _meter.create_counter("sap.aegis.validator.requests")
        _errors_counter = _meter.create_counter("sap.aegis.validator.errors")
    return _requests_counter, _errors_counter


def _tenant_attributes() -> dict[str, str]:
    # Inherit the tenant the app set via Cloud SDK's set_tenant_id(). get_tenant_id()
    # is a ContextVar lookup returning "" when unset, so the only failure is the SDK
    # not being installed -> no tenant attribute. Telemetry must never break a verdict.
    try:
        from sap_cloud_sdk.core.telemetry import get_tenant_id  # type: ignore[import-not-found]

        tenant_id = get_tenant_id()
    except Exception:  # noqa: BLE001 — soft, optional dependency
        return {}
    return {"sap.tenancy.tenant_id": tenant_id} if tenant_id else {}


def record_validator_run(name: str, outcome: str) -> None:
    """Count one validator run. Never raises — telemetry can't change a verdict."""
    requests, _ = _counters()
    if requests is None:
        return
    try:
        requests.add(1, {"functionality": name, "outcome": outcome, **_tenant_attributes()})
    except Exception:  # noqa: BLE001  # pragma: no cover — must never propagate
        logger.debug("telemetry: failed to record validator run", exc_info=True)


def record_validator_error(name: str) -> None:
    """Count one validator that raised. Never raises itself."""
    _, errors = _counters()
    if errors is None:
        return
    try:
        errors.add(1, {"functionality": name, **_tenant_attributes()})
    except Exception:  # noqa: BLE001  # pragma: no cover — must never propagate
        logger.debug("telemetry: failed to record validator error", exc_info=True)
```

Leave the existing `_NoOpSpan`, `_NOOP_SPAN`, and `start_span` definitions below unchanged.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py -v`
Expected: PASS (new `TestTelemetryMetrics` tests and the existing span tests).

- [ ] **Step 5: Commit**

```bash
git add src/aegis/telemetry.py tests/unit/test_telemetry.py
git commit -m "feat: add usage counters and version helper to telemetry"
```

---

## Task 2: Wire `Guard._run_one`

**Files:**
- Modify: `src/aegis/guard.py` (import line ~10; `_run_one`, lines 95-120)
- Test: `tests/unit/test_telemetry.py`

- [ ] **Step 1: Write the failing end-to-end tests**

Append to `TestTelemetryMetrics` in `tests/unit/test_telemetry.py`:

```python
    @pytest.mark.asyncio
    async def test_guard_records_pass_and_block(self, reader):
        from aegis import Guard
        from aegis.validators import BaseValidator, FailedResult, PassedResult

        class AlwaysPassM(BaseValidator):
            async def validate(self, view, metadata=None):
                return PassedResult()

        class AlwaysBlockM(BaseValidator):
            async def validate(self, view, metadata=None):
                return FailedResult(error_message="no", error_code="X")

        await Guard("g").use(AlwaysPassM()).validate(value="hi")
        await Guard("g").use(AlwaysBlockM()).validate(value="hi")

        points = _requests_points(reader)
        assert any(
            p.attributes.get("functionality") == "AlwaysPassM"
            and p.attributes.get("outcome") == "pass"
            for p in points
        )
        assert any(
            p.attributes.get("functionality") == "AlwaysBlockM"
            and p.attributes.get("outcome") == "block"
            for p in points
        )

    @pytest.mark.asyncio
    async def test_guard_records_error_and_reraises(self, reader):
        from aegis import Guard
        from aegis.validators import BaseValidator

        class Boom(BaseValidator):
            async def validate(self, view, metadata=None):
                raise ValueError("boom")

        with pytest.raises(ValueError):
            await Guard("g").use(Boom()).validate(value="hi")

        points = _requests_points(reader, "sap.aegis.validator.errors")
        assert any(p.attributes.get("functionality") == "Boom" for p in points)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestTelemetryMetrics::test_guard_records_pass_and_block tests/unit/test_telemetry.py::TestTelemetryMetrics::test_guard_records_error_and_reraises -v`
Expected: FAIL — the pass/block assertions find no points; the error test finds no `errors` point (the guard doesn't record yet).

- [ ] **Step 3: Add the import**

In `src/aegis/guard.py`, change the telemetry import (currently line 10):

```python
from aegis.telemetry import record_validator_error, record_validator_run, start_span
```

- [ ] **Step 4: Record in `_run_one`**

Replace the body of `_run_one` (lines 95-120) with:

```python
    async def _run_one(
        self,
        config: ValidatorConfig,
        view: ContentView,
        metadata: GuardMetadata | None,
    ) -> ValidationResult:
        validator_name = config.validator.name

        with start_span(
            f"validator.{validator_name}",
            attributes={"validator.name": validator_name},
        ) as span:
            try:
                result = await self._invoke_validator(config.validator, view, metadata)
            except Exception:
                record_validator_error(validator_name)
                raise
            result = replace(result, validator_name=validator_name)

            is_fail = isinstance(result, FailedResult)
            span.set_attribute("validator.result_type", "fail" if is_fail else "pass")
            record_validator_run(validator_name, "block" if is_fail else "pass")

            if is_fail:
                span.set_attribute(
                    "guard.on_fail_action",
                    config.on_fail.value if isinstance(config.on_fail, OnFailAction) else "custom",
                )
                await self._handle_fail(config, result, view, metadata)

            return result
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/aegis/guard.py tests/unit/test_telemetry.py
git commit -m "feat: record usage counters in Guard loop"
```

---

## Task 3: Wire `MutationGuard._run_all`

**Files:**
- Modify: `src/aegis/mutation_guard.py` (import line ~9; `_run_all`, lines 82-129)
- Test: `tests/unit/test_telemetry.py`

- [ ] **Step 1: Write the failing end-to-end test**

Append to `TestTelemetryMetrics` in `tests/unit/test_telemetry.py`:

```python
    @pytest.mark.asyncio
    async def test_mutation_guard_records_mutate(self, reader):
        from aegis import MutationGuard
        from aegis.validators import BaseMutationValidator, FailedResult, PassedResult

        class Redactor(BaseMutationValidator):
            async def validate(self, view, metadata=None):
                return FailedResult(error_message="redact", error_code="R")

            async def mutate(self, view, metadata=None, validation_failure=None):
                from aegis.validators import ItemEdit

                return [ItemEdit(id=view.items[0].id, value="[redacted]")]

        await MutationGuard("m").use(Redactor()).validate(value="secret")

        points = _requests_points(reader)
        assert any(
            p.attributes.get("functionality") == "Redactor"
            and p.attributes.get("outcome") == "mutate"
            for p in points
        )
```

Note: confirm `ItemEdit`, `BaseMutationValidator`, `FailedResult`, and `PassedResult` are exported from `aegis.validators` (they are re-exported there alongside `BaseValidator`). If any import fails, import it from `aegis.validators.base` instead.

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestTelemetryMetrics::test_mutation_guard_records_mutate -v`
Expected: FAIL — no `requests` point with `outcome == "mutate"`.

- [ ] **Step 3: Add the import**

In `src/aegis/mutation_guard.py`, change the telemetry import (currently line 9):

```python
from aegis.telemetry import record_validator_error, record_validator_run, start_span
```

- [ ] **Step 4: Record in `_run_all`**

Replace the `for validator in self._validators:` block inside `_run_all` (lines 91-127) with:

```python
        for validator in self._validators:
            with start_span(
                f"mutation_validator.{validator.name}",
                attributes={"validator.name": validator.name},
            ) as span:
                try:
                    result = await self._invoke_validate(validator, current, metadata)
                except Exception:
                    record_validator_error(validator.name)
                    raise
                result = replace(result, validator_name=validator.name)
                results.append(result)

                if isinstance(result, FailedResult):
                    span.set_attribute("validator.result_type", "fail")
                    logger.info(
                        "Issue detected: %s (validator=%s, guard=%s)",
                        result.error_message,
                        validator.name,
                        self._name,
                    )
                    try:
                        new_edits = await self._invoke_mutate(validator, current, metadata, result)
                    except Exception:
                        record_validator_error(validator.name)
                        raise
                    # Here we do a quick check to determine if mutation has happened.
                    # Non-empty new_edits implies that mutation has taken place
                    span.set_attribute("mutated", bool(new_edits))
                    record_validator_run(validator.name, "mutate" if new_edits else "block")
                    current = current.rebuild(new_edits)
                    edits.extend(new_edits)
                    logger.info(
                        "Mutation applied (validator=%s, guard=%s, edits=%d)",
                        validator.name,
                        self._name,
                        len(new_edits),
                    )
                else:
                    span.set_attribute("validator.result_type", "pass")
                    logger.debug(
                        "Validation passed (validator=%s, guard=%s)",
                        validator.name,
                        self._name,
                    )
                    span.set_attribute("mutated", False)
                    record_validator_run(validator.name, "pass")

        return results, edits, current
```

- [ ] **Step 5: Run the full suite to verify it passes**

Run: `uv run --extra dev --extra telemetry pytest -q`
Expected: PASS (whole suite green, no regressions).

- [ ] **Step 6: Commit**

```bash
git add src/aegis/mutation_guard.py tests/unit/test_telemetry.py
git commit -m "feat: record usage counters in MutationGuard loop"
```

---

## Self-review notes (for the implementer)

- **Spec coverage:** `get_meter`/disable switch/version fix → Task 1; guard pass/block + error → Task 2; mutation `outcome="mutate"` → Task 3; "never raises / no-op without provider" → Task 1 `test_record_never_raises_even_with_no_provider`; "never emit content" → upheld by construction (only `functionality`/`outcome`/`tenant_id` are ever added). Dashboard/OSPO/retention are out of scope per the spec and have no task.
- **`tenant_id`:** verified against `SAP/cloud-sdk-python` — `from sap_cloud_sdk.core.telemetry import get_tenant_id`, a `ContextVar` lookup returning `""` when unset (set by the app via `set_tenant_id()`). `_tenant_attributes` swallows `ImportError` (SDK absent) and omits the attribute; the empty-string case is handled by the `if tenant_id` guard.
- **No new dependency:** do not touch `pyproject.toml`; `opentelemetry-api` is already core and the SDK comes from the existing `telemetry` extra (test-only).
