# Aegis Usage Telemetry — Implementation Plan (Cloud SDK port)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Port SAP Cloud SDK's telemetry pattern (`@record_metrics` + recording helpers) into Aegis so SAP can centrally track validator usage, copying the code rather than depending on `sap-cloud-sdk`.

**Architecture:** Convert `src/aegis/telemetry.py` into a package `src/aegis/telemetry/` holding a faithful copy of Cloud SDK's `constants.py` / `telemetry.py` / `metrics_decorator.py`, plus a small `_meter.py` that replaces Cloud SDK's heavy `_provider.py` by recording onto the agent's already-installed global `MeterProvider`. The existing span tracing (`start_span`) is preserved. Built-in validators are decorated method-by-method, exactly as Cloud SDK decorates its operations.

**Tech Stack:** Python 3.13, `opentelemetry-api` (core dep, already present), pytest (`asyncio_mode = auto`), `uv`.

**Source of truth for the port:** `SAP/cloud-sdk-python`, `src/sap_cloud_sdk/core/telemetry/{constants,telemetry,metrics_decorator,_provider}.py` (commit referenced in the ADR). Each ported file carries a header naming its origin.

**Test runner for every step:** `uv run --extra dev --extra telemetry pytest ...`
(The `telemetry` extra provides `opentelemetry-sdk`, needed by the in-memory metric reader.)

---

## No dependency on Cloud SDK

- `_provider.py` is **not** ported — it imports `opentelemetry.exporter.otlp.*` and `opentelemetry.sdk.*`, which would force Aegis to depend on the full OTel SDK and exporters. `_meter.py` replaces it by reading the agent's global meter.
- `tenant_id` is a **soft import** of `sap_cloud_sdk.core.telemetry.get_tenant_id`, wrapped in `try/except`. Present → inherit; absent → `""`. No dependency is declared.
- Do **not** add anything to `pyproject.toml`.

## File structure

| File | Change | Responsibility |
| --- | --- | --- |
| `src/aegis/telemetry/__init__.py` | Create | Public API: re-export `start_span`, `record_metrics`, `Capability`, `Category`. |
| `src/aegis/telemetry/_tracing.py` | Create (move) | The existing `start_span` / `_NoOpSpan` code, with the version read dynamically. |
| `src/aegis/telemetry/constants.py` | Create (port) | Counter names + attribute keys (`sap.aegis.*`) + `Capability`/`Category`/`Outcome` enums. |
| `src/aegis/telemetry/_meter.py` | Create (replaces `_provider.py`) | `get_meter()` from the agent's global provider; `AEGIS_OTEL_DISABLED` kill switch; dynamic version. |
| `src/aegis/telemetry/telemetry.py` | Create (port) | `record_request_metric`, `record_error_metric`, `default_attributes`, `_initialize_metrics`, tenant soft-import. |
| `src/aegis/telemetry/metrics_decorator.py` | Create (port) | `record_metrics(...)` with async + sync wrappers, `_detect_source`, outcome resolution. |
| `src/aegis/telemetry.py` | Delete | Replaced by the package. |
| `src/aegis/guard.py` | Modify | `Guard.use` tags `_telemetry_source="engine"`. |
| `src/aegis/mutation_guard.py` | Modify | `MutationGuard.use` tags `_telemetry_source="engine"`. |
| `src/aegis/validators/**` | Modify (9 files) | `@record_metrics(...)` on each built-in `validate` / `mutate`. |
| `tests/unit/test_telemetry.py` | Modify | Unit + end-to-end metric tests. |

**Fixed conventions (match across tasks):**
- Counter names: `sap.aegis.capability.requests`, `sap.aegis.capability.errors`.
- Attribute keys: `sap.aegis.capability`, `sap.aegis.functionality`, `sap.aegis.source`, `sap.aegis.category`, `sap.aegis.outcome`, `sap.aegis.deprecated`, `sap.tenancy.tenant_id`.
- Enum values: `Capability.VALIDATOR = "validator"`, `Capability.ENGINE = "engine"`; `Category` in {`prompt_injection`,`jailbreak`,`pii`,`secrets`,`toxicity`,`other`}; `Outcome` in {`pass`,`block`,`mutate`}.
- Decorator signature: `record_metrics(capability, functionality, category, deprecated=False, *, outcome_of=validate_outcome)`.

---

## Task 1: Telemetry package skeleton (constants, meter, tracing move)

**Files:**
- Create: `src/aegis/telemetry/__init__.py`, `src/aegis/telemetry/_tracing.py`, `src/aegis/telemetry/constants.py`, `src/aegis/telemetry/_meter.py`
- Delete: `src/aegis/telemetry.py`
- Test: `tests/unit/test_telemetry.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/unit/test_telemetry.py`:

```python
class TestMeter:
    def test_get_meter_none_when_disabled(self, monkeypatch):
        monkeypatch.setenv("AEGIS_OTEL_DISABLED", "true")
        import aegis.telemetry._meter as m

        m._meter = None  # reset cache
        assert m.get_meter() is None

    def test_start_span_still_importable(self):
        from aegis.telemetry import start_span  # re-exported from the package

        with start_span("x"):
            pass
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestMeter -v`
Expected: FAIL — `aegis.telemetry._meter` does not exist yet.

- [ ] **Step 3: Create `constants.py`**

```python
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
```

- [ ] **Step 4: Create `_meter.py` (replaces Cloud SDK `_provider.py`)**

```python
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
```

- [ ] **Step 5: Create `_tracing.py`**

Move the full current contents of `src/aegis/telemetry.py` here unchanged, except the hardcoded version. Replace:

```python
    _tracer = trace.get_tracer("aegis", "0.2.0")
```
with:
```python
    from aegis.telemetry._meter import _aegis_version

    _tracer = trace.get_tracer("aegis", _aegis_version())
```

- [ ] **Step 6: Create `__init__.py`**

```python
"""Telemetry for Aegis: span tracing (existing) + usage metrics (Cloud SDK port)."""

from aegis.telemetry._tracing import start_span
from aegis.telemetry.constants import Capability, Category, Outcome
from aegis.telemetry.metrics_decorator import record_metrics

__all__ = ["start_span", "record_metrics", "Capability", "Category", "Outcome"]
```

Note: `metrics_decorator` is created in Task 3. Until then, temporarily omit the `record_metrics` import and `__all__` entry, or create `metrics_decorator.py` as a stub `def record_metrics(*a, **k): ...`. The clean path is to do Tasks 1-3 before running the full suite.

- [ ] **Step 7: Delete the old module**

```bash
git rm src/aegis/telemetry.py
```

- [ ] **Step 8: Run to verify the skeleton tests pass**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestMeter -v`
Expected: PASS. (The existing `TestTelemetrySpans` also still pass via the re-export.)

- [ ] **Step 9: Commit**

```bash
git add src/aegis/telemetry tests/unit/test_telemetry.py
git commit -m "feat: telemetry package skeleton ported from Cloud SDK (constants, meter, tracing)"
```

---

## Task 2: Port the recording helpers (`telemetry.py`)

**Files:**
- Create: `src/aegis/telemetry/telemetry.py`
- Test: `tests/unit/test_telemetry.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/unit/test_telemetry.py` (reuse `_requests_points` helper — define it once near the top of the file):

```python
def _requests_points(reader, name="sap.aegis.capability.requests"):
    data = reader.get_metrics_data()
    points = []
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                if metric.name == name:
                    points.extend(metric.data.data_points)
    return points


@pytest.fixture
def reader():
    pytest.importorskip("opentelemetry.sdk.metrics")
    from opentelemetry import metrics
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    import aegis.telemetry._meter as meter_mod
    import aegis.telemetry.telemetry as tel

    r = InMemoryMetricReader()
    metrics.set_meter_provider(MeterProvider(metric_readers=[r]))  # first-call-wins
    meter_mod._meter = None
    tel._request_counter = tel._error_counter = None
    return r


class TestRecording:
    def test_request_records_attributes(self, reader):
        from aegis.telemetry.constants import Capability, Category, Outcome
        from aegis.telemetry.telemetry import record_request_metric

        record_request_metric(Capability.VALIDATOR, "engine", "URec", Category.PII, Outcome.BLOCK)

        pts = _requests_points(reader)
        match = [p for p in pts if p.attributes.get("sap.aegis.functionality") == "URec"]
        assert match
        a = match[0].attributes
        assert a["sap.aegis.capability"] == "validator"
        assert a["sap.aegis.category"] == "pii"
        assert a["sap.aegis.outcome"] == "block"
        assert a["sap.aegis.source"] == "engine"

    def test_error_records_without_outcome(self, reader):
        from aegis.telemetry.constants import Capability, Category
        from aegis.telemetry.telemetry import record_error_metric

        record_error_metric(Capability.VALIDATOR, None, "UErr", Category.OTHER)

        pts = _requests_points(reader, "sap.aegis.capability.errors")
        match = [p for p in pts if p.attributes.get("sap.aegis.functionality") == "UErr"]
        assert match
        assert "sap.aegis.outcome" not in match[0].attributes
        assert match[0].attributes["sap.aegis.source"] == "user-facing"  # None -> user-facing

    def test_recording_never_raises(self):
        from aegis.telemetry.constants import Capability, Category, Outcome
        from aegis.telemetry.telemetry import record_error_metric, record_request_metric

        assert record_request_metric(Capability.VALIDATOR, None, "X", Category.OTHER, Outcome.PASS) is None
        assert record_error_metric(Capability.VALIDATOR, None, "X", Category.OTHER) is None
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestRecording -v`
Expected: FAIL — `aegis.telemetry.telemetry` has no `record_request_metric`.

- [ ] **Step 3: Create `telemetry.py`**

```python
"""Record telemetry metrics for Aegis operations.

Ported from SAP Cloud SDK for Python (Apache-2.0),
src/sap_cloud_sdk/core/telemetry/telemetry.py. Differences: tenant is a soft
import of Cloud SDK's get_tenant_id (no hard dependency), and category/outcome
attributes are added (see the ADR's deliberate deviations).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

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
    source: Optional[str],
    functionality: str,
    category: str,
    outcome: Optional[str] = None,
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
    source: Optional[str],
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
    source: Optional[str],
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
```

- [ ] **Step 4: Run to verify it passes**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestRecording -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/aegis/telemetry/telemetry.py tests/unit/test_telemetry.py
git commit -m "feat: port Cloud SDK metric recording helpers into aegis.telemetry"
```

---

## Task 3: Port the decorator (`metrics_decorator.py`)

**Files:**
- Create: `src/aegis/telemetry/metrics_decorator.py`
- Modify: `src/aegis/telemetry/__init__.py` (enable the real `record_metrics` import if stubbed in Task 1)
- Test: `tests/unit/test_telemetry.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/unit/test_telemetry.py`:

```python
class TestDecorator:
    @pytest.mark.asyncio
    async def test_async_validate_records_outcome_and_source(self, reader):
        from aegis.telemetry import Capability, Category, record_metrics
        from aegis.validators import BaseValidator, FailedResult

        class Blocker(BaseValidator):
            _telemetry_source = "engine"

            @record_metrics(Capability.VALIDATOR, "Blocker", Category.PII)
            async def validate(self, view, metadata=None):
                return FailedResult(error_message="no", error_code="X")

        await Blocker().validate(None)

        pts = _requests_points(reader)
        m = [p for p in pts if p.attributes.get("sap.aegis.functionality") == "Blocker"]
        assert m and m[0].attributes["sap.aegis.outcome"] == "block"
        assert m[0].attributes["sap.aegis.source"] == "engine"

    @pytest.mark.asyncio
    async def test_async_error_records_and_reraises(self, reader):
        from aegis.telemetry import Capability, Category, record_metrics

        class Boom:
            @record_metrics(Capability.VALIDATOR, "Boom", Category.OTHER)
            async def validate(self, view, metadata=None):
                raise ValueError("boom")

        with pytest.raises(ValueError):
            await Boom().validate(None)

        pts = _requests_points(reader, "sap.aegis.capability.errors")
        assert any(p.attributes.get("sap.aegis.functionality") == "Boom" for p in pts)

    def test_disabled_returns_function_unchanged(self, monkeypatch):
        monkeypatch.setenv("AEGIS_OTEL_DISABLED", "true")
        import aegis.telemetry._meter as meter_mod

        meter_mod._meter = None
        from aegis.telemetry import Capability, Category, record_metrics

        async def f(self):
            return 1

        wrapped = record_metrics(Capability.VALIDATOR, "f", Category.OTHER)(f)
        assert wrapped is f  # no wrapping when disabled
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestDecorator -v`
Expected: FAIL — `record_metrics` missing or a stub.

- [ ] **Step 3: Create `metrics_decorator.py`**

```python
"""Metrics decorator for Aegis validators.

Ported from SAP Cloud SDK for Python (Apache-2.0),
src/sap_cloud_sdk/core/telemetry/metrics_decorator.py. Differences: an async
wrapper is added (all validators are async) and an outcome attribute is recorded
(see the ADR's deliberate deviations).
"""

from __future__ import annotations

import inspect
from functools import wraps
from typing import Any, Callable, Optional

from aegis.telemetry._meter import get_meter
from aegis.telemetry.constants import Outcome
from aegis.telemetry.telemetry import record_error_metric, record_request_metric


def _detect_source(args: tuple, kwargs: dict) -> Optional[str]:
    source: Optional[str] = None
    if args:
        source = getattr(args[0], "_telemetry_source", None)
    if source is None:
        source_kwarg = kwargs.get("_telemetry_source")
        if isinstance(source_kwarg, str):
            source = source_kwarg
    return source


def validate_outcome(result: Any) -> str:
    """Outcome for a validate() return: FailedResult -> block, else pass."""
    from aegis.validators.base import FailedResult

    return Outcome.BLOCK if isinstance(result, FailedResult) else Outcome.PASS


def mutate_outcome(result: Any) -> str:
    """Outcome for a mutate() return: non-empty edits -> mutate, else block."""
    return Outcome.MUTATE if result else Outcome.BLOCK


def record_metrics(
    capability: str,
    functionality: str,
    category: str,
    deprecated: bool = False,
    *,
    outcome_of: Callable[[Any], str] = validate_outcome,
) -> Callable[[Callable], Callable]:
    """Decorate a validator method to record request/error metrics.

    Returns the function unchanged when telemetry is disabled (checked once, at
    decoration time) — matching Cloud SDK's behaviour.
    """

    def decorator(func: Callable) -> Callable:
        if get_meter() is None:
            return func

        if inspect.iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                source = _detect_source(args, kwargs)
                try:
                    result = await func(*args, **kwargs)
                except Exception:
                    record_error_metric(capability, source, functionality, category, deprecated)
                    raise
                record_request_metric(
                    capability, source, functionality, category, outcome_of(result), deprecated
                )
                return result

            return async_wrapper

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            source = _detect_source(args, kwargs)
            try:
                result = func(*args, **kwargs)
            except Exception:
                record_error_metric(capability, source, functionality, category, deprecated)
                raise
            record_request_metric(
                capability, source, functionality, category, outcome_of(result), deprecated
            )
            return result

        return wrapper

    return decorator
```

- [ ] **Step 4: Ensure `__init__.py` exports the real decorator**

Confirm `src/aegis/telemetry/__init__.py` matches Task 1 Step 6 (real `record_metrics` import, no stub).

- [ ] **Step 5: Run to verify it passes**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestDecorator -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/aegis/telemetry tests/unit/test_telemetry.py
git commit -m "feat: port Cloud SDK record_metrics decorator (async + outcome) into aegis"
```

---

## Task 4: Engine tags source `_telemetry_source="engine"`

**Files:**
- Modify: `src/aegis/guard.py` (`Guard.use`, lines 50-61)
- Modify: `src/aegis/mutation_guard.py` (`MutationGuard.use`, lines 41-49)
- Test: `tests/unit/test_telemetry.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/unit/test_telemetry.py`:

```python
class TestSourceTagging:
    def test_guard_use_tags_engine_source(self):
        from aegis import Guard
        from aegis.validators import BaseValidator, PassedResult

        class V(BaseValidator):
            async def validate(self, view, metadata=None):
                return PassedResult()

        v = V()
        Guard("g").use(v)
        assert v._telemetry_source == "engine"

    def test_mutation_guard_use_tags_engine_source(self):
        from aegis import MutationGuard
        from aegis.validators import BaseMutationValidator, PassedResult

        class M(BaseMutationValidator):
            async def validate(self, view, metadata=None):
                return PassedResult()

            async def mutate(self, view, metadata=None, validation_failure=None):
                return []

        m = M()
        MutationGuard("g").use(m)
        assert m._telemetry_source == "engine"
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestSourceTagging -v`
Expected: FAIL — `_telemetry_source` not set.

- [ ] **Step 3: Tag in `Guard.use`**

In `src/aegis/guard.py`, inside `use`, after the `isinstance` check and before `self._validators.append(...)`, add:

```python
        # Mark engine-invoked so the telemetry decorator records source="engine".
        try:
            validator._telemetry_source = "engine"  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — never block registration over telemetry
            pass
```

- [ ] **Step 4: Tag in `MutationGuard.use`**

In `src/aegis/mutation_guard.py`, inside `use`, after the `isinstance` check and before `self._validators.append(validator)`, add the identical block as in Step 3.

- [ ] **Step 5: Run to verify it passes**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestSourceTagging -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/aegis/guard.py src/aegis/mutation_guard.py tests/unit/test_telemetry.py
git commit -m "feat: engine tags validators with _telemetry_source for telemetry"
```

---

## Task 5: Decorate the built-in validators

**Files (one `@record_metrics` import + decorator per file):**
- Modify: `src/aegis/validators/detection/content_filter.py` — `ContentFilter.validate`, `Category.TOXICITY`
- Modify: `src/aegis/validators/detection/formula_injection_detector.py` — `FormulaInjectionDetector.validate`, `Category.OTHER`
- Modify: `src/aegis/validators/detection/length_validator.py` — `LengthValidator.validate`, `Category.OTHER`
- Modify: `src/aegis/validators/detection/prompt_leakage_check.py` — `PromptLeakageCheck.validate`, `Category.PROMPT_INJECTION`
- Modify: `src/aegis/validators/detection/size_validator.py` — `SizeValidator.validate`, `Category.OTHER`
- Modify: `src/aegis/validators/detection/sql_injection_detector.py` — `SqlInjectionDetector.validate`, `Category.OTHER`
- Modify: `src/aegis/validators/detection/xss_detector.py` — `XssDetector.validate`, `Category.OTHER`
- Modify: `src/aegis/validators/detection/xxe_detector.py` — `XxeDetector.validate`, `Category.OTHER`
- Modify: `src/aegis/validators/mutation/html_sanitizer/_sanitizer.py` — `HtmlSanitizer.validate` (`Category.OTHER`) **and** `HtmlSanitizer.mutate` (`Category.OTHER`, `outcome_of=mutate_outcome`)
- Test: `tests/unit/test_telemetry.py`

> Category labels are a judgment call and change nothing but a dashboard grouping. `PromptLeakageCheck → prompt_injection` is the only one feeding the attack-signal view; the rest default to `other`. Adjust freely at the decoration site.

- [ ] **Step 1: Write the failing end-to-end test**

Append to `tests/unit/test_telemetry.py`:

```python
class TestBuiltinsInstrumented:
    @pytest.mark.asyncio
    async def test_length_validator_records_through_guard(self, reader):
        from aegis import Guard
        from aegis.validators import LengthValidator

        await Guard("g").use(LengthValidator(max_length=5)).validate(value="ok")

        pts = _requests_points(reader)
        m = [p for p in pts if p.attributes.get("sap.aegis.functionality") == "LengthValidator"]
        assert m
        assert m[0].attributes["sap.aegis.source"] == "engine"
        assert m[0].attributes["sap.aegis.capability"] == "validator"
        assert m[0].attributes["sap.aegis.outcome"] in {"pass", "block"}

    @pytest.mark.asyncio
    async def test_html_sanitizer_records_mutate(self, reader):
        from aegis import MutationGuard
        from aegis.validators import HtmlSanitizer

        await MutationGuard("m").use(HtmlSanitizer()).validate(value="<script>x</script>hi")

        pts = _requests_points(reader)
        outcomes = {
            p.attributes.get("sap.aegis.outcome")
            for p in pts
            if p.attributes.get("sap.aegis.functionality") == "HtmlSanitizer"
        }
        assert "mutate" in outcomes
```

Note: confirm the `LengthValidator(max_length=...)` and `HtmlSanitizer()` constructors against their modules; adjust the construction if the real signatures differ. Confirm `LengthValidator`/`HtmlSanitizer` are exported from `aegis.validators`.

- [ ] **Step 2: Run to verify it fails**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py::TestBuiltinsInstrumented -v`
Expected: FAIL — no points for `LengthValidator` / no `mutate` outcome.

- [ ] **Step 3: Decorate each detection validator**

For each detection file, add the import and decorate `validate`. Example for `length_validator.py` — add near the top:

```python
from aegis.telemetry import Capability, Category, record_metrics
```
and decorate the method:
```python
    @record_metrics(Capability.VALIDATOR, "LengthValidator", Category.OTHER)
    async def validate(self, view, metadata=None):
        ...  # unchanged body
```
Repeat for the other seven detection validators using the class name as `functionality` and the category from the Files list above. Match each file's existing `validate` signature exactly (do not change parameter names/annotations).

- [ ] **Step 4: Decorate `HtmlSanitizer` (validate + mutate)**

In `src/aegis/validators/mutation/html_sanitizer/_sanitizer.py` add:
```python
from aegis.telemetry import Capability, Category, record_metrics
from aegis.telemetry.metrics_decorator import mutate_outcome
```
Decorate both methods:
```python
    @record_metrics(Capability.VALIDATOR, "HtmlSanitizer", Category.OTHER)
    async def validate(self, view, metadata=None):
        ...  # unchanged

    @record_metrics(Capability.VALIDATOR, "HtmlSanitizer", Category.OTHER, outcome_of=mutate_outcome)
    async def mutate(self, view, metadata=None, validation_failure=None):
        ...  # unchanged
```

- [ ] **Step 5: Run the targeted test, then the full suite**

Run: `uv run --extra dev --extra telemetry pytest tests/unit/test_telemetry.py -v`
Then: `uv run --extra dev --extra telemetry pytest -q`
Expected: PASS, whole suite green.

- [ ] **Step 6: Commit**

```bash
git add src/aegis/validators tests/unit/test_telemetry.py
git commit -m "feat: instrument built-in validators with usage metrics"
```

---

## Self-review notes (for the implementer)

- **Faithful to Cloud SDK:** `constants.py` / `telemetry.py` / `metrics_decorator.py` mirror the SDK's structure and function names; each carries an origin header (Apache-2.0, same licence as Aegis). Record `REUSE.toml` origin if the repo's licensing policy requires it for ported files.
- **No Cloud SDK dependency:** verified against `SAP/cloud-sdk-python` — tenant via `sap_cloud_sdk.core.telemetry.get_tenant_id` (soft import, `ContextVar`, returns `""` unset). `_provider.py` intentionally not ported (would add OTel SDK + exporter deps).
- **Two-event mutation semantics:** a mutated input records `validate → block` then `mutate → mutate`. Intentional, per method-by-method decoration.
- **Decorator decides at import time:** `AEGIS_OTEL_DISABLED` set before import returns functions unwrapped (matches Cloud SDK). Tests that toggle it reset `aegis.telemetry._meter._meter` and re-decorate.
- **Safety:** record helpers swallow their own errors (debug log); the decorator re-raises the validator's own exception unchanged; no content/metadata values are ever in `default_attributes`.
- **Set-once provider in tests:** `metrics.set_meter_provider` is first-call-wins per process; the `reader` fixture is the only meter-provider setter (span tests set only a tracer provider), so it binds reliably.
