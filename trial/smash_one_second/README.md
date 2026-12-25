# `smash-one-second` (砸一秒) — Turn-Pipeline & Streaming Fuzzer

## Goal

Ensure the AMADEUS chat, turn-pipeline, streaming, voice, and memory pipeline never mixes, drops, or duplicates messages, subtitles, audio, sources, or state across arbitrary user, network, and provider chaos.

## Guardrails

- `trial/which` stays `live` (budget `0`).
- Never pass `--real`, never invoke real LLMs, TTS, or web-search APIs, and never touch real user databases.
- Every run uses an isolated temporary `AMADEUS_DATA_DIR` with `AMADEUS_DB_PATH` unset and `AMADEUS_CREDENTIAL_BACKEND=memory`, running in-process ASGI/WebSocket against the real FastAPI app lifespan (never binding port `8000`).
- Any bug reproduced on `main` is fixed in a separate clean draft PR branched from latest `main` containing only that fix and a black-box regression test (red before fix, green after). This progress branch targeting `claude/long-run-base` tracks fuzzer harness progress and reproductions only and is not meant for `main`.

## Architecture (Rounds 1–5)

- `trial/smash_one_second/providers.py` — Configurable deterministic fake **model**, **translation**, **TTS**, and **search** providers. Each provider supports per-action fault injection: `ok`, `slow` (event/gate-controlled, no fixed sleeps), `error` (including mid-stream cutoff), `stall` (token-bound gate across model/search/translation/TTS until cancelled or released), and `reorder` (micro-chunked streams and out-of-order concurrent translation/TTS/search callbacks), plus configurable 2- or 3-sentence streaming for cut-in testing. `complete_json` emits deterministic token-tagged memory observations for `memory_v11` isolation checks, and `model_calls` records whether any cut-in note leaked into a `system` prompt.
- `trial/smash_one_second/actions.py` — Deterministic seeded sequence generator (`--fault-rate` configurable) covering all **23 actions**:
  1. `send`
  2. `rapid_send`
  3. `prestart_burst` (zero-delay back-to-back `chat.send` bursts with distinct or identical `send_id` before `turn.started`, plus zero-delay `turn.cancel`/`voice.stop` racing with `chat.send` and `POST /regenerate`)
  4. `stop` (mid-model, mid-search, mid-translation, mid-TTS)
  5. `send_while_speaking` (mid-model, mid-search, mid-translation, mid-TTS)
  6. `regenerate` (idle or `while_speaking`, interrupted by `stop`, `switch_conversation`, `delete`, or `truncate`)
  7. `switch_conversation` (mid-phase fault races)
  8. `switch_worldline` (mid-phase fault races)
  9. `switch_identity` (mid-phase fault races)
  10. `disconnect_reconnect` (mid-phase fault races)
  11. `takeover_ws` (concurrent second `/ws/chat` client lease takeover while streaming/searching/translating/synthesizing)
  12. `resend_same_send_id` (`immediate`, `mid_stream`, `after_reconnect`, `after_reopen`, and `after_reopen_mid_stream` across full server lifespan restarts)
  13. `delete_speaking_turn` (with optional attachments and search sources across `delete`/`forget`/`truncate`)
  14. `mid_turn_truncate` (partial or full `POST /truncate`, `delete`, or `forget` mid-stream or mid-regenerate, verifying post-truncate silence `INV2_EMIT_AFTER_TRUNCATE` and `stored == emitted` on surviving turns)
  15. `interrupt_translation_tts` (combining `translation="reorder"|"error"` + `tts="stall"|"reorder"|"error"` with `switch_conversation`, `switch_worldline`, `switch_identity`, and `takeover_ws`)
  16. `draft_switch_race` (fresh message sent from `draft` mode with no prior `conversation_id` and fresh `send_id`, raced with `switch_worldline`, `switch_identity`, or `disconnect_reconnect` pre-start or mid-stream, verifying at-most-once storage/reply and zero leakage into the switched worldline/identity)
  17. `takeover_chain` (chained triple-WS lease takeover: Socket A streaming -> Socket B takes over and streams -> Socket C takes over mid-stream, verifying both displaced sockets close cleanly with zero leaked post-takeover frames and `stored == emitted`)
  18. `search_attach_regen_reopen` (attachment + `use_search=true` under translation/TTS faults -> verify `sources` sheet persisted -> `regenerate` -> mid-stream `stop` -> full `close_and_reopen`, verifying sources persistence, no stuck active turn, and SQLite integrity)
  19. `attachments` (paired with `close_and_reopen` before or after send)
  20. `close_and_reopen` (mid-phase fault races and `use_search=true` + translation/TTS fault persistence checks)
  21. `cut_in_reply` (mid-reply cut-in via `chat.send` with `cut` payload or `turn.cancel` + `cut` across `pre_segment`/`seg_1`/`seg_2`/`completed`, `said`/`heard` variants, explicit/implicit conversation, `send_id` present/absent, and invalid cut payload refusal)
  22. `cut_in_rapid_chain` (2–3 back-to-back mid-reply cut-ins in rapid succession under provider faults)
  23. `cut_in_race` (mid-reply cut-in raced against all 10 follow-up races: `stop`, `delete_speaking_turn`, `mid_turn_truncate`, `regenerate`, `switch_conversation`, `switch_worldline`, `switch_identity`, `takeover_ws`, `disconnect_reconnect`, and `close_and_reopen`)
- `trial/smash_one_second/harness.py` — Real FastAPI + `/ws/chat` + HTTP execution harness and 5-invariant oracle (with dynamic cut-in capability detection via `app.services.reply_cut` for backwards compatibility against branches without cut-in):
  1. **INV1 (At-most-once storage & reply)**: Every user message is stored at most once and answered at most once (including across draft-promotion races, cut-ins `INV1_CUT_IN_LOST_USER_MESSAGE`, and full server lifespan restarts with explicit `conversation_id` + `send_id`).
  2. **INV2 (Silence after cancel/replace, cut-in, truncate & lease takeover)**: Cancelled or cut-in turns emit no further `segment.ready`, `segment.text`, `segment.translation`, or `segment.audio` (`INV2_EMIT_AFTER_CUT_IN`); HTTP 200 `truncate` emits no further chunks (`INV2_EMIT_AFTER_TRUNCATE`); displaced WebSockets (single or chained A->B->C takeover) close and receive no post-takeover/post-close chunks.
  3. **INV3 (Stored == emitted, cut-in prefix & sources preserved)**: Persisted assistant text and translations match emitted frames (including surviving turns after partial truncation); cut-in assistant rows persist only the spoken prefix with valid `ending`/`cut` metadata and no unspoken tail (`INV3_CUT_IN_UNSPOKEN_TAIL`, `INV3_CUT_IN_STORED_MISMATCH`, `INV3_CUT_IN_METADATA_CORRUPT`, `INV3_CUT_IN_BAD_PAYLOAD_ACCEPTED`); web-search replies keep their `sources` sheet in persisted history even under attachments, translation/TTS faults, and `close_and_reopen`.
  4. **INV4 (Identity, worldline & prompt isolation)**: `steins_gate` vs `beta` and `okabe` vs `self` cannot see each other's messages, conversations, streamed frames, or persisted `memory.sqlite3` rows (`memory_observations`, `memory_ingest_jobs`, `stable_facts`, `experiences`, `memory_diaries`, `episodic_memories`, `core_facts`); cut-in notes never leak into `system` prompts (`INV4_CUT_NOTE_IN_SYSTEM`).
  5. **INV5 (Clean settle & DB integrity)**: No stuck active turn state or busy/sealed conversation slots remain after settle, no 5xx responses on `regenerate` or `truncate`, and SQLite `PRAGMA integrity_check` passes on every `.sqlite3` file in `AMADEUS_DATA_DIR`.
- `trial/smash_one_second/shrinker.py` — Automatic sequence shrinker (delta-debugging `ddmin` + greedy removal + fault simplification to `ok`) saving minimal repro JSONs under `trial/smash_one_second/repros/`.
- `trial/smash_one_second/fuzzer.py` / `__main__.py` — CLI runner (`--seed`, `--sequences`, `--steps`, `--fault-rate`, `--ignore-known-defects`, `--known-defect`, `--replay`, `--repro-dir`, `--no-shrink`, `--json`). `--replay` never filters known defects so saved repros always fail cleanly until fixed.
- `trial/smash_one_second/test_fuzzer_smoke.py` — Fast pytest self-test (9 tests) verifying `trial/which`, deterministic generator across all 23 actions, real-server harness across Rounds 1–5 actions/fault modes and cut-in races, exact known-defect filtering vs `--replay`, and shrinker.

## How to Run & Replay

```bash
# Run fast self-test (9 tests)
PYTHONPATH=. python -m pytest trial/smash_one_second/test_fuzzer_smoke.py -v

# Run Round 5 escalated sweeps (fault-rate 0.85, filtering known INV1 implicit-conv resend)
# On origin/claude/737-face-to-face (150 sequences, 24-32 steps):
PYTHONPATH=. python -m trial.smash_one_second --seed 3001 --sequences 50 --steps 24 --fault-rate 0.85 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 3051 --sequences 50 --steps 28 --fault-rate 0.85 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 3101 --sequences 50 --steps 32 --fault-rate 0.85 --ignore-known-defects

# On progress branch / origin/main parity sweeps (50 sequences each, 28 steps):
PYTHONPATH=. python -m trial.smash_one_second --seed 3201 --sequences 50 --steps 28 --fault-rate 0.85 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 3301 --sequences 50 --steps 28 --fault-rate 0.85 --ignore-known-defects

# Replay the Round 1 minimal reproduction (unfiltered; fails until fixed)
PYTHONPATH=. python -m trial.smash_one_second --replay trial/smash_one_second/repros/inv1_duplicate_user_message_seed60.json
```

## Where it stands (Round 5)

- **Tracking**:
  - `origin/main`: `aebdb4e264df01787b3368fd1e6015c6cdc001ad` (`Merge pull request #380 from meditecnic/claude/memory-page-words`; `#376`, `#377`, `#378` now merged)
  - `origin/claude/737-face-to-face`: `a815438dd7ed5d79c0ae6f847d224dfd52f60c05` (`Merge claude/737-cut-in`)
- **Cumulative Sweep Results (Rounds 1–5 — 935 total sequences)**:
  - **Round 1**: 60 sequences (seeds `1..60`, 12 steps) — 1 distinct defect discovered (`INV1_DUPLICATE_USER_MESSAGE` on seed `60`).
  - **Round 2**: 150 sequences (120 on progress branch at 16–20 steps + 30 on `origin/claude/737-face-to-face` at 16 steps; `--fault-rate 0.70 --ignore-known-defects`) — **150/150 passed** for novel defects (**16 known-defect hits filtered**, **0 new distinct defects**).
  - **Round 3**: 200 sequences (150 on progress branch at 24–28 steps + 50 on `origin/claude/737-face-to-face` at 24 steps; `--fault-rate 0.80 --ignore-known-defects`) — **200/200 passed** for novel defects (**24 known-defect hits filtered**, **0 new distinct defects**).
  - **Round 4**: 275 sequences (200 on progress branch at 32–36 steps + 50 on `origin/claude/737-face-to-face` `0d2eda15` at 32 steps + 25 on `origin/main` `de722a55` at 24 steps; `--fault-rate 0.85 --ignore-known-defects`) — **275/275 passed** for novel defects (**34 known-defect hits filtered**, **0 new distinct defects**).
  - **Round 5 (`origin/claude/737-face-to-face` `a815438d` primary cut-in sweep via detached worktree)**: **150 sequences** at **24–32 steps** (seeds `3001..3050` @ 24 steps, `3051..3100` @ 28 steps, `3101..3150` @ 32 steps; `--fault-rate 0.85 --ignore-known-defects`) — **150/150 passed** for novel defects (**17 known-defect hits filtered** for `inv1_implicit_conv_resend`, **0 new distinct defects**).
  - **Round 5 (progress branch `claude/long-run-base`)**: **50 sequences** at **28 steps** (seeds `3201..3250`; `--fault-rate 0.85 --ignore-known-defects`) — **50/50 passed** for novel defects (**7 known-defect hits filtered**, **0 new distinct defects**).
  - **Round 5 (`origin/main` `aebdb4e2` parity sweep via detached worktree)**: **50 sequences** at **28 steps** (seeds `3301..3350`; `--fault-rate 0.85 --ignore-known-defects`) — **50/50 passed** for novel defects (**6 known-defect hits filtered**, **0 new distinct defects**).
  - **Consecutive clean sequences since last new defect**: **875** (150 in Round 2 + 200 in Round 3 + 275 in Round 4 + 250 in Round 5).
  - **Consecutive escalated clean rounds**: **`4/4`** (Round 2 + Round 3 + Round 4 + Round 5).
  - **Total distinct defects recorded: 1**
    1. **`INV1_DUPLICATE_USER_MESSAGE`** — `trial/smash_one_second/repros/inv1_duplicate_user_message_seed60.json` (shrunk `12 -> 2` steps, all fault modes simplified to `ok`).
       - **Trigger**: `chat.send` carrying a `send_id` without an explicit `conversation_id` (implicit foreground conversation in `history` mode), retried with the same `send_id` after `disconnect_reconnect`.
       - **Observed**: User message is stored twice (rows `1` and `3`) and answered twice because `backend/app/routers/chat_ws.py` (`chat_send`) omits `send_id=send_id` on the implicit-conversation `self.enqueue(...)` and `self.send_from_draft(...)` paths.
       - **Reproduces on `origin/claude/737-face-to-face` (`a815438d`)**: Yes.
       - **Reproduces on `origin/main` (`aebdb4e2`)**: Yes.
       - **Fix PR status**: Previously deferred while the 3-PR fix cap against `main` was full (`#376`, `#377`, `#378`); those PRs have now merged, so a separate clean draft fix PR against `main` can be opened in a dedicated fix task.
- **Next 1–3 steps**:
  1. Open a separate clean draft fix PR branched from latest `main` for `INV1_DUPLICATE_USER_MESSAGE` (`backend/app/routers/chat_ws.py`) with a black-box regression test (red before fix, green after).
  2. Re-fuzz whenever `origin/claude/737-face-to-face` or `origin/main` advances past `a815438d` / `aebdb4e2`.
  3. On Windows, locally verify SQLite WAL handle-release and file-lock behavior across `close_and_reopen`, `takeover_chain`, `mid_turn_truncate`, `delete_speaking_turn`, and `cut_in_race`.
