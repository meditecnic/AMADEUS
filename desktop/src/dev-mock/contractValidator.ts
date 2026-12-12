/**
 * Zero-dependency TypeScript validator for AMADEUS shared protocol contract
 * (`contracts/protocol.v1.json`). Mirrors `backend/tests/contract_validator.py`
 * so backend black-box tests and dev-mock tests enforce the exact same schema,
 * status-code, media-type, header, and WebSocket frame rules.
 *
 * Cross-language alignment semantics (matching `backend/tests/contract_validator.py`):
 * - JSON `integer`: when raw JSON is parsed via `parseContractJson()` (or validated via
 *   `validateWsFrameJson()`), numeric literals containing `.` or `e`/`E` (such as `1.0` or
 *   `1e0`) are preserved as `JsonFloat` values and rejected for `type: "integer"` (matching
 *   Python `json.loads` decoding `1.0` to `float` where `isinstance(1.0, int)` is `False`),
 *   while still accepted for `type: "number"`.
 * - String `minLength`: counts Unicode code points (`Array.from(value).length`, matching
 *   Python `len(value)` and JSON Schema RFC 8259 / 2020-12), not UTF-16 code units.
 * - Whitespace (`non_empty`, headers, media types): uses `pyStrip()`, matching Python 3's
 *   exact `str.isspace()` Unicode code-point set (including U+0085 NEL and U+001C–U+001F).
 */

export interface JsonSchema {
  $ref?: string;
  type?: string | string[];
  const?: unknown;
  enum?: unknown[];
  oneOf?: JsonSchema[];
  minLength?: number;
  minItems?: number;
  minimum?: number;
  maximum?: number;
  items?: JsonSchema;
  required?: string[];
  properties?: Record<string, JsonSchema>;
  additionalProperties?: boolean | JsonSchema;
  tier?: string;
}

export interface WsEndpointSpec {
  client_to_server: Record<string, JsonSchema>;
  server_to_client: Record<string, JsonSchema>;
  close_codes: Record<string, unknown>;
}

export interface HttpResponseSpec {
  content_type?: string;
  content_types?: string[];
  body_empty?: boolean;
  required_headers?: string[];
  schema?: JsonSchema;
  note?: string;
}

export interface HttpQueryFieldSpec extends Omit<JsonSchema, 'required'> {
  required?: boolean;
}

export interface HttpQueryConstraint {
  when?: Record<string, unknown>;
  required?: string[];
  non_empty?: string[];
  allowed_values?: Record<string, unknown[]>;
  forbidden?: string[];
  error_status?: number;
  error_code?: string;
}

export interface HttpEndpointSpec {
  request_body?: JsonSchema;
  query?: Record<string, HttpQueryFieldSpec>;
  query_constraints?: HttpQueryConstraint[];
  responses: Record<string, HttpResponseSpec>;
  error_statuses?: number[];
}

export interface ProtocolContract {
  contract_version: string;
  status?: string;
  owner?: string;
  definitions: Record<string, JsonSchema>;
  websockets: Record<string, WsEndpointSpec>;
  http: {
    endpoints: Record<string, HttpEndpointSpec>;
  };
}

export class ContractViolationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ContractViolationError';
  }
}

/**
 * Marks a finite JSON number parsed from a float literal (containing `.` or `e`/`E`, e.g. `1.0`)
 * so `type: "integer"` rejects it just like Python's `json.loads("1.0")` -> `float`.
 */
const JSON_FLOAT_SYMBOL = Symbol('amadeus.contract.jsonFloat');

class JsonFloat {
  readonly [JSON_FLOAT_SYMBOL] = true;
  readonly value: number;
  readonly source: string;

  constructor(value: number, source: string) {
    this.value = value;
    this.source = source;
  }

  valueOf(): number {
    return this.value;
  }

  toJSON(): number {
    return this.value;
  }
}

function isJsonFloat(value: unknown): value is JsonFloat {
  return typeof value === 'object' && value !== null && JSON_FLOAT_SYMBOL in value;
}

type JsonReviverWithSource = (
  this: unknown,
  key: string,
  value: unknown,
  context?: { source?: string },
) => unknown;

/**
 * Parse raw JSON text while preserving Python's `int` vs `float` distinction for numeric
 * literals like `1` vs `1.0` (uses ES2025 `JSON.parse` reviver `context.source` on Node 22+).
 */
export function parseContractJson(rawJson: string): unknown {
  const reviver: JsonReviverWithSource = (_key, value, context) => {
    if (typeof value === 'number' && context?.source && /[.eE]/.test(context.source)) {
      return new JsonFloat(value, context.source);
    }
    return value;
  };
  return JSON.parse(rawJson, reviver as Parameters<typeof JSON.parse>[1]);
}

/**
 * Exact Python 3 `str.isspace()` Unicode whitespace set (29 code points:
 * U+0009..U+000D, U+001C..U+001F, U+0020, U+0085, U+00A0, U+1680,
 * U+2000..U+200A, U+2028, U+2029, U+202F, U+205F, U+3000).
 */
const PY_SPACE_EDGES_RE =
  /^[\t\n\v\f\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\t\n\v\f\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/g;

export function pyStrip(value: string): string {
  return value.replace(PY_SPACE_EDGES_RE, '');
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) && !isJsonFloat(value);
}

function typeLabel(value: unknown): string {
  if (value === null) return 'null';
  if (isJsonFloat(value)) return 'float';
  if (Array.isArray(value)) return 'array';
  return typeof value;
}

function formatValue(value: unknown): string {
  if (isJsonFloat(value)) return value.source;
  return JSON.stringify(value);
}

function numericValueOf(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (isJsonFloat(value) && Number.isFinite(value.value)) return value.value;
  return null;
}

function resolveRef(schema: JsonSchema, definitions: Record<string, JsonSchema>): JsonSchema {
  const ref = schema.$ref;
  if (!ref) return schema;
  const prefix = '#/definitions/';
  if (typeof ref !== 'string' || !ref.startsWith(prefix)) {
    throw new ContractViolationError(`Unsupported $ref in contract: ${JSON.stringify(ref)}`);
  }
  const name = ref.slice(prefix.length);
  const target = definitions[name];
  if (!target) {
    throw new ContractViolationError(`Broken $ref in contract: ${JSON.stringify(ref)}`);
  }
  const resolved: Record<string, unknown> = { ...target };
  for (const [key, value] of Object.entries(schema)) {
    if (key !== '$ref' && !(key in resolved)) {
      resolved[key] = value;
    }
  }
  return resolved as JsonSchema;
}

function matchesType(value: unknown, expectedType: string): boolean {
  switch (expectedType) {
    case 'null':
      return value === null;
    case 'boolean':
      return typeof value === 'boolean';
    case 'integer':
      // Rejects float JSON literals preserved via parseContractJson() (e.g. `1.0`),
      // matching Python `isinstance(value, int) and not isinstance(value, bool)`.
      return typeof value === 'number' && Number.isInteger(value);
    case 'number':
      return numericValueOf(value) !== null;
    case 'string':
      return typeof value === 'string';
    case 'array':
      return Array.isArray(value);
    case 'object':
      return isPlainObject(value);
    default:
      throw new ContractViolationError(`Unknown schema type in contract: ${JSON.stringify(expectedType)}`);
  }
}

function deepEqual(a: unknown, b: unknown): boolean {
  if (isJsonFloat(a) || isJsonFloat(b)) {
    return isJsonFloat(a) && isJsonFloat(b) && a.value === b.value;
  }
  if (a === b) return true;
  if (typeof a !== typeof b || a === null || b === null) return false;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, idx) => deepEqual(item, b[idx]));
  }
  if (isPlainObject(a) && isPlainObject(b)) {
    const aKeys = Object.keys(a);
    const bKeys = Object.keys(b);
    return aKeys.length === bKeys.length && aKeys.every((key) => Object.prototype.hasOwnProperty.call(b, key) && deepEqual(a[key], b[key]));
  }
  return false;
}

export function validateSchema(
  value: unknown,
  schema: JsonSchema,
  definitions: Record<string, JsonSchema>,
  path = '$',
): void {
  const resolved = resolveRef(schema, definitions);

  if (resolved.oneOf !== undefined) {
    let matched = 0;
    for (const option of resolved.oneOf) {
      try {
        validateSchema(value, option, definitions, path);
        matched += 1;
      } catch (error) {
        if (!(error instanceof ContractViolationError)) throw error;
      }
    }
    if (matched !== 1) {
      throw new ContractViolationError(`${path}: value matches ${matched} of the oneOf schemas, expected exactly 1`);
    }
  }

  if (resolved.type !== undefined) {
    const allowed = Array.isArray(resolved.type) ? resolved.type : [resolved.type];
    if (!allowed.some((item) => matchesType(value, item))) {
      throw new ContractViolationError(
        `${path}: expected type ${JSON.stringify(allowed)}, got ${typeLabel(value)} (${formatValue(value)})`,
      );
    }
  }

  if ('const' in resolved && resolved.const !== undefined) {
    if (!deepEqual(value, resolved.const)) {
      throw new ContractViolationError(
        `${path}: expected const ${JSON.stringify(resolved.const)}, got ${formatValue(value)}`,
      );
    }
  }

  if (resolved.enum !== undefined) {
    if (!resolved.enum.some((item) => deepEqual(value, item))) {
      throw new ContractViolationError(
        `${path}: value ${formatValue(value)} not in enum ${JSON.stringify(resolved.enum)}`,
      );
    }
  }

  if (typeof value === 'string' && resolved.minLength !== undefined) {
    // Unicode code-point count (matching Python len() and JSON Schema spec), not UTF-16 code units.
    const codePointLength = Array.from(value).length;
    if (codePointLength < resolved.minLength) {
      throw new ContractViolationError(
        `${path}: string length ${codePointLength} < minLength ${resolved.minLength}`,
      );
    }
  }

  const numeric = numericValueOf(value);
  if (numeric !== null) {
    if (resolved.minimum !== undefined && numeric < resolved.minimum) {
      throw new ContractViolationError(
        `${path}: numeric value ${formatValue(value)} < minimum ${resolved.minimum}`,
      );
    }
    if (resolved.maximum !== undefined && numeric > resolved.maximum) {
      throw new ContractViolationError(
        `${path}: numeric value ${formatValue(value)} > maximum ${resolved.maximum}`,
      );
    }
  }

  if (Array.isArray(value) && resolved.minItems !== undefined && value.length < resolved.minItems) {
    throw new ContractViolationError(`${path}: array length ${value.length} < minItems ${resolved.minItems}`);
  }

  if (Array.isArray(value) && resolved.items !== undefined) {
    for (let index = 0; index < value.length; index += 1) {
      validateSchema(value[index], resolved.items, definitions, `${path}[${index}]`);
    }
  }

  if (isPlainObject(value)) {
    const required = resolved.required ?? [];
    for (const field of required) {
      if (!Object.prototype.hasOwnProperty.call(value, field) || value[field] === undefined) {
        throw new ContractViolationError(`${path}: missing required field ${JSON.stringify(field)}`);
      }
    }

    const properties = resolved.properties ?? {};
    const additional = resolved.additionalProperties ?? true;
    for (const [key, fieldValue] of Object.entries(value)) {
      if (Object.prototype.hasOwnProperty.call(properties, key)) {
        validateSchema(fieldValue, properties[key], definitions, `${path}.${key}`);
      } else if (additional === false) {
        throw new ContractViolationError(
          `${path}: unexpected extra field ${JSON.stringify(key)} (additionalProperties=false)`,
        );
      } else if (isPlainObject(additional)) {
        validateSchema(fieldValue, additional as JsonSchema, definitions, `${path}.${key}`);
      }
    }
  }
}

export function validateWsFrame(
  contract: ProtocolContract,
  endpoint: string,
  direction: 'client_to_server' | 'server_to_client',
  frame: unknown,
): void {
  const wsSpec = contract.websockets[endpoint];
  if (!wsSpec) {
    throw new ContractViolationError(`Unknown WebSocket endpoint in contract: ${JSON.stringify(endpoint)}`);
  }
  if (direction !== 'client_to_server' && direction !== 'server_to_client') {
    throw new ContractViolationError(`Invalid WS direction: ${JSON.stringify(direction)}`);
  }
  if (!isPlainObject(frame)) {
    throw new ContractViolationError(
      `${endpoint} ${direction}: frame must be a JSON object, got ${typeLabel(frame)}`,
    );
  }
  const frameType = frame.type;
  if (typeof frameType !== 'string' || !frameType) {
    throw new ContractViolationError(
      `${endpoint} ${direction}: frame missing string 'type' field: ${JSON.stringify(frame)}`,
    );
  }
  const frames = wsSpec[direction];
  if (!Object.prototype.hasOwnProperty.call(frames, frameType)) {
    throw new ContractViolationError(
      `${endpoint} ${direction}: undocumented frame type ${JSON.stringify(frameType)} (allowed: ${JSON.stringify(Object.keys(frames).sort())})`,
    );
  }
  validateSchema(frame, frames[frameType], contract.definitions, `${endpoint}:${direction}:${frameType}`);
}

export function validateWsFrameJson(
  contract: ProtocolContract,
  endpoint: string,
  direction: 'client_to_server' | 'server_to_client',
  rawJson: string,
): unknown {
  const parsed = parseContractJson(rawJson);
  validateWsFrame(contract, endpoint, direction, parsed);
  return parsed;
}

export function validateWsCloseCode(contract: ProtocolContract, endpoint: string, code: number): void {
  const wsSpec = contract.websockets[endpoint];
  if (!wsSpec) {
    throw new ContractViolationError(`Unknown WebSocket endpoint in contract: ${JSON.stringify(endpoint)}`);
  }
  const allowed = Object.keys(wsSpec.close_codes).map((key) => Number(key));
  if (!allowed.includes(code)) {
    throw new ContractViolationError(
      `${endpoint}: undocumented WebSocket close code ${code} (allowed: ${JSON.stringify(allowed.sort((a, b) => a - b))})`,
    );
  }
}

function normalizeMediaType(contentType: string | null | undefined): string | null {
  if (!contentType) return null;
  const normalized = pyStrip(contentType.split(';', 1)[0]).toLowerCase();
  return normalized || null;
}

function isEmptyBody(body: unknown): boolean {
  if (body === null || body === undefined || body === '') return true;
  if (body instanceof Uint8Array && body.byteLength === 0) return true;
  return false;
}

export function validateHttpRequest(
  contract: ProtocolContract,
  method: string,
  pathTemplate: string,
  body: unknown,
): void {
  const key = `${method.toUpperCase()} ${pathTemplate}`;
  const endpoint = contract.http.endpoints[key];
  if (!endpoint) {
    throw new ContractViolationError(`Unknown HTTP endpoint in contract: ${JSON.stringify(key)}`);
  }
  if (!endpoint.request_body) {
    throw new ContractViolationError(`${key}: no JSON request_body schema declared`);
  }
  validateSchema(body, endpoint.request_body, contract.definitions, `${key}:request`);
}

export function validateHttpQuery(
  contract: ProtocolContract,
  method: string,
  pathTemplate: string,
  params: Record<string, unknown> | null | undefined,
): void {
  const key = `${method.toUpperCase()} ${pathTemplate}`;
  const endpoint = contract.http.endpoints[key];
  if (!endpoint) {
    throw new ContractViolationError(`Unknown HTTP endpoint in contract: ${JSON.stringify(key)}`);
  }

  const queryParams = { ...(params ?? {}) };
  const querySpec = endpoint.query ?? {};
  for (const [name, fieldSpec] of Object.entries(querySpec)) {
    if (fieldSpec.required && !(name in queryParams)) {
      throw new ContractViolationError(`${key}:query: missing required query parameter ${JSON.stringify(name)}`);
    }
    if (name in queryParams && queryParams[name] !== undefined && queryParams[name] !== null) {
      const { required: _req, ...fieldSchema } = fieldSpec;
      validateSchema(queryParams[name], fieldSchema, contract.definitions, `${key}:query.${name}`);
    }
  }

  for (const rule of endpoint.query_constraints ?? []) {
    const when = rule.when ?? {};
    if (!Object.entries(when).every(([k, v]) => deepEqual(queryParams[k], v))) {
      continue;
    }
    for (const req of rule.required ?? []) {
      if (!(req in queryParams) || queryParams[req] === null || queryParams[req] === undefined) {
        throw new ContractViolationError(
          `${key}:query: parameter ${JSON.stringify(req)} is required when ${JSON.stringify(when)}`,
        );
      }
    }
    for (const nonEmpty of rule.non_empty ?? []) {
      const val = queryParams[nonEmpty];
      if (typeof val !== 'string' || !pyStrip(val)) {
        throw new ContractViolationError(
          `${key}:query: parameter ${JSON.stringify(nonEmpty)} must be non-empty when ${JSON.stringify(when)}`,
        );
      }
    }
    for (const [paramName, allowedVals] of Object.entries(rule.allowed_values ?? {})) {
      if (paramName in queryParams && queryParams[paramName] !== null && queryParams[paramName] !== undefined) {
        if (!allowedVals.some((item) => deepEqual(queryParams[paramName], item))) {
          throw new ContractViolationError(
            `${key}:query.${paramName}: value ${JSON.stringify(queryParams[paramName])} not allowed when ${JSON.stringify(when)} (allowed: ${JSON.stringify(allowedVals)})`,
          );
        }
      }
    }
    for (const forbidden of rule.forbidden ?? []) {
      if (forbidden in queryParams && queryParams[forbidden] !== null && queryParams[forbidden] !== undefined) {
        throw new ContractViolationError(
          `${key}:query: parameter ${JSON.stringify(forbidden)} is forbidden when ${JSON.stringify(when)}`,
        );
      }
    }
  }
}

export interface ValidateHttpResponseOptions {
  contentType?: string | null;
  headers?: Record<string, string> | null;
}

export function validateHttpResponse(
  contract: ProtocolContract,
  method: string,
  pathTemplate: string,
  statusCode: number,
  body: unknown = null,
  options: ValidateHttpResponseOptions = {},
): void {
  const key = `${method.toUpperCase()} ${pathTemplate}`;
  const endpoint = contract.http.endpoints[key];
  if (!endpoint) {
    throw new ContractViolationError(`Unknown HTTP endpoint in contract: ${JSON.stringify(key)}`);
  }

  let normalizedCt = normalizeMediaType(options.contentType);
  const lowerHeaders: Record<string, string> = {};
  for (const [k, v] of Object.entries(options.headers ?? {})) {
    lowerHeaders[k.toLowerCase()] = String(v);
  }
  if (normalizedCt === null && 'content-type' in lowerHeaders) {
    normalizedCt = normalizeMediaType(lowerHeaders['content-type']);
  }

  const statusKey = String(statusCode);
  const responses = endpoint.responses;
  if (Object.prototype.hasOwnProperty.call(responses, statusKey)) {
    const responseSpec = responses[statusKey];
    const expectedCt = responseSpec.content_type;
    const expectedCts = responseSpec.content_types;

    if (expectedCt === 'empty' || responseSpec.body_empty) {
      if (!isEmptyBody(body)) {
        throw new ContractViolationError(
          `${key} ${statusCode}: expected empty body, got ${JSON.stringify(body)}`,
        );
      }
    }

    if (expectedCt === 'empty') {
      if (normalizedCt !== null && normalizedCt !== 'application/json') {
        throw new ContractViolationError(
          `${key} ${statusCode}: unexpected content-type ${JSON.stringify(options.contentType)} on empty response`,
        );
      }
    } else if (expectedCts !== undefined) {
      const allowedCts = expectedCts.map((ct) => ct.toLowerCase());
      if (normalizedCt === null) {
        throw new ContractViolationError(
          `${key} ${statusCode}: missing content-type (expected one of ${JSON.stringify(allowedCts)})`,
        );
      }
      if (!allowedCts.includes(normalizedCt)) {
        throw new ContractViolationError(
          `${key} ${statusCode}: content-type ${JSON.stringify(normalizedCt)} not in ${JSON.stringify(allowedCts)}`,
        );
      }
    } else if (expectedCt !== undefined) {
      const expectedLower = expectedCt.toLowerCase();
      if (expectedLower !== 'application/json') {
        if (normalizedCt === null) {
          throw new ContractViolationError(
            `${key} ${statusCode}: missing content-type (expected ${JSON.stringify(expectedLower)})`,
          );
        }
        if (normalizedCt !== expectedLower) {
          throw new ContractViolationError(
            `${key} ${statusCode}: expected content-type ${JSON.stringify(expectedLower)}, got ${JSON.stringify(normalizedCt)}`,
          );
        }
      } else if (normalizedCt !== null && normalizedCt !== 'application/json') {
        throw new ContractViolationError(
          `${key} ${statusCode}: expected content-type 'application/json', got ${JSON.stringify(normalizedCt)}`,
        );
      }
    }

    for (const reqHeader of responseSpec.required_headers ?? []) {
      const headerVal = pyStrip(lowerHeaders[reqHeader.toLowerCase()] ?? '');
      if (!headerVal) {
        throw new ContractViolationError(
          `${key} ${statusCode}: missing required response header ${JSON.stringify(reqHeader)}`,
        );
      }
    }

    if (responseSpec.schema !== undefined) {
      validateSchema(body, responseSpec.schema, contract.definitions, `${key}:${statusCode}`);
    }
    return;
  }

  const errorStatuses = new Set<number>([...(endpoint.error_statuses ?? []), 401, 403, 503]);
  if (errorStatuses.has(statusCode)) {
    if (normalizedCt !== null && normalizedCt !== 'application/json') {
      throw new ContractViolationError(
        `${key} ${statusCode}: expected JSON error content-type, got ${JSON.stringify(normalizedCt)}`,
      );
    }
    validateSchema(
      body,
      contract.definitions.http_error_envelope,
      contract.definitions,
      `${key}:${statusCode}:error`,
    );
    return;
  }

  throw new ContractViolationError(
    `${key}: undocumented status code ${statusCode} (documented success=${JSON.stringify(Object.keys(responses).sort())}, errors=${JSON.stringify([...errorStatuses].sort((a, b) => a - b))})`,
  );
}
