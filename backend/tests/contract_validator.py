"""Pure-Python validator for AMADEUS shared protocol contract (contracts/protocol.v1.json).

Zero third-party validator dependencies so backend-lock stays unchanged while
both Python backend black-box tests and TypeScript dev-mock tests validate
against the exact same machine-readable JSON contract.

Cross-language alignment semantics (mirrored in desktop/src/dev-mock/contractValidator.ts):
- JSON `integer`: matches JSON integer tokens only (`isinstance(value, int) and not isinstance(value, bool)`).
  Fractional or scientific-notation JSON numbers such as `1.0` decode to `float` and are rejected for
  `type: "integer"` while accepted for `type: "number"`.
- String `minLength`: counts Unicode code points (`len(value)` in Python, `Array.from(value).length` in TS,
  matching JSON Schema RFC 8259 / 2020-12), not UTF-16 code units.
- Whitespace (`non_empty`, headers, media types): follows Python `str.strip()` (`str.isspace()` Unicode
  whitespace set, including U+0085 NEL and ASCII separators U+001C–U+001F).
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

    if "oneOf" in resolved:
        matched = 0
        for option in resolved["oneOf"]:
            try:
                validate_schema(value, option, definitions, path=path)
            except ContractViolationError:
                continue
            matched += 1
        if matched != 1:
            raise ContractViolationError(f"{path}: value matches {matched} of the oneOf schemas, expected exactly 1")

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
        # Unicode code-point count (matches TS Array.from(value).length and JSON Schema spec).
        if len(value) < resolved["minLength"]:
            raise ContractViolationError(
                f"{path}: string length {len(value)} < minLength {resolved['minLength']}"
            )

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in resolved and value < resolved["minimum"]:
            raise ContractViolationError(
                f"{path}: numeric value {value!r} < minimum {resolved['minimum']!r}"
            )
        if "maximum" in resolved and value > resolved["maximum"]:
            raise ContractViolationError(
                f"{path}: numeric value {value!r} > maximum {resolved['maximum']!r}"
            )

    if isinstance(value, list) and "minItems" in resolved and len(value) < resolved["minItems"]:
        raise ContractViolationError(f"{path}: array length {len(value)} < minItems {resolved['minItems']}")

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


def _normalize_media_type(content_type: str | None) -> str | None:
    if content_type is None:
        return None
    normalized = content_type.split(";", 1)[0].strip().lower()
    return normalized or None


def _is_empty_body(body: Any) -> bool:
    return body is None or body == b"" or body == ""


def validate_http_query(
    method: str,
    path_template: str,
    params: dict[str, Any] | None,
    *,
    contract: dict[str, Any] | None = None,
) -> None:
    spec = contract or load_contract()
    key = f"{method.upper()} {path_template}"
    endpoint = spec["http"]["endpoints"].get(key)
    if endpoint is None:
        raise ContractViolationError(f"Unknown HTTP endpoint in contract: {key!r}")

    query_params = dict(params or {})
    query_spec = endpoint.get("query") or {}
    for name, field_spec in query_spec.items():
        if field_spec.get("required") and name not in query_params:
            raise ContractViolationError(f"{key}:query: missing required query parameter {name!r}")
        if name in query_params and query_params[name] is not None:
            field_schema = {k: v for k, v in field_spec.items() if k != "required"}
            validate_schema(
                query_params[name],
                field_schema,
                spec["definitions"],
                path=f"{key}:query.{name}",
            )

    for rule in endpoint.get("query_constraints") or []:
        when = rule.get("when") or {}
        if not all(query_params.get(k) == v for k, v in when.items()):
            continue
        for req in rule.get("required") or []:
            if req not in query_params or query_params[req] is None:
                raise ContractViolationError(
                    f"{key}:query: parameter {req!r} is required when {when!r}"
                )
        for non_empty in rule.get("non_empty") or []:
            val = query_params.get(non_empty)
            if not isinstance(val, str) or not val.strip():
                raise ContractViolationError(
                    f"{key}:query: parameter {non_empty!r} must be non-empty when {when!r}"
                )
        for param_name, allowed_vals in (rule.get("allowed_values") or {}).items():
            if param_name in query_params and query_params[param_name] is not None:
                if query_params[param_name] not in allowed_vals:
                    raise ContractViolationError(
                        f"{key}:query.{param_name}: value {query_params[param_name]!r} not allowed "
                        f"when {when!r} (allowed: {allowed_vals!r})"
                    )
        for forbidden in rule.get("forbidden") or []:
            if forbidden in query_params and query_params[forbidden] is not None:
                raise ContractViolationError(
                    f"{key}:query: parameter {forbidden!r} is forbidden when {when!r}"
                )


def validate_http_response(
    method: str,
    path_template: str,
    status_code: int,
    body: Any = None,
    *,
    content_type: str | None = None,
    headers: dict[str, str] | Any | None = None,
    contract: dict[str, Any] | None = None,
) -> None:
    spec = contract or load_contract()
    key = f"{method.upper()} {path_template}"
    endpoint = spec["http"]["endpoints"].get(key)
    if endpoint is None:
        raise ContractViolationError(f"Unknown HTTP endpoint in contract: {key!r}")

    normalized_ct = _normalize_media_type(content_type)
    lower_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    if normalized_ct is None and "content-type" in lower_headers:
        normalized_ct = _normalize_media_type(lower_headers["content-type"])

    status_key = str(status_code)
    responses = endpoint["responses"]
    if status_key in responses:
        response_spec = responses[status_key]
        expected_ct = response_spec.get("content_type")
        expected_cts = response_spec.get("content_types")

        if expected_ct == "empty" or response_spec.get("body_empty"):
            if not _is_empty_body(body):
                raise ContractViolationError(
                    f"{key} {status_code}: expected empty body, got {body!r}"
                )

        if expected_ct == "empty":
            if normalized_ct is not None and normalized_ct != "application/json":
                raise ContractViolationError(
                    f"{key} {status_code}: unexpected content-type {content_type!r} on empty response"
                )
        elif expected_cts is not None:
            allowed_cts = [ct.lower() for ct in expected_cts]
            if normalized_ct is None:
                raise ContractViolationError(
                    f"{key} {status_code}: missing content-type (expected one of {allowed_cts!r})"
                )
            if normalized_ct not in allowed_cts:
                raise ContractViolationError(
                    f"{key} {status_code}: content-type {normalized_ct!r} not in {allowed_cts!r}"
                )
        elif expected_ct is not None:
            expected_lower = expected_ct.lower()
            if expected_lower != "application/json":
                if normalized_ct is None:
                    raise ContractViolationError(
                        f"{key} {status_code}: missing content-type (expected {expected_lower!r})"
                    )
                if normalized_ct != expected_lower:
                    raise ContractViolationError(
                        f"{key} {status_code}: expected content-type {expected_lower!r}, got {normalized_ct!r}"
                    )
            elif normalized_ct is not None and normalized_ct != "application/json":
                raise ContractViolationError(
                    f"{key} {status_code}: expected content-type 'application/json', got {normalized_ct!r}"
                )

        for req_header in response_spec.get("required_headers") or []:
            header_val = lower_headers.get(req_header.lower(), "").strip()
            if not header_val:
                raise ContractViolationError(
                    f"{key} {status_code}: missing required response header {req_header!r}"
                )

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
        if normalized_ct is not None and normalized_ct != "application/json":
            raise ContractViolationError(
                f"{key} {status_code}: expected JSON error content-type, got {normalized_ct!r}"
            )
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
