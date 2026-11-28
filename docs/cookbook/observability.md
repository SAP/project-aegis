# Observability

Patterns for monitoring guard activity: the built-in usage metrics Aegis emits, plus
app-level patterns for observing violations without blocking requests.

---

## Usage metrics (OpenTelemetry)

Aegis records two [OpenTelemetry](https://opentelemetry.io/) counters for every validator
run, so you can see which validators run, how often, and with what outcome.

| Metric | Incremented when |
| --- | --- |
| `sap.aegis.capability.requests` | A validator runs to completion (carries `sap.aegis.outcome`) |
| `sap.aegis.capability.errors` | A validator raises an exception |

Per-call attributes:

| Attribute | Values |
| --- | --- |
| `sap.aegis.functionality` | The validator name, e.g. `LengthValidator` |
| `sap.aegis.outcome` | `pass` · `block` · `mutate` (requests counter only) |
| `sap.aegis.source` | `engine` (run via a `Guard`/`MutationGuard`) · `user-facing` (called directly) |
| `sap.aegis.category` | `prompt_injection` · `jailbreak` · `pii` · `secrets` · `toxicity` · `other` |
| `sap.aegis.capability` | `validator` |
| `sap.aegis.deprecated` | `true` / `false` |
| `sap.tenancy.tenant_id` | Present when the host set a tenant (see below); empty otherwise |

!!! warning "What is never collected"
    Telemetry carries only the aggregate attributes above. The guarded input, matched text,
    redacted output, `GuardMetadata` values, and exception messages are **never** emitted.
    Telemetry can never change a validator's verdict, raise, or block a call — a recording
    failure is swallowed and logged at `DEBUG`.

### Aegis never chooses a destination

Aegis records onto whichever OpenTelemetry `MeterProvider` your process has already
installed, and declares no OTel SDK or exporter dependency of its own. It follows from this:

- **A host that runs OpenTelemetry** gets Aegis metrics in its own backend for free — they
  travel wherever the host's telemetry goes, inheriting the host's resource attributes
  (`service.name`, `deployment.environment.name`, `cloud.region`, …) with no setup.
- **A host with no provider configured** sees Aegis telemetry simply switched off (a no-op).

!!! note "On SAP Managed Runtime"
    SAP-hosted agents already run an OpenTelemetry stack, so Aegis metrics flow to the
    platform backend with **zero configuration**, sitting alongside the Cloud SDK's own
    `sap.cloud_sdk.capability.*` metrics under the same conventions. The tenant set via the
    Cloud SDK (`set_tenant_id`, or the IAS telemetry middleware) is inherited automatically
    as `sap.tenancy.tenant_id`.

### Built-in validators are instrumented automatically

Every built-in validator emits these metrics when run through a `Guard` or `MutationGuard` —
no code needed. A **custom** validator opts in by decorating its `validate` (and, for a
mutation validator, `mutate`):

```python
from aegis.telemetry import Capability, Category, record_metrics


class MyValidator(BaseValidator):
    @record_metrics(Capability.VALIDATOR, "MyValidator", Category.PII)
    async def validate(self, view, metadata=None):
        ...
```

For a mutation validator's `mutate`, pass `outcome_of=mutate_outcome` so the outcome is
reported as `mutate`:

```python
from aegis.telemetry import Capability, Category, mutate_outcome, record_metrics

    @record_metrics(Capability.VALIDATOR, "MyValidator", Category.OTHER, outcome_of=mutate_outcome)
    async def mutate(self, view, metadata=None, validation_failure=None):
        ...
```

### Turning it off

Set `AEGIS_OTEL_DISABLED=true` to disable Aegis metrics entirely (independent of any host
telemetry switch). This is evaluated at import time.

### Trying it locally

Aegis emits nothing until a provider is installed, so install one with a console exporter and
run a guard:

```python
import asyncio

from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import ConsoleMetricExporter, PeriodicExportingMetricReader

# A real agent/platform installs this for you; here we point it at the console.
metrics.set_meter_provider(
    MeterProvider(metric_readers=[PeriodicExportingMetricReader(ConsoleMetricExporter())])
)

from aegis import Guard
from aegis.validators.detection import LengthValidator


async def main() -> None:
    await Guard("demo").use(LengthValidator(max_length=5)).validate(value="ok")

asyncio.run(main())
metrics.get_meter_provider().force_flush()  # console reader prints on flush
```

The console exporter ships with `opentelemetry-sdk` — install Aegis with the `telemetry`
extra (`pip install "<PYPI_PACKAGE_NAME>[telemetry]"`) to pull it in for local development.
To send to a real backend instead, swap `ConsoleMetricExporter` for an OTLP exporter pointed
at your `OTEL_EXPORTER_OTLP_ENDPOINT`.

!!! note "Spans"
    Aegis also emits OpenTelemetry **spans** around guard and validator runs (via the same
    host-provided provider). These are a separate, host-facing signal from the usage counters
    above and likewise require no configuration beyond a tracer provider.

---

## Soft Guardrails — Observe Without Blocking

During rollout or for non-critical checks, observe violations without interrupting the flow.
Useful for building a violation baseline before deciding to enforce.

```python
# Option A: LOG action — emits a warning, never raises
# PIIDetector here is a custom validator you write; Aegis also ships built-in ones
guard = Guard("soft").use(PIIDetector(), on_fail=OnFailAction.LOG)

result = await guard.validate(value=user_message)
# Always continues — failures are logged but execution proceeds
if result.has_failures:
    for f in result.failures:
        metrics.increment("pii_detected", tags={"validator": f.validator_name})
```

```python
# Option B: custom callable for structured audit logging
async def record_violation(result, validated_value, metadata):
    logger.warning(
        "Guard violation",
        extra={
            "error_code": result.error_code,
            "error_message": result.error_message,
            "details": result.details,
        },
    )
    await audit_log.record(result)
    # Do NOT raise here — observe-only
    # Add a raise to promote this to a hard block when ready to enforce

guard = Guard("audit").use(
    ContentFilter(blocked_topics=["fraud"]),
    on_fail=record_violation,
)
```

The custom callable can be promoted to a hard block at any point by adding a `raise` —
no other code changes needed.

---

## Log Output Mutations

`out.was_mutated` tells you whether any validator changed the content, and `out.output`
carries the final result — a `str` when you passed a `str`, otherwise a `ContentView`
(call `out.output.render()` for the text). Per-validator outcomes (pass and fail) are in
`out.results`; the failures that triggered a fix are `out.failures`.

```python
out = await output_guard.validate(raw_response)   # str in → out.output is a str

if out.was_mutated:
    logger.info(
        "Output sanitized",
        extra={
            "triggered_by": [f.validator_name for f in out.failures],
            "output": out.output,
        },
    )
    metrics.increment("output_mutations")
```

---

## Inspect All Results, Not Just Failures

`guard_result.results` contains every validator's outcome — passes included. Useful for
confirming that a validator ran even when it didn't fire.

```python
guard_result = await guard.validate(value=query)

for r in guard_result.results:
    logger.debug(
        "Validator result",
        extra={
            "validator": r.validator_name,
            "passed": not isinstance(r, FailedResult),
        },
    )
```
