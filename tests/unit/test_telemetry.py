from __future__ import annotations

import pytest

from aegis import Guard
from aegis.validators import BaseValidator, PassedResult


def _requests_points(reader, name="sap.aegis.capability.requests"):
    data = reader.get_metrics_data()
    points = []
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                if metric.name == name:
                    points.extend(metric.data.data_points)
    return points


_READER = None


@pytest.fixture
def reader():
    pytest.importorskip("opentelemetry.sdk.metrics")
    from opentelemetry import metrics
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    import aegis.telemetry._meter as meter_mod
    import aegis.telemetry.telemetry as tel

    # set_meter_provider is first-call-wins per process, so bind one provider+reader
    # once and reuse it; tests filter their own points by functionality.
    global _READER
    if _READER is None:
        _READER = InMemoryMetricReader()
        metrics.set_meter_provider(MeterProvider(metric_readers=[_READER]))
    meter_mod._meter = None
    tel._request_counter = tel._error_counter = None
    return _READER


class AlwaysPass(BaseValidator):
    """Minimal inline validator — the engine tests only need something that
    satisfies the protocol and emits a span."""

    async def validate(self, view, metadata=None):
        view.render()
        return PassedResult()


class TestTelemetrySpans:
    """Verify OTEL spans are created when a tracer is available."""

    @pytest.mark.asyncio
    async def test_spans_created(self):
        """Set up an SDK provider with a collecting exporter, run validate, check spans."""
        try:
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import (
                SimpleSpanProcessor,
                SpanExporter,
                SpanExportResult,
            )
        except ImportError:
            pytest.skip("opentelemetry-sdk not installed")

        from opentelemetry import trace

        # Minimal in-memory exporter
        class _Collector(SpanExporter):
            def __init__(self):
                self.spans = []

            def export(self, spans):
                self.spans.extend(spans)
                return SpanExportResult.SUCCESS

            def shutdown(self):
                pass

        collector = _Collector()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(collector))
        old_provider = trace.get_tracer_provider()
        trace.set_tracer_provider(provider)

        guard = Guard("test-otel").use(AlwaysPass())
        await guard.validate(value="hello")

        provider.force_flush()
        span_names = [s.name for s in collector.spans]

        assert any("guard.test-otel.validate" in n for n in span_names)
        assert any("validator.AlwaysPass" in n for n in span_names)

        # Check attributes on validator span
        val_span = next(s for s in collector.spans if "validator." in s.name)
        attrs = dict(val_span.attributes)
        assert attrs["validator.name"] == "AlwaysPass"
        assert attrs["validator.result_type"] == "pass"

        # Restore
        trace.set_tracer_provider(old_provider)

    @pytest.mark.asyncio
    async def test_noop_when_no_sdk(self):
        """Guard works even if telemetry returns a no-op span."""
        guard = Guard("no-sdk").use(AlwaysPass())
        result = await guard.validate(value="hello")
        assert not result.has_failures


class TestMeter:
    def test_get_meter_none_when_disabled(self, monkeypatch):
        monkeypatch.setenv("AEGIS_OTEL_DISABLED", "true")
        import aegis.telemetry._meter as m

        monkeypatch.setattr(m, "_meter", None)  # reset cache (auto-restored)
        assert m.get_meter() is None

    def test_start_span_still_importable(self):
        from aegis.telemetry import start_span  # re-exported from the package

        with start_span("x"):
            pass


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

    def test_recording_never_raises(self, reader, monkeypatch):
        from aegis.telemetry import telemetry as tel
        from aegis.telemetry.constants import Capability, Category, Outcome

        # Force the recording path to raise internally; it must be swallowed.
        tel._initialize_metrics()

        class _Boom:
            def add(self, *a, **k):
                raise RuntimeError("boom")

        monkeypatch.setattr(tel, "_request_counter", _Boom())
        monkeypatch.setattr(tel, "_error_counter", _Boom())

        assert tel.record_request_metric(Capability.VALIDATOR, None, "X", Category.OTHER, Outcome.PASS) is None
        assert tel.record_error_metric(Capability.VALIDATOR, None, "X", Category.OTHER) is None

    def test_attributes_are_a_fixed_allowlist(self):
        from aegis.telemetry.constants import Capability, Category, Outcome
        from aegis.telemetry.telemetry import default_attributes

        with_outcome = default_attributes(Capability.VALIDATOR, "engine", "Foo", Category.PII, Outcome.BLOCK)
        assert set(with_outcome) == {
            "sap.tenancy.tenant_id",
            "sap.aegis.capability",
            "sap.aegis.functionality",
            "sap.aegis.source",
            "sap.aegis.category",
            "sap.aegis.deprecated",
            "sap.aegis.outcome",
        }

        without_outcome = default_attributes(Capability.VALIDATOR, None, "Foo", Category.PII)
        assert "sap.aegis.outcome" not in without_outcome
        assert set(without_outcome) == {
            "sap.tenancy.tenant_id",
            "sap.aegis.capability",
            "sap.aegis.functionality",
            "sap.aegis.source",
            "sap.aegis.category",
            "sap.aegis.deprecated",
        }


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

        monkeypatch.setattr(meter_mod, "_meter", None)
        from aegis.telemetry import Capability, Category, record_metrics

        async def f(self):
            return 1

        wrapped = record_metrics(Capability.VALIDATOR, "f", Category.OTHER)(f)
        assert wrapped is f  # no wrapping when disabled

    @pytest.mark.asyncio
    async def test_async_pass_records_pass_outcome(self, reader):
        from aegis.telemetry import Capability, Category, record_metrics
        from aegis.validators import BaseValidator, PassedResult

        class Passer(BaseValidator):
            @record_metrics(Capability.VALIDATOR, "Passer", Category.OTHER)
            async def validate(self, view, metadata=None):
                return PassedResult()

        await Passer().validate(None)

        pts = _requests_points(reader)
        m = [p for p in pts if p.attributes.get("sap.aegis.functionality") == "Passer"]
        assert m and m[0].attributes["sap.aegis.outcome"] == "pass"

    @pytest.mark.asyncio
    async def test_async_mutate_outcome_records_mutate(self, reader):
        from aegis.telemetry import Capability, Category, mutate_outcome, record_metrics

        class Mutator:
            @record_metrics(Capability.VALIDATOR, "Mut", Category.OTHER, outcome_of=mutate_outcome)
            async def mutate(self, view, metadata=None):
                return ["edit"]

        await Mutator().mutate(None)

        pts = _requests_points(reader)
        m = [p for p in pts if p.attributes.get("sap.aegis.functionality") == "Mut"]
        assert m and m[0].attributes["sap.aegis.outcome"] == "mutate"

    @pytest.mark.asyncio
    async def test_buggy_outcome_of_never_raises_on_success(self, reader):
        from aegis.telemetry import Capability, Category, record_metrics

        def boom(result):
            raise RuntimeError("boom")

        class Validator:
            @record_metrics(Capability.VALIDATOR, "Buggy", Category.OTHER, outcome_of=boom)
            async def validate(self, view, metadata=None):
                return "ok"

        assert await Validator().validate(None) == "ok"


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


class TestBuiltinsInstrumented:
    @pytest.mark.asyncio
    async def test_length_validator_records_through_guard(self, reader):
        from aegis import Guard
        from aegis.validators.detection import LengthValidator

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
        from aegis.validators.mutation import HtmlSanitizer

        await MutationGuard("m").use(HtmlSanitizer()).validate(value="<script>x</script>hi")

        pts = _requests_points(reader)
        outcomes = {
            p.attributes.get("sap.aegis.outcome")
            for p in pts
            if p.attributes.get("sap.aegis.functionality") == "HtmlSanitizer"
        }
        assert "mutate" in outcomes
