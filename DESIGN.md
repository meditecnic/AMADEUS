# AMADEUS Architecture & Invariants

Local-first desktop AI companion (Tauri 2 + React 19 + FastAPI + SQLite, Windows x64 primary).
Repo rules live in `AGENTS.md`. The canonical wire contract (WS frames, close codes, HTTP routes, change order) lives in `contracts/protocol.v1.json` and `contracts/README.md` — never duplicate frame or endpoint tables here.

## 1. Architecture Layers

`Tauri Shell (Rust)` → launches loopback `FastAPI Backend (Python)` with per-launch `AMADEUS_LOCAL_API_TOKEN` + mandatory `AMADEUS_DATA_DIR` → `React Frontend (TS)` talks via `contracts/protocol.v1.json` (HTTP + `/ws/chat`; `/ws/voice` is served and contracted but has no desktop client yet) → `Local Storage` (`$AMADEUS_DATA_DIR`).

| Layer | Paths | Role |
| --- | --- | --- |
| Desktop Shell | `desktop/src-tauri/`, `packaging/windows/` | Single-instance lock, dynamic loopback backend launch/shutdown, native pickers/export, NSIS installer, `rc_checklist.py`. |
| Frontend | `desktop/src/`, `desktop/journeys/` | React UI (`SalieriLogin`, `Workstation`, `memory-space/`, `worldline-engine/`), `design-system/`, `dev-mock/`, Playwright journeys. |
| Wire Contract | `contracts/protocol.v1.json`, `contracts/README.md` | Canonical schema for `/ws/chat`, `/ws/voice`, 81 frontend + 8 legacy HTTP routes. Owner: Backend Protocol Owner. Frozen across v0.2 Stages 0–1; the Stage 2 additions (Capability Manifest, attachments, sheets, search order, voice preview, usage purpose) are in, and routes marked `planned` answer 501 `not_open` until their ability lands. |
| Backend | `backend/app/`, `backend/characters/`, `backend/prompts/` | Middleware (`CORS → HTTPOriginGuard → LocalAPIToken → TrustedHost → Relocation → DataAvailability`) → `routers/` → `services/` + `domain/` + `security/` → `db.py` (SQLite WAL). |
| Local Storage | `$AMADEUS_DATA_DIR` | `control.sqlite3`, `diagnostics.sqlite3`, `worldlines/{sg,beta}/{history,memory}.sqlite3`, `auth/passcode.json`, `backups/`, `voice_cache/` (1 GiB LRU), `asset-pack/`, `voice-pack/`, `models/`, `logs/`. |

## 2. Module Ownership

| Concern | Owner Paths | Notes |
| --- | --- | --- |
| Shell launcher, single-instance, token, CSP, log redaction | `desktop/src-tauri/src/{lib,instance,backend_logs}.rs`, `desktop/src-tauri/tauri.conf.json` | Native file pickers, atomic export writes, loopback CSP. |
| Windows packaging, frozen bundle, RC verification | `packaging/windows/` (`build_*.py`, `rc_checklist.py`, `upgrade_rehearsal.py`) | `rc_checklist.py` locks key UI `aria-label` selectors. |
| Startup gate, data-fault recovery, SG/β login | `desktop/src/{LocalBackendGate,App}.tsx`, `desktop/src/components/SalieriLogin.tsx`, `desktop/src/workstation/DataRecovery.tsx` | `LocalBackendGate` waits for backend; `App` pre-mounts locked workstation or opens recovery when data is unavailable/corrupt. |
| Workstation, composer, transcript, settings (`05 数据`/`06 用量`) | `desktop/src/components/{Workstation,BilingualMessage,ForgetConversationModal,HistorySidebar}.tsx`, `desktop/src/workstation/*` (`DataPanel`, `UsagePanel`, `ConnectionsPanel`, etc.) | `Workstation.tsx` + `workstation.css`/`system.css` monoliths: split in v0.2 Stage 1 (Composer / Drafting Sheet / Settings). |
| WS/HTTP client state machine & audio playback | `desktop/src/hooks/{useAmadeusWS,useAudioPlayer}.ts`, `desktop/src/services/AudioService.ts`, `desktop/src/apiBase.ts` | `useAmadeusWS.ts` monolith: split in v0.2 Stage 1. |
| Design tokens & motion primitives | `desktop/src/design-system/*`, `desktop/src/workstation/motionTokens.ts` | Owns `prefers-reduced-motion` and timing tiers. |
| Memory Space & Worldline Shift WebGL | `desktop/src/memory-space/*` (has local `DESIGN.md`), `desktop/src/worldline-engine/*` | Light cone / plate / archive UI; SG/β shift shaders. |
| Offline UI mock & browser journeys | `desktop/src/dev-mock/*`, `desktop/journeys/*.journey.ts` | UI changes update affected journeys in the same PR; every scenario must be covered (`check-coverage.mjs`). |
| HTTP/WS routers, lifespan, diagnostics & asset packs | `backend/app/{main,config,models}.py`, `backend/app/routers/{chat_ws,voice_ws,conversations,system_api,providers,data,data_location,auth,asset_pack,asset_pack_manage,diagnostics,history}.py`, `backend/app/services/{asset_pack_installer,diagnostics,diagnostics_bundle}.py` | Update `contracts/protocol.v1.json` before changing routes/frames. Asset packs load from `$AMADEUS_DATA_DIR/asset-pack/`. |
| Turn orchestration, retrieval routing, tools & web search | `backend/app/routers/chat_ws.py`, `backend/app/services/{turn_tool_orchestrator,chat_turn_queue,turn_events,search,working_summary}.py`, `backend/app/agent_tools.py` | `chat_ws.py` monolith: split into thin WS shell + Turn Pipeline in v0.2 Stage 1. |
| Providers, capabilities, credentials & usage | `backend/app/services/{provider_registry,provider_adapters,provider_runtime,llm_interface,model_catalog,credentials,model_usage,usage_report,deepseek}.py`, `backend/characters/model_capability_manifest_v1.json` | Dual `LLMInterface` + `ProviderAdapter`: merge in Stage 1; extend manifest & multi-dimensional usage (tokens/requests/pages) in Stages 1–2. |
| Persona, prompt compilation, Japanese speech & TTS | `backend/characters/{persona_bible_v1,amadeus_sg,amadeus_beta}.json`, `backend/prompts/`, `backend/app/services/{prompt_compiler,soul_engine,tts_queue,tts_sidecar,voice_cache}.py`, `backend/app/domain/{japanese_response_renderer,language_publication,segments,emotion_tags,subtitle_glossary_prompt,subtitle_glossary_rewrite}.py` | Main model owns semantics; `japanese_response_renderer` is an isolated language-only boundary. |
| Long-term memory & diaries | `backend/app/services/memory_v11/*`, `backend/app/services/memory.py` (legacy compat) | Observation → fact/experience/diary pipeline, recall, chart, privacy. |
| Storage, erasure, admission, backups, startup & move | `backend/app/db.py`, `backend/app/services/{conversation_erasure,conversation_admission,conversations,session_manager,backups,data_startup,data_location,data_relocation,data_export}.py` | `db.py` owns worldline paths, SQLite PRAGMAs, and schema migrations. |
| Transport, prompt, passcode, log & availability security | `backend/app/security/{local_transport,guard,prompt,passcode,log_privacy,data_availability}.py`, `desktop/src/security/sanitizeDiagnostics.ts` | Loopback token/Origin guards, leak filter, 503 recovery gate, log scrubbing. |
| Voice input (STT / WS) | `backend/app/routers/voice_ws.py`, `backend/app/services/speech.py` | No desktop client yet; v0.2 Stage 2 rewrites to preview-then-confirm. |

## 3. Invariants & Enforcement Status

Status reflects current `main` — never treat a v0.2 target as already enforced.

### Outbound Security (3 hard invariants)

| # | Invariant | Current Status & Guard / v0.2 Stage |
| --- | --- | --- |
| O1 | **User-only outbound trigger**: Search queries and URL fetches come only from user's own utterance (fetch only verbatim URLs in current user msg; search query never reads attachments/OCR/webpages/memory; idle text chat = zero tools; router failure on explicit lookup reports honestly). | **Gap → v0.2 Stage 2** (Stage 0 Eval probe). Today `chat_ws.py` runs regex `should_force_search`, `route_native_retrieval` reads `history[-5:]`, non-native turns expose `tool_choice="auto"` with resident memory, and no Fetch/OCR exists. |
| O2 | **External data role & memory isolation**: Web results, fetched pages, attachments, and OCR plaintext go only in `user` or `tool` role blocks — never `system` role, and never persisted to personal memory (`memory_observations`/`stable_facts`/`experiences`/`memory_diaries`). | **Gap → v0.2 Stage 1 (role) & Stage 2 (memory gate)**. Today `turn_tool_orchestrator.py` (`web_evidence_system_message`) injects `role="system"`; memory extraction only guards prompt/user-source anti-pollution (`backend/tests/test_memory_v11_anti_pollution.py`), not a hard external-data block. |
| O3 | **No outbound after external data**: Once external data enters a turn's context, no further web search or URL fetch may fire in that turn. | **Gap → v0.2 Stage 2** (Stage 0 Eval probe). Today pass-2 `tools=None` stops repeat `web_search` only incidentally with no dedicated turn-level outbound lock or attachment/fetch barrier. |

### Erasure & Backup (3 hard contracts)

| # | Invariant | Current Status & Guard / v0.2 Stage |
| --- | --- | --- |
| D1 | **Physical overwrite & safe regenerate**: SQLite enables `PRAGMA secure_delete=ON` and runs `wal_checkpoint` after delete/forget/truncate/regenerate; single-version regenerate withdraws only the last reply/audio/sheets/diary window and never reuses `/truncate` (preserving user msg & memory provenance). | Memory-before-history crash-safe erasure **Enforced** (`backend/tests/test_memory_conversation_erasure.py`, `test_conversation_truncate.py`, `test_voice_cache_replay.py`); `secure_delete` + `wal_checkpoint(TRUNCATE)` (also memory deletes, legacy FTS merge, startup sweep) **Enforced** (`backend/tests/test_secure_erasure.py`); non-truncating regenerate **Gap → v0.2 Stage 2**. |
| D2 | **Tiered backups (DB + config only)**: Auto (`weekly`/`pre-upgrade`/`pre-restore`) and manual backups snapshot only SQLite DBs + `auth/passcode.json`, skipping `voice_cache` (1 GiB cap) and raw binary attachments; disk usage & relocation include all data-dir categories. | **Enforced** for current dirs (`backend/tests/test_backups.py`, `test_automatic_backups.py`, `test_secure_erasure.py`, `test_voice_cache_replay.py`, `test_data_location.py`); `attachments/` tiering **Gap → v0.2 Stage 2**. |
| D3 | **Backup residue honesty & auto-backup clear**: Delete/forget/truncate confirmations disclose that copies in automatic backups persist until rotation (manual unaffected); `05 数据` (`DataPanel.tsx`) offers one-click clear of automatic backups. | Residue disclosure **Enforced** (U-signed copy in `desktop/src/workstation/erasureCopy.ts`, shown by delete/forget/truncate and memory-delete dialogs; their component tests); one-click clear **Gap → v0.2 Stage 2** (`DataPanel.tsx` / `routers/data.py`). |

### Runtime, Security, Protocol & UI (Touch-It = Incident)

| # | Invariant | Current Status & Guard / v0.2 Stage |
| --- | --- | --- |
| R1 | **Wire contract first**: Never change WS frames, status enums, close codes, or frontend HTTP routes without updating `contracts/protocol.v1.json` first; frozen in Stages 0–1, Stage 2 additions land in a dedicated contract PR first. | Backend **Enforced** (`backend/tests/test_protocol_contract.py`); desktop `dev-mock` **Enforced** (`desktop/src/dev-mock/contract.test.ts` validates every scenario against the contract). |
| R2 | **Local transport, CSP, Tauri versions & write-only secrets**: Loopback-only backend; per-launch `AMADEUS_LOCAL_API_TOKEN` (except `GET`/`HEAD /api/asset-pack/*`) + Origin/Host guards; `tauri.conf.json` CSP permits dynamic `127.0.0.1:*` (never `:8000`); Tauri API/CLI/crate major.minor match; API keys write-only (Windows Credential Manager in frozen builds, never in responses/logs/diagnostics); SoVITS loopback-default. | **Enforced** (`backend/tests/test_local_api_token.py`, `test_packaged_local_token.py`, `test_http_origin_guard.py`, `test_local_transport_security.py`, `test_provider_credentials.py`, `test_log_privacy.py`, `desktop/src/localBackendCsp.test.ts`, `desktop/src/tauriVersions.test.ts`, `desktop/src-tauri/src/lib.rs` tests). |
| R3 | **Explicit data root, startup recovery & relocation barrier**: `AMADEUS_DATA_DIR` required; single-instance lock precedes DB/WebView open; pre-upgrade backup gates migration (failure exits nonzero); corrupt DB / pending restore enters recovery-only 503 mode; relocation drains active work and locks until restart. | **Enforced** (`backend/tests/test_data_isolation_guard.py`, `test_data_startup.py`, `test_automatic_backups.py`, `test_data_location.py`, `desktop/src-tauri/src/instance.rs` tests). |
| R4 | **Worldline/identity isolation, serialization & leases**: `sg` and `beta` use separate DB files; `okabe`/`self` memory & emotion stay isolated; per-conversation mutations serialize via `conversation_admission`; mid-stream memory delete must not swallow replies or leak heartbeats (`pr-101`); WS disconnect teardown releases lease under AnyIO cancellation (`pr-106`). | **Enforced** (`backend/tests/test_worldline_architecture.py`, `test_voice_ws_auth_and_leases.py`, `test_conversation_truncate.py`, `test_real_case_regressions.py`). |
| R5 | **Persona, Japanese speech gate & isolated renderer**: Visible character speech is natural Japanese only (Chinese = subtitle; Stage 2 Drafting Sheet = non-TTS companion); prompt/AI leaks blocked; `japanese_response_renderer.py` runs isolated with zero tools and never sees user's raw non-Japanese request (`pr-107`); quoted Chinese TTS spans isolate without splitting genuine Japanese (`pr-107`). | **Enforced** (`backend/tests/test_language_publication.py`, `test_adversarial_regression.py`, `test_real_case_regressions.py`); Dual-Track Drafting Sheet **Gap → v0.2 Stage 2** (protocol locked in Stage 0 Eval). |
| R6 | **Voice confirmation before send**: STT must yield an editable preview and trigger turn + emotion update only after user confirmation (local SenseVoice-Small default). | **Gap → v0.2 Stage 2** (`backend/app/routers/voice_ws.py` currently mutates emotion and dispatches a turn immediately). |
| R7 | **UI accessibility, playback rollback & reduced motion**: Never rename existing `aria-label` or locked copy (`rc_checklist.py` & journeys rely on them; only add missing names); playback edit-and-resend awaits persisted IDs and keeps draft on `409` (`pr-104`); `prefers-reduced-motion` stays opacity-only ≤120 ms; SG/β accents stay distinct. | **Enforced** (`desktop/journeys/rollback.journey.ts`, `desktop/journeys/look.journey.ts`, `desktop/journeys/support/check-coverage.mjs`; RC gate: `packaging/windows/rc_checklist.py`). |
| R8 | **Repo red lines**: No secrets, personal emails, session links, original-work assets/UI tracing, audio files, or voice weights. | **Enforced** (`.github/scripts/check_repo_guards.py`, `.github/scripts/test_check_repo_guards.py`). |

## 4. Known Debt & Deslopify Checkpoints

- **Monoliths (behavior-preserving split in v0.2 Stage 1 after cutting `release/v0.1`)**: `Workstation.tsx`, `chat_ws.py`, `useAmadeusWS.ts`, `db.py`, `workstation.css`, `system.css`.
- **Duplicate provider abstraction (merge in v0.2 Stage 1)**: `LLMInterface` ABC (`llm_interface.py`) vs `ProviderAdapter` Protocol (`provider_registry.py` / `provider_adapters.py`).
- **Dead code (delete in v0.2 Stage 1)**: `config.PI_AGENT_ENABLED` / `PI_AGENT_EXECUTABLE`, `services/pi_delegation.py`, `services/pi_agent.py`.
- **Scope locks (never add without spec change)**: system tray/background daemon, cloud TTS/voice cloning, `pi`/code execution/MCP, D-Mail, multi-version regenerate pagination, English UI shell.
