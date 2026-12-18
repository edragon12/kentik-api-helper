"""Validate request bodies against Kentik's real OpenAPI schemas (tests/api_schemas.json).

STRICTER than the real API on purpose: the real gateway silently drops unknown JSON fields (so a misspelled
field "works" but does nothing). Here an unknown field, a wrong type, or a bad enum value is an error.
"""
import json
import os

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "api_schemas.json")
with open(_PATH, encoding="utf-8") as _f:
    _DATA = json.load(_f)


def _resolve(ref: str, spec: str) -> dict:
    return _DATA["components"][spec][ref.split("/")[-1]]


def _check(value, schema, spec, path, errors):
    if "$ref" in schema:
        schema = _resolve(schema["$ref"], spec)
    if "allOf" in schema:
        for s in schema["allOf"]:
            _check(value, s, spec, path, errors)
        return
    t = schema.get("type")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} is not one of {schema['enum']}")
        return
    if t == "object" or "properties" in schema:
        if not isinstance(value, dict):
            errors.append(f"{path}: expected an object, got {type(value).__name__}")
            return
        props = schema.get("properties", {})
        for k, v in value.items():
            if k not in props:
                errors.append(f"{path}.{k}: unknown field (real Kentik would silently ignore it)")
            else:
                _check(v, props[k], spec, f"{path}.{k}", errors)
        for k in schema.get("required", []):
            if k not in value:
                errors.append(f"{path}.{k}: required field missing")
    elif t == "array":
        if not isinstance(value, list):
            errors.append(f"{path}: expected an array")
            return
        for i, v in enumerate(value):
            _check(v, schema.get("items", {}), spec, f"{path}[{i}]", errors)
    elif t == "string":
        if not isinstance(value, str):
            errors.append(f"{path}: expected a string, got {type(value).__name__} {value!r}")
    elif t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            errors.append(f"{path}: expected an integer, got {type(value).__name__} {value!r}")
    elif t == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{path}: expected a number, got {type(value).__name__} {value!r}")
    elif t == "boolean":
        if not isinstance(value, bool):
            errors.append(f"{path}: expected a boolean, got {type(value).__name__} {value!r}")


def validate(root: str, body) -> list:
    """root is one of: device.create, device.update, device.labels, site.create, label.create. Returns a list of errors."""
    spec, schema = _DATA["roots"][root]
    errors: list = []
    _check(body, {"$ref": f"#/components/schemas/{schema}"}, spec, "body", errors)
    return errors


def known_fields(spec: str, schema: str) -> set:
    return set(_DATA["components"][spec][schema].get("properties", {}))
