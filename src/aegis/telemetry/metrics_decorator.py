"""Metrics decorator for Aegis validators.

Ported from SAP Cloud SDK for Python (Apache-2.0),
src/sap_cloud_sdk/core/telemetry/metrics_decorator.py. Differences: an async
wrapper is added (all validators are async) and an outcome attribute is recorded
(see the ADR's deliberate deviations).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from functools import wraps
from typing import Any

from aegis.telemetry._meter import get_meter
from aegis.telemetry.constants import Outcome
from aegis.telemetry.telemetry import record_error_metric, record_request_metric


def _detect_source(args: tuple, kwargs: dict) -> str | None:
    source: str | None = None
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
