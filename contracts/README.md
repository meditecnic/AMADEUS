# AMADEUS Shared Protocol Contract

- **Canonical contract file**: [protocol.v1.json](protocol.v1.json)
- **Single owner**: AMADEUS Backend Protocol Owner (`backend/app/routers/{chat_ws.py,voice_ws.py}`, HTTP routers under `backend/app/routers/`, and `backend/app/main.py`)
- **Status**: Frozen across v0.2 stages 0–1; the v0.2 stage 2 fields and routes below were added by the stage 2 contract PR ([554] D1), ahead of their implementations

## What it covers

1. **`/ws/chat`**: all client→server and server→client frames (both v2 mainline frames and still-supported legacy v1 frames), `status` enums (`dsk`, `state`, `tts`), subprotocol auth, and WebSocket close codes (`1000`, `1012`, `4401`, `4403`, `4409`).
2. **`/ws/voice`**: currently has **no desktop client** in `desktop/src/`. Covers standalone voice frames (`tier="voice"`), shared-session v2 chat passthrough frames (`tier="shared_chat_v2_passthrough"`, emitted when sharing a `session_id` with an authenticated v2 `/ws/chat` session), binary PCM framing, and close codes (`1000`, `1012`, `4401`, `4403`, `4409`).
3. **HTTP API**: all 81 frontend-called HTTP endpoints (8 of them `planned`, see below) (method, path template, query parameters & mode constraints, request body schemas, media types, range/header contracts, and JSON response schemas) plus an inventory of the 8 legacy backend-only endpoints so route completeness stays enforced.

## v0.2 stage 2 additions

- **Capability Manifest**: `GET /api/capabilities?provider_id=&model=` describes, for the conversation's model, whether vision, OCR, web search, web fetch, voice input and sheets are `ready`, done `via` another service, `off` or `unavailable`, and `sends_to` lists, in order, every outside service a request of that kind may reach (for `web_search`, every configured service it can fall back to; `[]` when nothing leaves the machine), with a `gate` saying whether the model's own support was verified. `model_supports` comes from the public model catalog (`source: models_dev`) or is `unknown`; nothing is hard-coded per vendor.
- **Attachments**: uploaded per conversation (`POST /api/conversations/{id}/attachments`, raw body with its media type, `name` in the query, optional `kind=paste` for a long paste kept as a text file), referenced from `chat.send` by `attachment_ids` (`content` may then be empty, never otherwise), shown in history as `attachments`. A missing file reads as `available: false`, never an error for the whole conversation.
- **Sheets**: `turn.completed` and history messages carry `sheets` (`code`, `table`, `math`, `diagram`, `sources`). Web results are stored once, as a `sources` sheet marked `untrusted: true`: shown to the user, never fed back as a system message or written to memory.
- **Web search order**: `search_settings_snapshot.order` lists the free pool in the order it is tried; a service whose allowance is spent is passed over until `resets_at`. After the pool: the model's own search only if `model_native_paid_fallback` is on, then no web. Tavily's keyless mode (`keyless_fallback`, scope `no_key_only`) and DeepSeek search (`deepseek_search_fallback`) are separate switches, all off by default, each naming where the query goes. Tavily and Firecrawl spend one allowance on search and fetch (`shared_allowance: true`): both lines show the same count, and a spent answer stops both. The protocol v1 search fields stay as aliases: `active_provider`/`provider` name whichever of Tavily and Firecrawl comes first in `order`, `PATCH` with `active_provider` moves it ahead of the other, and the credential `PUT`/`DELETE` answer `provider` and `configured` for the service they changed.
- **Voice input**: a transcript is a preview (`stt.final.preview_id`); it changes nothing until the user sends it, and `chat.send.voice_preview_id` is what applies it to the turn.
- **Usage**: `usage_group` is keyed by provider, model and `purpose` (`chat`, `background`, `search`, `fetch`, `ocr`, `asr`), with `billing_tier`, `pages` and `duration_seconds` beside the token counts.
- **Backups**: `POST /api/data/backups/clear-automatic` answers `cleared`, `kept` with why (`pending_restore`, `pending_upgrade`, `rescue` for a pre-restore backup still holding a damaged store's original, `manual`) and `failed`; `DELETE /api/data/backups/{backup_id}` refuses the backup an unfinished upgrade still needs with `upgrade_pending`.
- **`"availability": "planned"`**: the backend has the route but answers `501 {"detail": {"code": "not_open"}}` until the ability lands (that PR drops the mark); `dev-mock` answers with the 2xx shape so the UI can be built against it. The backend contract test checks both halves.

## Validation

- **Backend (Python)**: `backend/tests/contract_validator.py` and `backend/tests/test_protocol_contract.py` validate live FastAPI WebSocket frames, close codes, route tables, and HTTP responses against `contracts/protocol.v1.json` with zero third-party validator dependencies.
- **Shared frame sequences**: [sequences.v1.json](sequences.v1.json) lists `/ws/chat` sequences (sends after a failed switch, the length limit, per-identity queueing, erasure conflicts) that `backend/tests/test_shared_sequences.py` and `desktop/src/dev-mock/sequences.test.ts` both replay, so the backend and `dev-mock` answer them alike.
- **Frontend / `dev-mock` (TypeScript)**: `contracts/protocol.v1.json` is plain UTF-8 JSON using a standard JSON Schema subset (`type`, `const`, `enum`, `required`, `properties`, `additionalProperties`, `items`, `$ref`, `oneOf`, `minimum`, `minLength`, `minItems`) so Node/Vitest/TypeScript can import or `JSON.parse` it directly to validate `desktop/src/dev-mock/` scenarios and responses.

## Change policy

Update `contracts/protocol.v1.json` first whenever any wire frame, status enum, close code, or frontend HTTP endpoint changes. Both backend black-box contract tests and desktop `dev-mock` contract checks must pass before merging.
