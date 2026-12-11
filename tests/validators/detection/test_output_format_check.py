"""Unit tests for ``OutputFormatCheck`` — driven through a real ``Guard``."""

from __future__ import annotations

import pytest

from aegis import Guard
from aegis.validators.detection import OutputFormatCheck

_SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "age": {"type": "number"}},
    "required": ["name", "age"],
}


def _guard(**kwargs) -> Guard:
    return Guard("output").use(OutputFormatCheck(**kwargs))


async def test_valid_json_against_schema_passes():
    result = await _guard(json_schema=_SCHEMA).validate('{"name": "Ada", "age": 36}')
    assert not result.has_failures
    assert result.results[0].details["checks_performed"] == ["json_parse", "json_schema"]


async def test_non_json_fails_parse():
    result = await _guard(json_schema=_SCHEMA).validate("here you go: not json")
    failure = result.failures[0]
    assert failure.error_code == OutputFormatCheck.INVALID_JSON
    assert set(failure.details) == {"reason", "line", "column"}


async def test_empty_output_fails_parse_when_json_required():
    # No "empty passes" exemption: empty string is not valid JSON.
    result = await _guard(require_valid_json=True).validate("")
    assert result.failures[0].error_code == OutputFormatCheck.INVALID_JSON


async def test_require_valid_json_accepts_any_json_type():
    # Scalars, arrays, objects are all valid JSON when no schema constrains the shape.
    for payload in ("42", "true", '"a string"', "[1, 2, 3]", "{}"):
        assert not (await _guard(require_valid_json=True).validate(payload)).has_failures


async def test_missing_required_property_fails_schema():
    result = await _guard(json_schema=_SCHEMA).validate('{"name": "Ada"}')
    failure = result.failures[0]
    assert failure.error_code == OutputFormatCheck.SCHEMA_VIOLATION
    assert failure.details["violation_count"] == 1
    assert failure.details["violations"][0]["rule"] == "required"


async def test_wrong_type_fails_schema_and_names_path():
    result = await _guard(json_schema=_SCHEMA).validate('{"name": "Ada", "age": "old"}')
    failure = result.failures[0]
    assert failure.error_code == OutputFormatCheck.SCHEMA_VIOLATION
    violation = failure.details["violations"][0]
    assert violation == {"path": "age", "rule": "type", "expected": "number"}


async def test_failure_never_echoes_the_offending_value():
    # The offending value is a secret-shaped string; it must not appear anywhere in the failure.
    secret = "sk-DO-NOT-LEAK-0123456789"
    result = await _guard(json_schema=_SCHEMA).validate(f'{{"name": "Ada", "age": "{secret}"}}')
    failure = result.failures[0]
    assert secret not in failure.error_message
    assert secret not in repr(failure.details)


async def test_nested_mixed_path_does_not_crash_sort():
    # absolute_path mixes str keys and int indices; a raw tuple sort would raise TypeError.
    # A root-level miss plus an array-index miss forces the two kinds together.
    schema = {
        "type": "object",
        "properties": {"items": {"type": "array", "items": {"type": "number"}}},
        "required": ["name"],
    }
    result = await _guard(json_schema=schema).validate('{"items": [1, "two"]}')
    failure = result.failures[0]
    assert failure.error_code == OutputFormatCheck.SCHEMA_VIOLATION
    paths = {v["path"] for v in failure.details["violations"]}
    assert paths == {"(root)", "items/1"}


async def test_violations_are_capped_but_count_is_total():
    # Six required properties all missing -> 6 errors, but only _MAX_REPORTED_VIOLATIONS listed.
    keys = [f"k{i}" for i in range(6)]
    schema = {"type": "object", "required": keys}
    result = await _guard(json_schema=schema).validate("{}")
    failure = result.failures[0]
    assert failure.details["violation_count"] == 6
    assert len(failure.details["violations"]) == OutputFormatCheck._MAX_REPORTED_VIOLATIONS


def test_no_check_configured_fails_closed():
    with pytest.raises(ValueError):
        OutputFormatCheck()


def test_malformed_schema_rejected_at_construction():
    # "type": 123 is not a valid draft 2020-12 schema; reject at construction, not per-call.
    with pytest.raises(ValueError):
        OutputFormatCheck(json_schema={"type": 123})
