# `smash-one-second` (砸一秒) — Turn-Pipeline & Streaming Fuzzer

## Goal

Ensure the AMADEUS chat, turn-pipeline, streaming, voice, and memory pipeline never mixes, drops, or duplicates messages, subtitles, audio, sources, or state across arbitrary user, network, and provider chaos.

## Guardrails

- `trial/which` stays `live` (budget `0`).
- Never pass `--real`, never invoke real LLMs, TTS, or web-search APIs, and never touch real user databases.
- Every run uses an isolated temporary `AMADEUS_DATA_DIR` with `AMADEUS_DB_PATH` unset and `AMADEUS_CREDENTIAL_BACKEND=memory`, running in-process ASGI/WebSocket against the real FastAPI app lifespan (never binding port `8000`).
- Any bug reproduced on `main` is fixed in a separate clean draft PR branched from latest `main` containing only that fix and a black-box regression test (red before fix, green after). This progress branch targeting `claude/long-run-base` tracks fuzzer harness progress and reproductions only and is not meant for `main`.

## Architecture (Rounds 1–6)

- `trial/smash_one_second/providers.py` — Configurable deterministic fake **model**, **translation**, **TTS**, and **search** providers. Each provider supports per-action fault injection: `ok`, `slow` (event/gate-controlled, no fixed sleeps), `error` (including mid-stream cutoff), `stall` (token-bound gate across model/search/translation/TTS until cancelled or released), and `reorder` (micro-chunked streams and out-of-order concurrent translation/TTS/search callbacks), plus configurable 2- or 3-sentence streaming and an independent per-token translation gate (`late_translation=True`) so decoupled late subtitles can be held deterministically past `segment.ready`, `segment.audio`, and `turn.completed`. `complete_json` emits deterministic token-tagged memory observations for `memory_v11` isolation checks, and `model_calls` records whether any cut-in note leaked into a `system` prompt.
- `trial/smash_one_second/actions.py` — Deterministic seeded sequence generator (`--fault-rate` configurable) covering all **24 actions**:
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
  21. `cut_in_reply` (mid-reply and post-completed cut-in via `chat.send` with `cut` payload or `turn.cancel` + `cut` across `pre_segment`/`seg_1`/`seg_2`/`completed`, `said`/`heard` variants, explicit/implicit conversation, `send_id` present/absent, decoupled late translation faults, and invalid cut payload refusal)
  22. `cut_in_rapid_chain` (2–3 back-to-back mid-reply cut-ins in rapid succession under provider and late-translation faults)
  23. `cut_in_race` (mid-reply cut-in raced against all 10 follow-up races: `stop`, `delete_speaking_turn`, `mid_turn_truncate`, `regenerate`, `switch_conversation`, `switch_worldline`, `switch_identity`, `takeover_ws`, `disconnect_reconnect`, and `close_and_reopen`, with optional decoupled late-translation faults)
  24. `late_subtitle_race` (decoupled `segment.translated` frames held in flight across `segment.ready` / `segment.audio` / `turn.completed` under `slow`/`stall`/`reorder`/`error` translation faults and raced against all 14 targets: `settle_and_reopen`, `cut_in_reply`, `cut_in_cancel`, `stop`, `voice_stop`, `delete_speaking_turn`, `mid_turn_truncate`, `regenerate`, `takeover_ws`, `switch_conversation`, `switch_worldline`, `switch_identity`, `disconnect_reconnect`, and `close_and_reopen`)
- `trial/smash_one_second/harness.py` — Real FastAPI + `/ws/chat` + HTTP execution harness and 5-invariant oracle (with dynamic capability detection for `app.services.reply_cut` and `SegmentPipeline.translated`/`silence` so the harness remains backwards-compatible with `claude/long-run-base` and `origin/main`):
  1. **INV1 (At-most-once storage & reply)**: Every user message is stored at most once and answered at most once (including across draft-promotion races, cut-ins `INV1_CUT_IN_LOST_USER_MESSAGE`, and full server lifespan restarts with explicit `conversation_id` + `send_id`).
  2. **INV2 (Silence after cancel/replace, cut-in, truncate, delete & lease takeover)**: Cancelled turns emit no further `segment.ready`, `segment.text`, `segment.translation`, `segment.translated`, or `segment.audio` (`INV2_SILENT_AFTER_CANCEL`, `INV2_LATE_SUBTITLE_AFTER_CANCEL`); cut-in turns emit no further `segment.ready`/`segment.audio` (`INV2_EMIT_AFTER_CUT_IN`) and no `segment.translated` for unspoken segments (`INV2_LATE_SUBTITLE_UNSPOKEN_AFTER_CUT_IN`) or any segment when `said=0` (`INV2_LATE_SUBTITLE_AFTER_CUT_IN`); HTTP 200 `truncate` / HTTP 204 `delete` emit no further chunks or late subtitles (`INV2_EMIT_AFTER_TRUNCATE`); displaced WebSockets (single or chained A->B->C takeover) close and receive no post-takeover/post-close chunks or late subtitles (`INV2_DISPLACED_WS_LEAK`).
  3. **INV3 (Stored == emitted, late-subtitle persistence, cut-in prefix & sources preserved)**: Persisted assistant text and translations match emitted frames (both legacy `segment.ready.zh` and decoupled `segment.translated.zh`), survive `close_and_reopen` without silent loss (`INV3_LATE_SUBTITLE_LOST_AFTER_REOPEN`) or cross-turn/cross-segment mixing (`INV3_LATE_SUBTITLE_MIXED`, `INV3_SUBTITLE_CROSS_TURN_MIXING`), and degrade cleanly without hanging or DB corruption when translation errors/stalls; cut-in assistant rows persist only the spoken prefix with valid `ending`/`cut` metadata and no unspoken tail (`INV3_CUT_IN_UNSPOKEN_TAIL`, `INV3_CUT_IN_STORED_MISMATCH`, `INV3_CUT_IN_METADATA_CORRUPT`, `INV3_CUT_IN_BAD_PAYLOAD_ACCEPTED`); web-search replies keep their `sources` sheet in persisted history even under attachments, translation/TTS faults, and `close_and_reopen`.
  4. **INV4 (Identity, worldline & prompt isolation)**: `steins_gate` vs `beta` and `okabe` vs `self` cannot see each other's messages, conversations, streamed frames (including `segment.ready` and `segment.translated`), or persisted `memory.sqlite3` rows (`memory_observations`, `memory_ingest_jobs`, `stable_facts`, `experiences`, `memory_diaries`, `episodic_memories`, `core_facts`); cut-in notes never leak into `system` prompts (`INV4_CUT_NOTE_IN_SYSTEM`).
  5. **INV5 (Clean settle & DB integrity)**: No stuck active turn state or busy/sealed conversation slots remain after settle, no unexpected 5xx responses on `regenerate` or `truncate` (excluding documented `501 not_open`), and SQLite `PRAGMA integrity_check` passes on every `.sqlite3` file in `AMADEUS_DATA_DIR`.
- `trial/smash_one_second/shrinker.py` — Automatic sequence shrinker (delta-debugging `ddmin` + greedy removal + fault simplification to `ok`) saving minimal repro JSONs under `trial/smash_one_second/repros/`.
- `trial/smash_one_second/fuzzer.py` / `__main__.py` — CLI runner (`--seed`, `--sequences`, `--steps`, `--fault-rate`, `--ignore-known-defects`, `--known-defect`, `--replay`, `--repro-dir`, `--no-shrink`, `--json`). `--replay` never filters known defects so saved repros always fail cleanly until fixed.
- `trial/smash_one_second/test_fuzzer_smoke.py` — Fast pytest self-test (10 tests, no fixed sleeps) verifying `trial/which`, deterministic generator across all 24 actions, real-server harness across Rounds 1–6 actions/fault modes, cut-in and late-subtitle races, exact known-defect filtering vs `--replay`, and shrinker.

## How to Run & Replay

```bash
# Run fast self-test (10 tests)
PYTHONPATH=. python -m pytest trial/smash_one_second/test_fuzzer_smoke.py -v

# Run Round 6 escalated sweeps (fault-rate 0.85)
# On origin/claude/737-face-to-face (150 sequences, 24-32 steps; --ignore-known-defects until PR #386 is merged into 737):
PYTHONPATH=. python -m trial.smash_one_second --seed 4001 --sequences 50 --steps 24 --fault-rate 0.85 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 4051 --sequences 50 --steps 28 --fault-rate 0.85 --ignore-known-defects
PYTHONPATH=. python -m trial.smash_one_second --seed 4101 --sequences 50 --steps 32 --fault-rate 0.85 --ignore-known-defects

# On origin/main (50 sequences, 28 steps, UNFILTERED — PR #386 merged):
PYTHONPATH=. python -m trial.smash_one_second --seed 4201 --sequences 50 --steps 28 --fault-rate 0.85

# On progress branch claude/long-run-base (50 sequences, 28 steps, backwards-compatibility check):
PYTHONPATH=. python -m trial.smash_one_second --seed 4301 --sequences 50 --steps 28 --fault-rate 0.85 --ignore-known-defects

# Replay recorded minimal reproductions (unfiltered):
# 1. Round 1 INV1 repro (FIXED on origin/main 623c694c via PR #386; still reproduces on claude/long-run-base & 737-face-to-face c874943e):
PYTHONPATH=. python -m trial.smash_one_second --replay trial/smash_one_second/repros/inv1_duplicate_user_message_seed60.json

# 2. Round 6 late-subtitle repros (reproduce on origin/claude/737-face-to-face c874943e ONLY; pass on origin/main 623c694c):
PYTHONPATH=. python -m trial.smash_one_second --replay trial/smash_one_second/repros/inv2_late_subtitle_unspoken_after_cut_in_seed4003.json
PYTHONPATH=. python -m trial.smash_one_second --replay trial/smash_one_second/repros/inv2_late_subtitle_after_cancel_seed4067.json
```

## Where it stands (Round 6)

- **Tracking**:
  - `origin/main`: `623c694c` (`Merge pull request #386 from meditecnic/stitch/fix-chat-send-id-implicit-draft-jm0-b27b5647-32a3-4036-9062-b87247bb1ec6`) — **100% clean unfiltered**!
  - `origin/claude/737-face-to-face`: `c874943e` (`test(desktop): a reply that came at once is cut where she had got to; long names keep clear of the butterfly`, includes `Merge claude/737-late-subtitles` and `fix(chat): name the counts of a cut`; does not yet include PR #386).
- **Cumulative Sweep Results (Rounds 1–6 — 1,185 total sequences)**:
  - **Round 1**: 60 sequences (seeds `1..60`, 12 steps) — 1 distinct defect discovered (`INV1_DUPLICATE_USER_MESSAGE` on seed `60`, now **fixed on `main`** via PR #386).
  - **Round 2**: 150 sequences (`--fault-rate 0.70 --ignore-known-defects`) — **150/150 passed** for novel defects (**16 known-defect hits filtered**, **0 new distinct defects**).
  - **Round 3**: 200 sequences (`--fault-rate 0.80 --ignore-known-defects`) — **200/200 passed** for novel defects (**24 known-defect hits filtered**, **0 new distinct defects**).
  - **Round 4**: 275 sequences (`--fault-rate 0.85 --ignore-known-defects`) — **275/275 passed** for novel defects (**34 known-defect hits filtered**, **0 new distinct defects**).
  - **Round 5**: 250 sequences (150 on `origin/claude/737-face-to-face` `a815438d` + 50 on `claude/long-run-base` + 50 on `origin/main` `aebdb4e2`; `--fault-rate 0.85 --ignore-known-defects`) — **250/250 passed** for novel defects (**30 known-defect hits filtered**, **0 new distinct defects**).
  - **Round 6 (`origin/main` `623c694c` via detached worktree, cleaned up afterward)**: **50 sequences** at **28 steps** (seeds `4201..4250`; `--fault-rate 0.85`, **UNFILTERED — NO `--ignore-known-defects`**) — **50/50 passed**, **0 failures**, **0 known-defect hits**; `inv1_duplicate_user_message_seed60.json` now **PASSES** on `origin/main`!
  - **Round 6 (progress branch `claude/long-run-base`)**: **50 sequences** at **28 steps** (seeds `4301..4350`; `--fault-rate 0.85 --ignore-known-defects`) — **50/50 passed** for novel defects (**8 known-defect hits filtered**, **0 new distinct defects**).
  - **Round 6 (`origin/claude/737-face-to-face` `c874943e` primary late-subtitle sweep via detached worktree, cleaned up afterward)**: **150 sequences** at **24–32 steps** (seeds `4001..4050` @ 24 steps, `4051..4100` @ 28 steps, `4101..4150` @ 32 steps; `--fault-rate 0.85 --ignore-known-defects`) — **2 new distinct 737-only late-subtitle defects discovered and auto-shrunk to 1 step each** (zero DB corruption, zero cross-turn/cross-segment subtitle mixing, zero lost subtitles across `close_and_reopen`, zero worldline/identity/memory leaks, and 100% SQLite `PRAGMA integrity_check` pass across all 150 sequences).
- **Total distinct defects recorded: 3 (1 fixed on `main`, 2 new on `origin/claude/737-face-to-face` only)**
  1. **`INV1_DUPLICATE_USER_MESSAGE`** — `trial/smash_one_second/repros/inv1_duplicate_user_message_seed60.json` (shrunk `12 -> 2` steps, all fault modes simplified to `ok`).
     - **Status**: **FIXED on `origin/main` (`623c694c`, PR #386)** — replay now **PASSES** (`[PASS] replay ... (seed=60, steps=2)`). Still reproduces on `claude/long-run-base` and `origin/claude/737-face-to-face` (`c874943e`) until they merge `main`.
     - **Root cause**: `backend/app/routers/chat_ws.py` (`ChatConnection.chat_send`) previously omitted `send_id=send_id` on implicit-conversation `self.enqueue(...)` and `self.send_from_draft(...)` paths.
  2. **`INV2_LATE_SUBTITLE_UNSPOKEN_AFTER_CUT_IN`** (also manifests as `INV2_LATE_SUBTITLE_AFTER_CUT_IN` when `said=0`) — `trial/smash_one_second/repros/inv2_late_subtitle_unspoken_after_cut_in_seed4003.json` (shrunk `24 -> 1` step).
     - **Reproduces on**: `origin/claude/737-face-to-face` (`c874943e`) **ONLY** (passes on `origin/main` `623c694c`). Hit on 39/150 seeds across `4001..4150`.
     - **Trigger**: `cut_in_reply` (`wait_stage="completed"`, `said=1`, `translation="stall"`, `late_translation=True`, `sentences=3`) — user sends a follow-up `chat.send` with `cut: {turn_id, said: 1}` right after `turn.completed` while decoupled subtitles are still in flight.
     - **Observed**: After `turn.accepted` is emitted for the cutting turn, `segment.translated` frames for unspoken segments (`segment_id=1`, `segment_id=2`, or all segments when `said=0`) still stream onto the WebSocket.
     - **Root cause**: `backend/app/services/chat_turn_queue.py:362-377` (`ChatTurnQueue.break_into`) only loops over active turns in `self.turns()` and does not call `slot.last_reply.pipeline.silence(reply.said(cut))` for an already-stored `LastReply` before `register(turn)` emits `turn.accepted`. `cut_stored` only runs asynchronously later in the lane runner (`backend/app/services/chat_turn_queue.py:611`), leaving an open window after `turn.accepted` during which unspoken `segment.translated` frames leak onto the WS.
     - **Replay**: `PYTHONPATH=. python -m trial.smash_one_second --replay trial/smash_one_second/repros/inv2_late_subtitle_unspoken_after_cut_in_seed4003.json`
  3. **`INV2_LATE_SUBTITLE_AFTER_CANCEL`** — `trial/smash_one_second/repros/inv2_late_subtitle_after_cancel_seed4067.json` (shrunk `28 -> 1` step).
     - **Reproduces on**: `origin/claude/737-face-to-face` (`c874943e`) **ONLY** (passes on `origin/main` `623c694c`).
     - **Trigger**: `late_subtitle_race` (`racer="stop"`, `wait_until="turn.completed"`, `translation="stall"`, `late_translation=True`, `sentences=3`) — user sends a bare `{"type": "turn.cancel"}` (without `cut`) after `turn.completed` while decoupled subtitles are still in flight.
     - **Observed**: Backend replies `{"type": "status", "dsk": "idle", "state": "cancelled", "tts": "idle"}`, yet all pending `segment.translated` frames (`segment_id=0, 1, 2`) still stream onto the WebSocket afterward, violating the `contracts/protocol.v1.json` contract for `segment.translated` ("none after the person stopped the reply").
     - **Root cause**: `backend/app/routers/chat_ws.py:480-514` (`ChatConnection.cancel_turn`) — when `active` is `None` (the turn already emitted `turn.completed` and left `turn_queue`) and `cut` is `None`, `cancel_turn` does not check `slot.last_reply` or call `reply.pipeline.silence(0)` before acknowledging cancellation.
     - **Replay**: `PYTHONPATH=. python -m trial.smash_one_second --replay trial/smash_one_second/repros/inv2_late_subtitle_after_cancel_seed4067.json`
- **Next 1–3 steps**:
  1. Re-verify `inv2_late_subtitle_unspoken_after_cut_in_seed4003.json` and `inv2_late_subtitle_after_cancel_seed4067.json` once `origin/claude/737-face-to-face` fixes `break_into` (`chat_turn_queue.py:362`) and `cancel_turn` (`chat_ws.py:480`), and re-sweep `737-face-to-face` unfiltered once it merges PR #386 from `main`.
  2. Re-fuzz whenever `origin/main` or `origin/claude/737-face-to-face` advances past `623c694c` / `c874943e`.
  3. On Windows, locally verify SQLite WAL handle-release and file-lock behavior across `close_and_reopen`, `takeover_chain`, `mid_turn_truncate`, `delete_speaking_turn`, `cut_in_race`, and `late_subtitle_race`.
