# `smash-one-second` (砸一秒) — Turn-Pipeline & Streaming Fuzzer

## Goal

Ensure the AMADEUS chat, turn-pipeline, streaming, voice, and memory pipeline never mixes, drops, or duplicates messages, subtitles, audio, sources, or state across arbitrary user, network, and provider chaos.

## Guardrails

- `trial/which` stays `live` (budget `0`).
- Never pass `--real`, never invoke real LLMs, TTS, or web-search APIs, and never touch real user databases.
- Every run uses an isolated temporary `AMADEUS_DATA_DIR` with `AMADEUS_DB_PATH` unset and `AMADEUS_CREDENTIAL_BACKEND=memory`, running in-process ASGI/WebSocket against the real FastAPI app lifespan (never binding port `8000`).
- Any bug reproduced on `main` is fixed in a separate clean draft PR branched from latest `main` containing only that fix and a black-box regression test (red before fix, green after). This progress branch targeting `claude/long-run-base` tracks fuzzer harness progress and reproductions only and is not meant for `main`.

## Architecture (Rounds 1–2)

- `trial/smash_one_second/providers.py` — Configurable deterministic fake **model**, **translation**, **TTS**, and **search** providers. Each provider supports per-action fault injection: `ok`, `slow` (event/gate-controlled, no fixed sleeps), `error` (including mid-stream cutoff), `stall` (token-bound gate across model/search/translation/TTS until cancelled or released), and `reorder` (micro-chunked streams and out-of-order concurrent translation/TTS/search callbacks). `complete_json` emits deterministic token-tagged memory observations for `memory_v11` isolation checks.
- `trial/smash_one_second/actions.py` — Deterministic seeded sequence generator (`--fault-rate` configurable) covering all **14 actions**:
  1. `send`
  2. `rapid_send`
  3. `stop` (mid-model, mid-search, mid-translation, mid-TTS)
  4. `send_while_speaking` (mid-model, mid-search, mid-translation, mid-TTS)
  5. `regenerate` (idle or `while_speaking`, interrupted by `stop`, `switch_conversation`, or `delete`)
  6. `switch_conversation` (mid-phase fault races)
  7. `switch_worldline` (mid-phase fault races)
  8. `switch_identity` (mid-phase fault races)
  9. `disconnect_reconnect` (mid-phase fault races)
  10. `takeover_ws` (concurrent second `/ws/chat` client lease takeover while streaming/searching/translating/synthesizing)
  11. `resend_same_send_id`
  12. `delete_speaking_turn` (with optional attachments and search sources across `delete`/`forget`/`truncate`)
  13. `attachments` (paired with `close_and_reopen` before or after send)
  14. `close_and_reopen` (mid-phase fault races and `use_search=true` + translation/TTS fault persistence checks)
- `trial/smash_one_second/harness.py` — Real FastAPI + `/ws/chat` + HTTP execution harness and 5-invariant oracle:
  1. **INV1 (At-most-once storage & reply)**: Every user message is stored at most once and answered at most once.
  2. **INV2 (Silence after cancel/replace & lease takeover)**: Cancelled turns emit no further `segment.text`, `segment.translation`, or `segment.audio`; displaced WebSockets close and receive no post-takeover/post-close chunks.
  3. **INV3 (Stored == emitted & sources preserved)**: Persisted assistant text and translations match emitted frames, and web-search replies keep their `sources` sheet in persisted history even under translation/TTS faults and `close_and_reopen`.
  4. **INV4 (Identity & worldline isolation)**: `steins_gate` vs `beta` and `okabe` vs `self` cannot see each other's messages, conversations, streamed frames, or persisted `memory.sqlite3` rows (`memory_observations`, `memory_ingest_jobs`, `stable_facts`, `experiences`, `memory_diaries`, `episodic_memories`, `core_facts`).
  5. **INV5 (Clean settle & DB integrity)**: No stuck active turn state or busy/sealed conversation slots remain after settle, no 5xx responses on `regenerate`, and SQLite `PRAGMA integrity_check` passes on every `.sqlite3` file in `AMADEUS_DATA_DIR`.
- `trial/smash_one_second/shrinker.py` — Automatic sequence shrinker (delta-debugging `ddmin` + greedy removal + fault simplification to `ok`) saving minimal repro JSONs under `trial/smash_one_second/repros/`.
- `trial/smash_one_second/fuzzer.py` / `__main__.py` — CLI runner (`--seed`, `--sequences`, `--steps`, `--fault-rate`, `--ignore-known-defects`, `--known-defect`, `--replay`, `--repro-dir`, `--no-shrink`, `--json`). `--replay` never filters known defects so saved repros always fail cleanly until fixed.
- `trial/smash_one_second/test_fuzzer_smoke.py` — Fast pytest self-test verifying `trial/which`, deterministic generator, real-server harness across Round 1 & Round 2 actions/fault modes, exact known-defect filtering vs `--replay`, and shrinker.

## How to Run & Replay

```bash
# Run fast self-test
PYTHONPATH=. python -m pytest trial/smash_one_second/test_fuzzer_smoke.py -v

# Run Round 2 escalated sweep (filtering already-recorded known INV1 implicit-conv resend)
PYTHONPATH=. python -m trial.smash_one_second --seed 101 --sequences 30 --steps 16 --fault-rate 0.70 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 131 --sequences 20 --steps 18 --fault-rate 0.70 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 151 --sequences 20 --steps 18 --fault-rate 0.70 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 171 --sequences 17 --steps 18 --fault-rate 0.70 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 188 --sequences 17 --steps 20 --fault-rate 0.70 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 205 --sequences 16 --steps 20 --fault-rate 0.70 --ignore-known-defects

# Replay the Round 1 minimal reproduction (unfiltered; fails until fixed)
PYTHONPATH=. python -m trial.smash_one_second --replay trial/smash_one_second/repros/inv1_duplicate_user_message_seed60.json
```

## Where it stands (Round 2)

- **Tracking**:
  - `origin/main`: `de722a552ca795189d7b67fcade799ad1c84986e`
  - `origin/claude/737-face-to-face`: `0d2eda15ef804cdb1e99019a9d5fdee83f01a3b7` (unchanged from Round 1; current `claude/long-run-base` tip)
- **Cumulative Sweep Results (Rounds 1 + 2)**:
  - **Round 1**: 60 sequences (seeds `1..60`, 12 steps) — 1 distinct defect discovered (`INV1_DUPLICATE_USER_MESSAGE` on seed `60`).
  - **Round 2 (progress branch)**: **120 sequences** at **16–20 steps** each (seeds `101..130` @ 16 steps, `131..187` @ 18 steps, `188..220` @ 20 steps; `--fault-rate 0.70 --ignore-known-defects`) — **120/120 passed** for novel defects (**13 known-defect hits filtered** for `inv1_implicit_conv_resend`, **0 new distinct defects**).
  - **Round 2 (`origin/claude/737-face-to-face` `0d2eda15` parity sweep via detached worktree)**: **30 sequences** at **16 steps** (seeds `301..330`; `--fault-rate 0.70 --ignore-known-defects`) — **30/30 passed** for novel defects (**3 known-defect hits filtered**, **0 new distinct defects**).
  - **Consecutive clean sequences since last new defect**: **150** (120 on progress branch + 30 on `origin/claude/737-face-to-face`).
  - **Total distinct defects recorded: 1**
    1. **`INV1_DUPLICATE_USER_MESSAGE`** — `trial/smash_one_second/repros/inv1_duplicate_user_message_seed60.json` (shrunk `12 -> 2` steps, all fault modes simplified to `ok`).
       - **Trigger**: `chat.send` carrying a `send_id` without an explicit `conversation_id` (implicit foreground conversation in `history` mode), retried with the same `send_id` after `disconnect_reconnect`.
       - **Observed**: User message is stored twice (rows `1` and `3`) and answered twice because `backend/app/routers/chat_ws.py` (`chat_send`, lines 529–536) omits `send_id=send_id` on the implicit-conversation `self.enqueue(...)` and `self.send_from_draft(...)` paths.
       - **Reproduces on `origin/claude/737-face-to-face` (`0d2eda15`)**: Yes.
       - **Reproduces on `origin/main` (`de722a55`)**: Yes (verified via detached worktree).
       - **Fix PR status**: Deferred while shared fix PR cap is 3/3 full (`#376`, `#377`, `#378`).
- **Next 1–3 steps**:
  1. Once a slot opens under the shared 3-PR fix cap against `main`, open a separate clean draft fix PR for `INV1_DUPLICATE_USER_MESSAGE` (`backend/app/routers/chat_ws.py`) with a black-box regression test (red before fix, green after).
  2. Escalate Round 3 with concurrent HTTP + WS races (e.g., `runtime.update` / provider switch mid-turn, concurrent `truncate`/`regenerate` from two HTTP requests, and `drawn_sheets` / `sources` mid-stream cancellation).
  3. Re-fuzz whenever `origin/claude/737-face-to-face` or `origin/main` advances past `0d2eda15` / `de722a55`.
