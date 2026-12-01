"""JSON Schema (draft 2020-12) for `trials.jsonl` lines and `run.json`, plus a small stdlib validator.

The schema is written by hand. `validate` supports only the keywords the schema uses and raises
`ValueError` on any other, so the schema cannot silently rely on something that is not checked.
`tests/test_core_schema.py` fails when the schema and the dataclass fields drift apart.
"""

import math
from collections.abc import Mapping
from typing import Any

from hbench.core.models import CONSTRAINT_KEYS, SCHEMA_VERSION, CostSource, TerminationReason, TrialStatus

_ID_BASE = "https://harness-bench.local/schema"
_DIALECT = "https://json-schema.org/draft/2020-12/schema"

_STRING: dict[str, Any] = {"type": "string"}
_NULLABLE_STRING: dict[str, Any] = {"type": ["string", "null"]}
_BOOLEAN: dict[str, Any] = {"type": "boolean"}
_COUNT: dict[str, Any] = {"type": "integer", "minimum": 0}
_COST: dict[str, Any] = {"type": ["number", "null"], "minimum": 0}


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": sorted(required), "additionalProperties": False}


_TARGET = _object(
    {
        "harness": _STRING,
        "harness_version": _STRING,
        "model": _STRING,
        # Free-form map of scalar settings: keys are not known in advance.
        "params": {"type": "object"},
    },
    ["harness", "harness_version", "model", "params"],
)

_GRADER_RESULT = _object(
    {
        "grader": _STRING,
        "grader_version": _STRING,
        "passed": _BOOLEAN,
        "score": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "timed_out": _BOOLEAN,
        "details_uri": _NULLABLE_STRING,
        "judge": _NULLABLE_STRING,
    },
    ["grader", "grader_version", "passed"],
)

_COSTS = _object({"gateway": _COST, "price_table": _COST, "harness": _COST}, [])

_USAGE = _object(
    {
        "input_tokens": _COUNT,
        "output_tokens": _COUNT,
        "reasoning_tokens": _COUNT,
        "cache_read_tokens": _COUNT,
        "cache_write_tokens": _COUNT,
        "turns": _COUNT,
        "tool_calls": {"type": ["integer", "null"], "minimum": 0},
        "parsed": _BOOLEAN,
        "costs": {"$ref": "#/$defs/costs"},
        "cost_usd": _COST,
        "cost_source": {"enum": [s.value for s in CostSource]},
    },
    ["input_tokens", "output_tokens", "parsed", "costs", "cost_usd", "cost_source"],
)

TRIAL_SCHEMA: dict[str, Any] = {
    "$schema": _DIALECT,
    "$id": f"{_ID_BASE}/trial/{SCHEMA_VERSION}",
    "title": "Trial result",
    "$defs": {"target": _TARGET, "grader_result": _GRADER_RESULT, "costs": _COSTS, "usage": _USAGE},
    **_object(
        {
            "schema_version": _STRING,
            "run_id": _STRING,
            "trial_id": _STRING,
            "task_id": _STRING,
            "suite_version": _STRING,
            "target": {"$ref": "#/$defs/target"},
            "rep": {"type": "integer", "minimum": 1},
            "status": {"enum": [s.value for s in TrialStatus]},
            "graders": {"type": "array", "items": {"$ref": "#/$defs/grader_result"}},
            "usage": {"$ref": "#/$defs/usage"},
            "latency_s": {"type": "number", "minimum": 0},
            "started_at": _STRING,
            "agent_exit_code": {"type": ["integer", "null"]},
            "sandboxed": _BOOLEAN,
            "image_digest": _NULLABLE_STRING,
            "trace_id": _NULLABLE_STRING,
            "artifact_uri": _NULLABLE_STRING,
            "termination_reason": {"enum": [*(r.value for r in TerminationReason), None]},
        },
        [
            "schema_version",
            "run_id",
            "trial_id",
            "task_id",
            "suite_version",
            "target",
            "rep",
            "status",
            "graders",
            "usage",
            "latency_s",
            "started_at",
            "agent_exit_code",
            "sandboxed",
        ],
    ),
}

RUN_SCHEMA: dict[str, Any] = {
    "$schema": _DIALECT,
    "$id": f"{_ID_BASE}/run/{SCHEMA_VERSION}",
    "title": "Run info",
    "$defs": {"target": _TARGET},
    **_object(
        {
            "schema_version": _STRING,
            "run_id": _STRING,
            "started_at": _STRING,
            "finished_at": _NULLABLE_STRING,
            "harness_bench_version": _STRING,
            "config_sha256": _STRING,
            "suite_version": _STRING,
            "python": _STRING,
            "platform": _STRING,
            "sandboxed": _BOOLEAN,
            "sandbox": _STRING,
            "reps": {"type": ["integer", "null"], "minimum": 1},
            "targets": {"type": "array", "items": {"$ref": "#/$defs/target"}},
        },
        [
            "schema_version",
            "run_id",
            "started_at",
            "finished_at",
            "harness_bench_version",
            "config_sha256",
            "suite_version",
            "python",
            "platform",
            "sandboxed",
            "targets",
        ],
    ),
}


TRIAL_SPEC_SCHEMA: dict[str, Any] = {
    "$schema": _DIALECT,
    "$id": f"{_ID_BASE}/trial_spec/{SCHEMA_VERSION}",
    "title": "Trial spec",
    **_object(
        {
            "schema_version": _STRING,
            "run_id": _STRING,
            "trial_id": _STRING,
            "task_id": _STRING,
            "harness": _STRING,
            "model": _STRING,
            "rep": {"type": "integer", "minimum": 1},
            "config_sha256": _STRING,
        },
        ["schema_version", "run_id", "trial_id", "task_id", "harness", "model", "rep", "config_sha256"],
    ),
}


_RATE: dict[str, Any] = {"type": "number", "minimum": 0, "maximum": 1}

_EVIDENCE = _object(
    {
        "runs": {"type": "integer", "minimum": 1},
        "solved": _COUNT,
        "pass_rate": _RATE,
        "pass_ci_low": _RATE,
        "pass_ci_high": _RATE,
        "cost_per_solved": _COST,
        "cost_per_run": _COST,
        "avg_wall_s": _COST,
    },
    ["runs", "solved", "pass_rate", "pass_ci_low", "pass_ci_high", "cost_per_solved", "cost_per_run", "avg_wall_s"],
)

TARGET_DECISION_SCHEMA: dict[str, Any] = {
    "$schema": _DIALECT,
    "$id": f"{_ID_BASE}/target_decision/{SCHEMA_VERSION}",
    "title": "Target decision",
    "$defs": {"evidence": _EVIDENCE},
    **_object(
        {
            "schema_version": _STRING,
            "harness": _STRING,
            "model": _STRING,
            "run_id": _STRING,
            "config_sha256": _STRING,
            "suite_version": _STRING,
            "cost_source": _STRING,
            "constraints": _object(
                {
                    key: {"type": "number", "minimum": 0, **({"maximum": 1} if key == "min_pass_rate" else {})}
                    for key in CONSTRAINT_KEYS
                },
                [],
            ),
            "evidence": {"$ref": "#/$defs/evidence"},
        },
        [
            "schema_version",
            "harness",
            "model",
            "run_id",
            "config_sha256",
            "suite_version",
            "cost_source",
            "constraints",
            "evidence",
        ],
    ),
}


def schema_document() -> dict[str, Any]:
    """All schemas in one document, as `schema export` prints it."""
    return {
        "trial": TRIAL_SCHEMA,
        "run": RUN_SCHEMA,
        "trial_spec": TRIAL_SPEC_SCHEMA,
        "target_decision": TARGET_DECISION_SCHEMA,
    }


# ---------------------------------------------------------------- validator

_ANNOTATIONS = {"$schema", "$id", "title", "description"}
_KEYWORDS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "minimum",
    "maximum",
    "$defs",
    "$ref",
} | _ANNOTATIONS

_TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    # bool is a subclass of int in Python but is not a JSON number.
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    # JSON has no NaN or Infinity.
    "number": lambda v: (
        isinstance(v, int | float) and not isinstance(v, bool) and (isinstance(v, int) or math.isfinite(v))
    ),
}


def check_schema(schema: object) -> Mapping[str, Any]:
    """`schema` itself, or raises `ValueError` unless it is an object that `validate` supports everywhere: only
    supported keywords and types, well-formed `properties`, `items`, `required`, `enum`, bounds and `$defs`, every
    `$ref` resolvable and no `$ref` that only points at itself. A config error found here never reaches a grading
    run."""
    if not isinstance(schema, Mapping):
        raise ValueError("$: a schema must be an object")
    _check_schema(schema, schema, "$")
    return schema


def _check_schema(node: object, root: object, path: str) -> None:
    if not isinstance(node, Mapping):
        raise ValueError(f"{path}: a schema must be an object")
    unsupported = set(node) - _KEYWORDS
    if unsupported:
        raise ValueError(f"{path}: unsupported schema keyword {sorted(unsupported)[0]!r}")
    if "type" in node:
        declared = node["type"]
        if not (
            isinstance(declared, str) or (isinstance(declared, list) and all(isinstance(t, str) for t in declared))
        ):
            raise ValueError(f"{path}: type must be a string or a list of strings")
        _type_names(node)
    if "$ref" in node:
        _check_ref(node, root, path)
    if "required" in node and not (
        isinstance(node["required"], list) and all(isinstance(k, str) for k in node["required"])
    ):
        raise ValueError(f"{path}: required must be a list of strings")
    if "enum" in node and not isinstance(node["enum"], list):
        raise ValueError(f"{path}: enum must be a list")
    for bound in ("minimum", "maximum"):
        if bound in node and (isinstance(node[bound], bool) or not isinstance(node[bound], int | float)):
            raise ValueError(f"{path}: {bound} must be a number")
    if "additionalProperties" in node and not isinstance(node["additionalProperties"], bool):
        raise ValueError(f"{path}: additionalProperties must be true or false")
    for keyword in ("properties", "$defs"):
        if keyword in node and not isinstance(node[keyword], Mapping):
            raise ValueError(f"{path}: {keyword} must be an object")
        for name, child in node.get(keyword, {}).items():
            _check_schema(child, root, f"{path}.{keyword}.{name}")
    if "items" in node:
        _check_schema(node["items"], root, f"{path}.items")


def _check_ref(node: Mapping[str, Any], root: object, path: str) -> None:
    """The `$ref` of `node` must resolve and its chain of bare `$ref`s must end (a cycle would never finish)."""
    if not isinstance(root, Mapping) or not isinstance(node["$ref"], str):
        raise ValueError(f"{path}: $ref must be a string pointing into $defs")
    seen: set[str] = set()
    current: Mapping[str, Any] = node
    while "$ref" in current:
        ref = current["$ref"]
        if ref in seen:
            raise ValueError(f"{path}: $ref {ref!r} points back at itself")
        seen.add(ref)
        current = _resolve(ref, root)
        if not isinstance(current, Mapping):
            raise ValueError(f"{path}: $ref {ref!r} does not point at a schema")


def validate(instance: object, schema: Mapping[str, Any]) -> list[str]:
    """Errors found in `instance` (empty when it conforms), as `"$.path: message"` strings."""
    errors: list[str] = []
    _check(instance, schema, schema, "$", errors)
    return errors


def _resolve(ref: str, root: Mapping[str, Any]) -> Mapping[str, Any]:
    prefix = "#/$defs/"
    defs: Mapping[str, Any] = root.get("$defs", {})
    name = ref[len(prefix) :]
    if not ref.startswith(prefix) or name not in defs:
        raise ValueError(f"unresolvable $ref {ref!r}")
    resolved: Mapping[str, Any] = defs[name]
    return resolved


def _type_names(schema: Mapping[str, Any]) -> list[str]:
    declared = schema["type"]
    names: list[str] = [declared] if isinstance(declared, str) else list(declared)
    unknown = [n for n in names if n not in _TYPE_CHECKS]
    if unknown:
        raise ValueError(f"unsupported type {unknown[0]!r}")
    return names


def _check(instance: object, schema: Mapping[str, Any], root: Mapping[str, Any], path: str, errors: list[str]) -> None:
    unsupported = set(schema) - _KEYWORDS
    if unsupported:
        raise ValueError(f"unsupported schema keyword {sorted(unsupported)[0]!r}")
    if "$ref" in schema:
        _check(instance, _resolve(schema["$ref"], root), root, path, errors)
        return
    if "type" in schema:
        names = _type_names(schema)
        if not any(_TYPE_CHECKS[n](instance) for n in names):
            errors.append(f"{path}: expected {' or '.join(names)}")
            return
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: expected one of {schema['enum']}")
    _check_bounds(instance, schema, path, errors)
    if isinstance(instance, dict):
        _check_object(instance, schema, root, path, errors)
    if isinstance(instance, list) and "items" in schema:
        for i, item in enumerate(instance):
            _check(item, schema["items"], root, f"{path}[{i}]", errors)


def _check_bounds(instance: object, schema: Mapping[str, Any], path: str, errors: list[str]) -> None:
    if isinstance(instance, bool) or not isinstance(instance, int | float):
        return
    if "minimum" in schema and instance < schema["minimum"]:
        errors.append(f"{path}: must be >= {schema['minimum']}")
    if "maximum" in schema and instance > schema["maximum"]:
        errors.append(f"{path}: must be <= {schema['maximum']}")


def _check_object(
    instance: dict[str, Any], schema: Mapping[str, Any], root: Mapping[str, Any], path: str, errors: list[str]
) -> None:
    properties: Mapping[str, Any] = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in instance:
            errors.append(f"{path}: missing required property {key!r}")
    for key, value in instance.items():
        if key in properties:
            _check(value, properties[key], root, f"{path}.{key}", errors)
        elif schema.get("additionalProperties") is False:
            errors.append(f"{path}.{key}: unexpected property")
