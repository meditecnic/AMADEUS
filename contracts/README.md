# AMADEUS Shared Protocol Contract

- **Canonical contract file**: [protocol.v1.json](protocol.v1.json)
- **Single owner**: AMADEUS Backend Protocol Owner (`backend/app/routers/{chat_ws.py,voice_ws.py}`, HTTP routers under `backend/app/routers/`, and `backend/app/main.py`)
- **Status**: Frozen across v0.2 stages 0–1 (behavior-preserving refactors keep the wire contract unchanged; v0.2 stage 2 capability fields land in a dedicated contract PR first)

## What it covers

1. **`/ws/chat`**: all client→server and server→client frames (both v2 mainline frames and still-supported legacy v1 frames), `status` enums (`dsk`, `state`, `tts`), subprotocol auth, and WebSocket close codes (`1000`, `1012`, `4401`, `4403`, `4409`).
2. **`/ws/voice`**: bidirectional JSON frames (`auth`, `voice.*`, `stt.*`, `llm.text`, `audio.format`, `pong`, plus pass-through `status`/`translation`/`error`), binary PCM framing, and close codes.
3. **HTTP API**: all 70 frontend-called HTTP endpoints (method, path template, query parameters, request body schemas, and JSON response schemas) plus an inventory of the 8 legacy backend-only endpoints so route completeness stays enforced.

## Validation

- **Backend (Python)**: `backend/tests/contract_validator.py` and `backend/tests/test_protocol_contract.py` validate live FastAPI WebSocket frames, close codes, route tables, and HTTP responses against `contracts/protocol.v1.json` with zero third-party validator dependencies.
- **Frontend / `dev-mock` (TypeScript)**: `contracts/protocol.v1.json` is plain UTF-8 JSON using a standard JSON Schema subset (`type`, `const`, `enum`, `required`, `properties`, `additionalProperties`, `items`, `$ref`, `minimum`, `minLength`) so Node/Vitest/TypeScript can import or `JSON.parse` it directly to validate `desktop/src/dev-mock/` scenarios and responses.

## Change policy

Update `contracts/protocol.v1.json` first whenever any wire frame, status enum, close code, or frontend HTTP endpoint changes. Both backend black-box contract tests and desktop `dev-mock` contract checks must pass before merging.
