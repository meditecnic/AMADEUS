# Local development scenarios

`npm run dev -- --port 1420 --strictPort` starts the frontend and mock together.
No backend, provider, TTS, credentials, or extra listener is needed. The Vite
plugin has `apply: 'serve'`; its server modules and injected selector script do
not enter `npm run build` or `npm run preview`.

Open `http://localhost:1420/?scenario=streaming`. Every scenario starts at the
Salieri login screen. By default no startup passcode is set: once USER ID has
typed `Salieri`, press Enter to open the workstation. The frontend reads
`GET /api/auth/state` and sends `POST /api/auth/login` with
`{"passcode":"..."}` (or `null`). Open `?scenario=login-passcode` to get the
startup passcode page; its passcode is **`Gott würfelt nicht`**. A wrong
passcode returns **HTTP 401** with `{"detail":{"code":"invalid_passcode"}}`;
`login-failure` forces **401 even for the correct passcode**. A successful
login returns `easter_egg: true` when the passcode is `Gott würfelt nicht`.

## Catalog

Files in `scenarios/` are the source of truth. `streaming.json` is the complete
base; other files declare `extends: "streaming"` and override it. Top-level
arrays replace the base; `login` and `shift` merge individual fields.

| Name / JSON file | Contents |
| --- | --- |
| `streaming` (default) | Login, SG/β session histories, three Japanese/Chinese sentence pairs and memory facts |
| `login-success` | No passcode: every login succeeds with 200 |
| `login-failure` | Forced login failure 401, even for the correct passcode |
| `login-passcode` | Startup passcode `Gott würfelt nicht` set: correct 200 / wrong 401 |
| `session-list` | Seeded SG and β histories; create, rename, pin, forget and delete |
| `memory` | Dated sample library for SG and β (about 25 records each over three months), archive/details and `/api/memory/chart` |
| `memory-new` | New user: three cognitions from the last week, no topics |
| `memory-large` | 300 records, 12 topics over 14 months (drawn collapsed: 150 records or more) |
| `memory-huge` | 2000 records, 30 topics over two years, with pinned, resident and fragment records |
| `memory-mid` | 140 records, 8 topics over nine months: just under the collapse line, every star drawn |
| `memory-loading` | Normal library; `/api/memory/chart` is held for ten minutes |
| `memory-unavailable` / `memory-error` | Normal library; `/api/memory/chart` returns 503 / 500 |
| `empty` | Empty session list, facts, topics and graph; sending from draft still works |
| `error` | Login 200; conversation/memory GETs 503; chat sends a recoverable error |
| `offline` | Login 200; WS auth rejected for unavailable-session UI |
| `shift-failure` | Correlated `worldline.switch_error` after 2s; source worldline retained |
| `erasure-stuck` | DELETE and forget answer 409 `conversation_erasure_pending` and leave the conversation sealed: its sends get `send_erasure_pending`, switching to it fails, and further erasures stay pending |
| `shift-slow` | Correlated `worldline.switched` delayed 20000ms; observable confirmation gate even with shader warmup, same socket remains open |
| `workstation-long` | 16 distinct sessions per worldline, 12 callable models including long IDs/labels, 24 turns in the first history, and a 30-segment bilingual reply (one untranslated segment) |
| `ready-delay` | Open transport waits 2500ms before `session.ready`; input and empty-state copy reflect pending readiness |
| `transport-close` | Ready after 400ms, then a real WS close (1012) after 3500ms; repeats after reconnect, independent of turn cancellation |
| `drafting` | [511] v0.2 prototype: the composer console (attachments, 联网, voice slot, thinking, model) and drafting sheets. SG 「图纸样张」 and β 「β 图纸样张」 carry seeded sheets; three models with different capabilities |

`drafting` is the only scenario with the Stage 2 preview. Its turns are still
contract frames on `/ws/chat` (plus a `status` frame naming `web_search` while
she looks something up); what goes beside a turn (attachments, the web switch,
sheets, each model's capabilities) travels only on the dev-only side channel
`/__mock/stage2/{state,compose,turns}` (`stage2.ts`, client `stage2-client.ts`),
which no build contains. Lines that ask for code, a table or a look-up (with
联网 on), or that carry a file, get a sheet; casual lines do not. The proposed
Stage 2 fields are in `src/workstation/stage2/types.ts`, not in the contract.

Every scenario serves `/ws/voice` and `/api/voice/input` (`voice.ts`). Recognition starts unset: the mic opens its
setup, the model "downloads" in two seconds, and the DeepSeek fallback can be switched on instead. Once set up, each
second of sound is answered with the next piece of a scripted line (Chinese, English, then Japanese, per session), and
the mic's second press hands over the rest. Each client has its own state, so one journey's download never reaches
another.

For the silent status fixture, open `http://localhost:1420/__mock/status`.
Its controls render the same `PresenceIndicator`, stage matrix classes and
`ThinkingMark` used by Workstation, including speaking, voicing, connecting,
thinking and offline, in SG/β. This route and its entry
are dev-only. It neither loads Workstation nor changes playback/network state,
and proves presentation only, never real TTS/audio playback. The cloud pass can
extend that shared presenter and keep this fixture as its preview consumer.
No production fault switch or audio frame is added.

The long fixture is generated deterministically in `workstation-fixture.ts`.
It applies only to `workstation-long`; default streaming and M3 shift fixtures
retain their data/timing. Connection lifecycle timers are separate from turn
timers; closing a socket clears both, while stopping a turn leaves the scripted
transport close active. Browser journeys/build/full tests remain the final M4
integration gate, not a claim from engineering fixture checks.

Sentence `delayMs` values are waits **after the preceding sentence** (or after
`turn.started` for the first). `completionDelayMs` follows the final pair.
`shift.delayMs` is independent of animation timing, allowing M3 to test waiting
and rollback. A line containing `slowReplyTrigger` (`[MOCK_SLOW]` by default)
waits `slowReplyMs` (10s) before its first sentence, so a reply is reliably still
running while a journey queues another line or tries a rollback. A line containing
`pauseAfterFirstTrigger` (`[MOCK_PAUSE]`) waits `pauseAfterFirstMs` (10s) after its first sentence, so a
half-way reply stays on screen to be read and stopped. Edit the JSON and restart/reload to reset the fixtures.

## Switching and isolation

Add `&worldline=beta` (or `&worldline=sg`) to open on that worldline, as a returning user whose app last closed
there: `http://localhost:1420/?scenario=login-success&worldline=beta` shows the β login sheet. Without it the
saved worldline is kept.

URL selection wins over saved selection:

```js
localStorage.setItem('amadeus_mock_scenario', 'empty');
location.href = '/'; // remove any ?scenario= override and reload
```

`?scenario=memory` saves that choice to the same localStorage key. Unknown names
fall back to `streaming`. To reset, clear local/session storage and reload, or
restart Vite. Changing scenarios selects a separate in-memory fixture store;
returning to one restores its edits until the server restarts.

A dev-only script runs before the application entry and writes
`amadeus_mock_scenario` and `amadeus_mock_client` cookies, so unchanged fetch
and WebSocket calls use the same scenario. The client ID survives reload in
sessionStorage. Data is partitioned by client, scenario, session ID and
worldline; memory additionally partitions identity mode. Concurrent validators
should use separate browser contexts/profiles (cookies are origin-wide).
Direct REST/WS tooling can pass `?scenario=<name>` or these cookies.

## Transport and limits

- REST is intercepted at `/api/*`, plus local `/health` and
  `/health/dependencies`. Unknown endpoints return JSON 404 and never proxy.
- WS handles **`/ws/chat?session_id=...`** (the real hook URL) and `/ws` on the
  **same Vite HTTP server, port 1420**. HMR upgrades use Vite's listener.
- Protocol v2: `auth` → `session.ready`, draft materialization on `chat.send`,
  `turn.started` → timed `segment.ready` pairs → `turn.completed`.
  `turn.cancel`, history/worldline switches and socket close clear pending
  timers. Correlated request IDs and generation IDs are preserved. Heartbeat
  `ping` is accepted silently (matching `/ws/chat` in `contracts/protocol.v1.json`).
  No audio frames are generated.
- Memory marks: some turns also get `memory.referenced` (just before
  `turn.completed`) and `memory.recorded` (1.5 s after it), with ids from the
  `memory` chart of the turn's worldline plus one id the chart does not have
  (`mock-gone-1`). Keyed on what the user writes: `记住` → referenced + two
  creates (SG `f17`, `e3`; β `g18`, `x4`); `其实` → referenced + a supersede
  (SG `f07`; β `g09`); both words → both groups;
  `小黑`, `猫`, `咖啡` or `参照` → referenced only; anything else → neither.
  The chart side needs `?scenario=memory`; other scenarios have different plates.
- Provider/model fixtures are callable locally. Credential endpoints discard
  supplied values. Search stays unconfigured; custom provider creation is not
  simulated (JSON 404). No secrets are stored.
- The optional `/api/asset-pack/manifest.json` deliberately returns **404**
  (`optional_asset_pack_absent`), keeping the existing original-artwork-free
  fallback. Its single expected resource-load console message is benign.
  App-owned JS, CSS and fonts must load successfully. A 2xx manifest would
  incorrectly activate unavailable artwork and retired asset transitions.
- Observations start empty; experiences exist only in the dated presets.
  The chart presets' sentences and dates are invented samples. Facts support filter/pagination,
  versioned text corrections, pin/topic presentation, deletion and topic rename.
- Request/frame payloads are capped at 64 KiB. State is disposable and resets
  when the dev server restarts. This is a verification fixture, not a backend.

For deliberate real-backend development only, set `AMADEUS_DEV_MOCK=0` before
starting Vite to retain the existing proxy configuration. The default mock
never contacts those proxy targets.

## Verification

```powershell
cd desktop
npx vitest run src/dev-mock
npm run build
npx vitest run
```

Browser journeys: `npm run test:journeys` runs the automated journeys in
[`desktop/journeys/`](../../journeys/README.md); every scenario here must be opened by at least one.
Manual browser checks: cold boot (`login-passcode`) → incorrect passcode → successful login → send a draft
message and observe three separate bilingual arrivals → select a history →
open Memory. Reload with `empty`, `error`, `offline`, `shift-failure` or
`shift-slow` to reach the corresponding states. Evidence belongs in the
mission validation directory, never in git.

For the reusable SG/β × normal/reduced-motion capture matrix, screenshot
destinations, diagnostics, staged motion evidence and milestone gate handoff,
follow the [browser evidence walkthrough](../../validation/README.md).

## Shift preview

Open `http://localhost:1420/?scenario=streaming&force-fallback=1` for the static
CSS shift path. This capability override is read only in Vite development,
has no production fault control, and does not alter requests or ACKs.
`?scenario=shift-slow&force-fallback=1` makes pending click/Esc waiting easy
to inspect. `shift-failure` retains the source theme/draft; reduced-motion
also chooses CSS automatically. During WebGL playback the standard browser
`WEBGL_lose_context` extension can exercise context loss.

The menu's worldline page starts one correlated `worldline.switch` immediately.
The source UI remains visible underneath until matching target readiness and
the final digit lock, then publishes once. Both skip controls share the same
action. CSS, context loss and sustained low fps continue the same transaction.
