"""Pure-Python validator for AMADEUS shared protocol contract (contracts/protocol.v1.json).

Zero third-party validator dependencies so backend-lock stays unchanged while
both Python backend black-box tests and TypeScript dev-mock tests validate
against the exact same machine-readable JSON contract.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "protocol.v1.json"


class ContractViolationError(AssertionError):
    """Raised when a wire frame, close code, route, or HTTP payload violates the contract."""


@lru_cache(maxsize=1)
def load_contract(path: Path = CONTRACT_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _resolve_ref(schema: dict[str, Any], definitions: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if not ref:
        return schema
    prefix = "#/definitions/"
    if not isinstance(ref, str) or not ref.startswith(prefix):
        raise ContractViolationError(f"Unsupported $ref in contract: {ref!r}")
    name = ref[len(prefix) :]
    if name not in definitions:
        raise ContractViolationError(f"Broken $ref in contract: {ref!r}")
    resolved = dict(definitions[name])
    for key, value in schema.items():
        if key != "$ref" and key not in resolved:
            resolved[key] = value
    return resolved


def _matches_type(value: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    raise ContractViolationError(f"Unknown schema type in contract: {expected_type!r}")


def validate_schema(
    value: Any,
    schema: dict[str, Any],
    definitions: dict[str, Any],
    *,
    path: str = "$",
) -> None:
    resolved = _resolve_ref(schema, definitions)

    if "type" in resolved:
        expected = resolved["type"]
        allowed = [expected] if isinstance(expected, str) else list(expected)
        if not any(_matches_type(value, item) for item in allowed):
            raise ContractViolationError(
                f"{path}: expected type {allowed!r}, got {type(value).__name__} ({value!r})"
            )

    if "const" in resolved:
        const_val = resolved["const"]
        if type(value) is not type(const_val) or value != const_val:
            raise ContractViolationError(
                f"{path}: expected const {const_val!r}, got {value!r}"
            )

    if "enum" in resolved:
        allowed_values = resolved["enum"]
        if not any(type(value) is type(item) and value == item for item in allowed_values):
            raise ContractViolationError(
                f"{path}: value {value!r} not in enum {allowed_values!r}"
            )

    if isinstance(value, str) and "minLength" in resolved:
        if len(value) < resolved["minLength"]:
            raise ContractViolationError(
                f"{path}: string length {len(value)} < minLength {resolved['minLength']}"
            )

    if isinstance(value, (int, float)) and not isinstance(value, bool) and "minimum" in resolved:
        if value < resolved["minimum"]:
            raise ContractViolationError(
                f"{path}: numeric value {value!r} < minimum {resolved['minimum']!r}"
            )

    if isinstance(value, list) and "items" in resolved:
        item_schema = resolved["items"]
        for index, item in enumerate(value):
            validate_schema(item, item_schema, definitions, path=f"{path}[{index}]")

    if isinstance(value, dict):
        required = resolved.get("required") or []
        for field in required:
            if field not in value:
                raise ContractViolationError(f"{path}: missing required field {field!r}")

        properties = resolved.get("properties") or {}
        additional = resolved.get("additionalProperties", True)
        for key, field_value in value.items():
            if key in properties:
                validate_schema(
                    field_value,
                    properties[key],
                    definitions,
                    path=f"{path}.{key}",
                )
            elif additional is False:
                raise ContractViolationError(
                    f"{path}: unexpected extra field {key!r} (additionalProperties=false)"
                )
            elif isinstance(additional, dict):
                validate_schema(
                    field_value,
                    additional,
                    definitions,
                    path=f"{path}.{key}",
                )


def validate_ws_frame(
    endpoint: str,
    direction: str,
    frame: Any,
    *,
    contract: dict[str, Any] | None = None,
) -> None:
    """Validate one JSON WebSocket frame against contracts/protocol.v1.json."""
    spec = contract or load_contract()
    ws_spec = spec["websockets"].get(endpoint)
    if ws_spec is None:
        raise ContractViolationError(f"Unknown WebSocket endpoint in contract: {endpoint!r}")
    if direction not in ("client_to_server", "server_to_client"):
        raise ContractViolationError(f"Invalid WS direction: {direction!r}")
    if not isinstance(frame, dict):
        raise ContractViolationError(
            f"{endpoint} {direction}: frame must be a JSON object, got {type(frame).__name__}"
        )
    frame_type = frame.get("type")
    if not isinstance(frame_type, str) or not frame_type:
        raise ContractViolationError(
            f"{endpoint} {direction}: frame missing string 'type' field: {frame!r}"
        )
    frames = ws_spec[direction]
    if frame_type not in frames:
        raise ContractViolationError(
            f"{endpoint} {direction}: undocumented frame type {frame_type!r} "
            f"(allowed: {sorted(frames)})"
        )
    validate_schema(
        frame,
        frames[frame_type],
        spec["definitions"],
        path=f"{endpoint}:{direction}:{frame_type}",
    )


def validate_ws_close_code(
    endpoint: str,
    code: int,
    *,
    contract: dict[str, Any] | None = None,
) -> None:
    spec = contract or load_contract()
    ws_spec = spec["websockets"].get(endpoint)
    if ws_spec is None:
        raise ContractViolationError(f"Unknown WebSocket endpoint in contract: {endpoint!r}")
    allowed = {int(key) for key in ws_spec["close_codes"]}
    if code not in allowed:
        raise ContractViolationError(
            f"{endpoint}: undocumented WebSocket close code {code} (allowed: {sorted(allowed)})"
        )


def validate_http_request(
    method: str,
    path_template: str,
    body: Any,
    *,
    contract: dict[str, Any] | None = None,
) -> None:
    spec = contract or load_contract()
    key = f"{method.upper()} {path_template}"
    endpoint = spec["http"]["endpoints"].get(key)
    if endpoint is None:
        raise ContractViolationError(f"Unknown HTTP endpoint in contract: {key!r}")
    schema = endpoint.get("request_body")
    if schema is None:
        raise ContractViolationError(f"{key}: no JSON request_body schema declared")
    validate_schema(body, schema, spec["definitions"], path=f"{key}:request")


def validate_http_response(
    method: str,
    path_template: str,
    status_code: int,
    body: Any = None,
    *,
    content_type: str | None = None,
    contract: dict[str, Any] | None = None,
) -> None:
    spec = contract or load_contract()
    key = f"{method.upper()} {path_template}"
    endpoint = spec["http"]["endpoints"].get(key)
    if endpoint is None:
        raise ContractViolationError(f"Unknown HTTP endpoint in contract: {key!r}")

    status_key = str(status_code)
    responses = endpoint["responses"]
    if status_key in responses:
        response_spec = responses[status_key]
        expected_ct = response_spec.get("content_type")
        if expected_ct == "empty":
            return
        if content_type and expected_ct == "application/zip":
            if "zip" not in content_type.lower():
                raise ContractViolationError(
                    f"{key} {status_code}: expected zip content-type, got {content_type!r}"
                )
            return
        schema = response_spec.get("schema")
        if schema is not None:
            validate_schema(
                body,
                schema,
                spec["definitions"],
                path=f"{key}:{status_code}",
            )
        return

    error_statuses = set(endpoint.get("error_statuses") or []) | {401, 403, 503}
    if status_code in error_statuses:
        validate_schema(
            body,
            spec["definitions"]["http_error_envelope"],
            spec["definitions"],
            path=f"{key}:{status_code}:error",
        )
        return

    raise ContractViolationError(
        f"{key}: undocumented status code {status_code} "
        f"(documented success={sorted(responses)}, errors={sorted(error_statuses)})"
    )
