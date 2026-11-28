# Aegis Usage Counters — Design

Date: 2026-11-29 · Owner: @Tony · Repo: SAP/project-aegis

> **Approach update (2026-11-29):** the owner directed that Aegis copy Cloud
> SDK's telemetry implementation (not depend on the `sap-cloud-sdk` package, and
> not use the lighter guard-loop alternative this spec originally proposed). The
> binding design is therefore the **faithful Cloud SDK port** — `@record_metrics`
> decorator + ported `constants.py` / `telemetry.py` / `metrics_decorator.py`,
> with `_provider.py` replaced by a small `_meter.py` and a soft-imported tenant,
> so there is no Cloud SDK dependency. See
> `docs/superpowers/plans/2026-11-29-aegis-usage-telemetry.md` for the
> implementation. The sections below record the grounding research and the
> rejected guard-loop alternative for history.

Supersedes the framing of *ADR: Usage Telemetry Decorator for Project Aegis
Validators.md* only where the ADR's facts were wrong about the codebase (see
below). The ADR's chosen option — port Cloud SDK's telemetry — stands.

## Why the ADR was rescoped

Checked against the current codebase, several ADR assumptions were false:

- **Telemetry already exists.** `src/aegis/telemetry.py` ships today (OTel
  traces via `start_span`) and is wired into `guard.py` and
  `mutation_guard.py`. A new `aegis.telemetry` *subpackage* would collide with
  this module's import path.
- **OTel is already a core dependency.** `pyproject.toml` has
  `opentelemetry-api>=1.20.0` as a hard dep (`opentelemetry-sdk` as the
  `telemetry` extra). The ADR's "Aegis declares no OTel dependency" is already
  untrue, and the `ImportError` guard around `get_meter` guards an impossible
  case.
- **The validator contract differs.** The contract is
  `async validate(self, view: ContentView, metadata: GuardMetadata | None = None)`
  (`validators/base.py`), not the ADR's `def validate(self, value: str, ...)`.
  Every validator is async, so the ADR's sync decorator branch is dead code and
  the async wrapper is the only case.
- **Invented machinery.** No `pii_regex` validator, `_telemetry_source`,
  `category`/`source`/`outcome` concepts exist. All of it would be net-new, not
  "ported as is".

## Goal

Add a usage-metrics signal (OTel delta counters) so SAP can centrally track
which validators run and with what outcome across SAP-hosted agents. The
existing span tracing stays as the user-facing signal; this is a second,
complementary signal. Aegis never chooses a destination — metrics record onto
whatever `MeterProvider` the agent already installed, so for SAP agents they
land in SAP's backend, and for external users only where they configure (or
nowhere).

## Decisions

- **Record at the guard loop, not per-validator.** `guard._run_one` and
  `mutation_guard`'s equivalent are the single chokepoint every validator funnels
  through; `validator_name` and the pass/fail `result` are already in hand there.
  ~5 lines ×2 sites. No per-validator decorator, no arg-sniffing source
  detection, no dead sync branch. New validators are counted automatically.
- **`category` is derived in the dashboard**, not in the library. SAP knows the
  built-in validators by name; a custom external validator never reaches SAP's
  backend. No contract change, no touching every validator. The attack-signal
  view still works — the dashboard knows which names are injection/jailbreak.
- **Dropped constant/absent attributes.** `source` is always `engine` at the
  loop (constant → noise); `capability` is always `validator`; `deprecated` has
  no validator using it today. All dropped until a real need appears.
- **`tenant_id` kept** (`sap.tenancy.tenant_id`), populated only when
  `sap_cloud_sdk` is importable. Most privacy-sensitive field; carried for
  central SAP per-customer breakdown and covered by the rollout privacy review.
- **No port, no subpackage, no license machinery.** Not copying Cloud SDK
  files, so no `REUSE.toml` additions, license headers, or upstream-sync burden.

## Implementation

### 1. `src/aegis/telemetry.py` (extend, beside `start_span`)

- `get_meter()` → `metrics.get_meter("aegis", version)` or `None` when
  `AEGIS_OTEL_DISABLED=true`. No `ImportError` guard: `opentelemetry-api` always
  imports and is already a no-op when no SDK/provider is configured.
- Two delta counters created lazily: `sap.aegis.validator.requests`,
  `sap.aegis.validator.errors`.
- `record_validator_run(name, outcome)` and `record_validator_error(name)`,
  each wrapped so any telemetry failure logs at debug and returns — it can never
  raise into a verdict.
- Fix stale version: both the existing tracer and the new meter read
  `importlib.metadata.version("aegis")` instead of the hardcoded `"0.2.0"`
  (real version is `1.0.0`).

### 2. `src/aegis/guard.py` `_run_one`

After the result is computed:
`record_validator_run(name, "pass" if PassedResult else "block")`. Wrap
`_invoke_validator` in try/except to `record_validator_error(name)` then
re-raise unchanged.

### 3. `src/aegis/mutation_guard.py`

Mirror the guard change; `outcome="mutate"` when a mutation actually applied,
otherwise `"block"`/`"pass"`.

## Schema

| Metric | Type | Attributes |
| --- | --- | --- |
| `sap.aegis.validator.requests` | delta counter | `functionality` = validator name; `outcome` = pass \| block \| mutate; `sap.tenancy.tenant_id` (only if `sap_cloud_sdk` importable) |
| `sap.aegis.validator.errors` | delta counter | `functionality`; `sap.tenancy.tenant_id?` |

**Never emitted:** input content, matched text, redactions, `GuardMetadata`
values, exception messages, prompts, LLM responses.

## Safety (non-negotiable)

- Telemetry never changes a verdict, never raises, never blocks a call.
- Emits only when a `MeterProvider` is configured; silent no-op otherwise.
- `AEGIS_OTEL_DISABLED=true` kill switch (scoped to metrics; existing tracing
  untouched).

## Testing

Extend `tests/unit/test_telemetry.py` with an in-memory metric reader:

- A pass and a block each bump `sap.aegis.validator.requests` with the correct
  `outcome` attribute.
- A validator raising bumps `sap.aegis.validator.errors` and the exception still
  propagates unchanged.
- Recording with no provider configured is a silent no-op that never raises.

## Out of scope

Rollout/process items from the ADR, not this implementation: OSPO re-review,
access control, retention policy, the dashboard build, and backend read-access
arrangements.
