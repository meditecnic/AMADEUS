# Smash Three Years — Longevity, Erasure, and Scaling Harness

Long-run black-box fuzzing and benchmark harness for AMADEUS on `claude/long-run-base`.
`trial/which` stays `live` (budget `0`). Every replay and benchmark here runs offline with the played model — never `--real`, never real LLM/TTS APIs, and never real user data directories.

## Replay Commands (Offline, No `--real`)

Prepare the backend virtual environment (Python 3.14, matching `trial/README.md`), then generate isolated synthetic libraries in `/tmp` and replay turns without `--real`:

```bash
# Build 1-year and 3-year synthetic libraries in isolated temp directories
python trial/world.py /tmp/amadeus-1yr --days 365
python trial/world.py /tmp/amadeus-3yr --days 1095

# Replay a turn against a library using the free played model (never --real)
python trial/talk.py /tmp/amadeus-1yr "在干嘛"
python trial/talk.py /tmp/amadeus-3yr "在干嘛"

# Replay from a written past at a specific day
python trial/world.py /tmp/amadeus-day40 --past trial/past/photo.json --day 40
python trial/talk.py /tmp/amadeus-day40 "在干嘛"
```

Always copy a generated library before mutating it so the same scenario can be replayed cleanly, and never point `AMADEUS_DATA_DIR` at a real user directory.

## Invariants Checked

1. **End-to-end erasure (`DESIGN.md` D1–D3)**
   After delete, forget, truncate, or regenerate, erased content must not survive or resurface in:
   - SQLite tables, WAL/SHM files, and raw DB bytes (`PRAGMA secure_delete=ON`, `PRAGMA wal_checkpoint(TRUNCATE)`)
   - Automatic/manual backups (and residue disclosure / `clear-automatic` cleanup behavior)
   - Search results and FTS indexes
   - Old-chat lookback (`old_chats.py` / `recall_memory`)
   - Long-term memory (`memory_observations`, `stable_facts`, `experiences`)
   - Notes, diaries (`memory_diaries`), working summaries, and conversation titles
   - Voice/file caches and attachment tombstones
   - The next outgoing model request (system prompt, transcript, and tool results, including mid-turn deletes and retries)

2. **SQLite integrity & crash/clock resilience**
   - `PRAGMA integrity_check` passes before and after multi-year mutations, backup/restore cycles, clock/midnight rollovers, and simulated power-loss or disk-full failures.
   - No leaked handles pinning WAL files or breaking startup recovery (`503` recovery mode).

3. **1-year vs. 3-year scaling benchmarks**
   - Side-by-side measurements on 365-day vs. 1095-day libraries built with `trial/world.py`, following `.agents/skills/benchmark-checklist/SKILL.md` (alternating runs, median + range, error counts, verified work inside timed region, and identified limiter).
   - Linux measurements do not substitute for Windows acceptance; Windows-specific checks (file locking, SQLite release timing, installer/packaging) are tracked separately.
