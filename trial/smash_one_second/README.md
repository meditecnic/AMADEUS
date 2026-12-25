# `smash-one-second` (砸一秒) — Turn-Pipeline & Streaming Fuzzer

## Goal

Ensure the AMADEUS chat, turn-pipeline, streaming, voice, and memory pipeline never mixes, drops, or duplicates messages, subtitles, audio, sources, or state across arbitrary user, network, and provider chaos.

## Guardrails

- `trial/which` stays `live` (budget `0`).
- Never pass `--real`, never invoke real LLMs, TTS, or web-search APIs, and never touch real user databases.
- Every run uses an isolated temporary `AMADEUS_DATA_DIR` with `AMADEUS_DB_PATH` unset and `AMADEUS_CREDENTIAL_BACKEND=memory`, running in-process ASGI/WebSocket against the real FastAPI app lifespan (never binding port `8000`).
- Any bug reproduced on `main` is fixed in a separate clean draft PR branched from latest `main` containing only that fix and a black-box regression test (red before fix, green after). This progress branch targeting `claude/long-run-base` tracks fuzzer harness progress and reproductions only and is not meant for `main`.

## Architecture (Implemented in Round 1)

- `trial/smash_one_second/providers.py` — Configurable deterministic fake **model**, **translation**, **TTS**, and **search** providers. Each provider supports per-action fault injection: `ok`, `slow` (event/gate-controlled, no fixed sleeps), `error` (including mid-stream cutoff), `stall` (until cancelled or settled), and `reorder` (micro-chunked streams and out-of-order concurrent translation/TTS/search callbacks).
- `trial/smash_one_second/actions.py` — Deterministic seeded sequence generator covering all **13 actions**:
  1. `send`
  2. `rapid_send`
  3. `stop`
  4. `send_while_speaking`
  5. `regenerate`
  6. `switch_conversation`
  7. `switch_worldline`
  8. `switch_identity`
  9. `disconnect_reconnect`
  10. `resend_same_send_id`
  11. `delete_speaking_turn`
  12. `attachments`
  13. `close_and_reopen`
- `trial/smash_one_second/harness.py` — Real FastAPI + `/ws/chat` + HTTP execution harness and 5-invariant oracle:
  1. **INV1 (At-most-once storage & reply)**: Every user message is stored at most once and answered at most once.
  2. **INV2 (Silence after cancel/replace)**: Cancelled turns emit no further `segment.text`, `segment.translation`, or `segment.audio`.
  3. **INV3 (Stored == emitted & sources preserved)**: Persisted assistant text and translations match emitted frames, and web-search replies keep their `sources` sheet in persisted history.
  4. **INV4 (Identity & worldline isolation)**: `steins_gate` vs `beta` and `okabe` vs `self` cannot see each other's messages, conversations, or streamed frames.
  5. **INV5 (Clean settle & DB integrity)**: No stuck active turn state or busy/sealed conversation slots remain after settle, and SQLite `PRAGMA integrity_check` passes on every `.sqlite3` file in `AMADEUS_DATA_DIR`.
- `trial/smash_one_second/shrinker.py` — Automatic sequence shrinker (delta-debugging `ddmin` + greedy removal + fault simplification to `ok`) saving minimal repro JSONs under `trial/smash_one_second/repros/`.
- `trial/smash_one_second/fuzzer.py` / `__main__.py` — CLI runner (`--seed`, `--sequences`, `--steps`, `--replay`, `--repro-dir`, `--no-shrink`, `--json`).
- `trial/smash_one_second/test_fuzzer_smoke.py` — Fast pytest self-test verifying `trial/which`, deterministic generator, real-server harness across fault modes, and shrinker.

## How to Run & Replay

```bash
# Run fast self-test
PYTHONPATH=. python -m pytest trial/smash_one_second/test_fuzzer_smoke.py -v

# Run a seeded fuzzing sweep (example: 25 sequences of 12 steps starting at seed 1)
PYTHONPATH=. python -m trial.smash_one_second --seed 1 --sequences 25 --steps 12

# Replay the Round 1 minimal reproduction
PYTHONPATH=. python -m trial.smash_one_second --replay trial/smash_one_second/repros/inv1_duplicate_user_message_seed60.json
```

## Where it stands (Round 1)

- **Tracking**:
  - `origin/main`: `de722a552ca795189d7b67fcade799ad1c84986e`
  - `origin/claude/737-face-to-face`: `0d2eda15ef804cdb1e99019a9d5fdee83f01a3b7` (current `claude/long-run-base` tip)
- **Round 1 Sweep Results**:
  - Ran **60 sequences** total (seeds `1..50` at 12 steps each = 50/50 passed; then expanded `resend_same_send_id` to include implicit-conversation and post-reopen retries and ran seeds `51..60` at 12 steps each = 9/10 passed, 1 failure).
  - **Distinct defects found: 1**
    1. **`INV1_DUPLICATE_USER_MESSAGE`** — `trial/smash_one_second/repros/inv1_duplicate_user_message_seed60.json` (shrunk `12 -> 2` steps, all fault modes simplified to `ok`).
       - **Trigger**: `chat.send` carrying a `send_id` without an explicit `conversation_id` (implicit foreground conversation in `history` mode), retried with the same `send_id` after `disconnect_reconnect`.
       - **Observed**: User message is stored twice (rows `1` and `3`) and answered twice because `backend/app/routers/chat_ws.py` (`chat_send`) omits `send_id=send_id` on the implicit-conversation `self.enqueue(...)` and `self.send_from_draft(...)` paths (lines 530–536).
       - **Reproduces on `origin/claude/737-face-to-face` (`0d2eda15`)**: Yes.
       - **Reproduces on `origin/main` (`de722a55`)**: Yes (verified via detached worktree).
- **Next 1–3 steps**:
  1. Open a separate clean draft fix PR against `main` for the implicit-conversation `send_id` drop in `backend/app/routers/chat_ws.py` with a black-box regression test (red before fix, green after).
  2. Expand Round 2 fuzzing sweeps (higher step counts, concurrent dual-WS lease takeover, mid-search cancellation, and regenerate-while-erasing races).
  3. Add memory-table (`memory.sqlite3`) isolation assertions across `okabe`/`self` and `steins_gate`/`beta` after memory jobs run.
