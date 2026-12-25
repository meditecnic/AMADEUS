# `smash-one-second` (砸一秒) — Turn-Pipeline & Streaming Fuzzer

## Goal

Ensure the AMADEUS chat, turn-pipeline, streaming, voice, and memory pipeline never mixes, drops, or duplicates messages, subtitles, audio, sources, or state across arbitrary user, network, and provider chaos.

## Guardrails

- `trial/which` stays `live` (budget `0`).
- Never pass `--real`, never invoke real LLMs, TTS, or web-search APIs, and never touch real user databases.
- Every run uses an isolated temporary `AMADEUS_DATA_DIR` with `AMADEUS_DB_PATH` unset and binds only to loopback on a dynamic ephemeral port (never port `8000`).
- Any bug reproduced on `main` is fixed in a separate clean draft PR branched from latest `main` containing only that fix and a black-box regression test (red before fix, green after). This progress branch targeting `claude/long-run-base` tracks fuzzer harness progress and reproductions only and is not meant for `main`.

## Planned Fuzzer Architecture

- **Real FastAPI server**: Runs the actual AMADEUS backend (`app.main:app`) over HTTP and `/ws/chat` against an isolated temporary `AMADEUS_DATA_DIR` with real SQLite WAL databases (`history.sqlite3`, `memory.sqlite3`, `control.sqlite3`).
- **Configurable fake providers**: Deterministic, scriptable fake implementations for:
  - Main LLM provider
  - Translation / subtitle provider
  - TTS provider
  - Web search / fetch provider
  Each fake provider supports fault injection: slowdown, error, stall, and out-of-order / reordered chunks or callbacks.
- **Fixed-seed replayable runner**: Every fuzzing run is driven by a single integer seed and produces a deterministic, replayable action + fault trace so any failure can be re-run identically from the command line.
- **Automatic sequence shrinking**: When an invariant fails, the runner automatically shrinks the failing action sequence and fault schedule to a minimal reproduction before reporting it.

## Planned Action Alphabet

The fuzzer generates and interleaves sequences drawn from:

1. `send` — send a normal user message.
2. `rapid_send` — send multiple user messages back-to-back without waiting for completion.
3. `stop` — cancel an in-flight turn mid-stream or mid-tool-call.
4. `send_while_speaking` — send a new message while the assistant is still streaming text/subtitles/audio.
5. `regenerate` — regenerate the latest assistant reply.
6. `switch_conversation` — switch foreground to another conversation (including mid-stream).
7. `switch_worldline` — switch between `sg` and `beta` worldlines (including mid-stream).
8. `switch_identity` — switch between `okabe` and `self` identities.
9. `disconnect_reconnect` — drop the WebSocket connection abruptly and reconnect (including mid-stream).
10. `resend_same_send_id` — retry `chat.send` with a previously used `send_id` to test idempotency.
11. `delete_speaking_turn` — delete or truncate a conversation/turn while it is actively speaking or streaming.
12. `attachments` — send turns with attached files/documents and verify isolation under chaos.
13. `close_and_reopen` — cleanly (or abruptly) close and restart the backend server against the same `AMADEUS_DATA_DIR`, then reconnect and verify persisted state.

## Planned Invariants

Checked continuously during streaming and after each run settles:

1. **At-most-once storage & reply**: Every accepted user message is stored once and answered at most once (including across `resend_same_send_id`, `rapid_send`, and reconnects).
2. **Strict cancellation & replacement silence**: Once a turn is cancelled (`stop`), deleted (`delete_speaking_turn`), or replaced, it emits no further text deltas, subtitles, or audio frames.
3. **Stored == emitted & sources preserved**: After settling, persisted assistant text, subtitles, sheets, and web sources in SQLite match what was emitted over `/ws/chat`, and sources are never dropped or attached to the wrong turn.
4. **Identity & worldline isolation**: `sg` vs `beta` databases and `okabe` vs `self` conversations, memories, and streamed frames never leak across boundaries.
5. **Clean settle & database integrity**: No stuck spinners or leaked in-flight turn states remain after settling, and SQLite `PRAGMA integrity_check` passes on every database file in `AMADEUS_DATA_DIR`.

## Current Status (Round 0 Bootstrap)

- **Tracking**:
  - `main`: `de722a55`
  - `claude/737-face-to-face`: `0d2eda15` (current `claude/long-run-base` tip)
- **Completed in Round 0**:
  - Created the progress branch from `origin/claude/long-run-base`.
  - Verified `trial/which` is `live` (budget `0`).
  - Documented the harness architecture, action alphabet, and invariant contract here.
- **Next Steps**:
  1. **Round 1**: Implement the minimal real-FastAPI + fake-provider harness skeleton (deterministic seed runner, isolated `AMADEUS_DATA_DIR`, core `send` / `stop` / `rapid_send` / `disconnect_reconnect` actions, and settle + `PRAGMA integrity_check` invariants).
  2. **Round 2**: Expand fault injection (slowdown, error, stall, reorder across model/translation/TTS/search), full action alphabet (`switch_*`, `regenerate`, `resend_same_send_id`, `delete_speaking_turn`, `attachments`, `close_and_reopen`), and automatic sequence shrinking.
  3. **Round 3**: Run sustained seeded sweeps, triage any invariant violations, and open clean single-bug draft fix PRs against `main` for any reproduced defects.
