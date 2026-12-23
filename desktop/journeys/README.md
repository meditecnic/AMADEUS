# User journeys

Playwright walks the real frontend against the dev-mock (`src/dev-mock/`): no backend, provider, TTS or credentials.
Each journey is one thing a user does, from the login sheet to the result on screen.

## Run

From `desktop/`, after `npm ci` and once `npx playwright install chromium`:

```sh
npm run test:journeys
```

This starts Vite with the dev-mock on port 1431 (`AMADEUS_JOURNEY_PORT` changes it), runs every
`*.journey.ts`, records a video of each under `test-results/journeys/`, writes an HTML report to
`playwright-report/`, and then fails if any file in `src/dev-mock/scenarios/` was not opened by a journey.

- One file or one journey: `npx playwright test journeys/memory.journey.ts -g memory-loading`
- Watch it: add `--headed`, or `--ui`
- Flake check: `JOURNEY_VIDEO=retain-on-failure npx playwright test --repeat-each=20` (keeps only the failures' videos)
- Open the report: `npx playwright show-report`

CI runs the same suite once on every pull request (job `journeys`, `ubuntu-latest`) and keeps the videos and
report as an artifact for 7 days. A manual run of the CI workflow (`workflow_dispatch`) runs each journey once
by default; choose `journey_repeat: 20` to repeat each 20 times and keep only the failures' videos. Linux runs do not establish Windows acceptance.

## Rules

- Find and check things the way a user does: by role and accessible name (`getByRole`), label, or visible text.
  No CSS classes, `data-*` attributes, element IDs or DOM structure. If a control has no accessible name, give
  it one in the component; never rename an existing `aria-label` or locked copy.
- Assert what is on screen. Network routes are only for holding or failing a request to reach a state, as in
  the `pr-104` journey.
- No retries and no fixed sleeps: wait for the visible result with `expect`. A journey that needs a retry is
  a flake to fix.
- A journey that needs a reply still running while it does something else (queue a line, try a rollback)
  sends a line with `[MOCK_SLOW]`: the dev-mock holds that reply 10 s, so a slow machine cannot outrun it.
- A journey that needs a reply half-way through sends a line with `[MOCK_PAUSE]`: the dev-mock holds the reply
  10 s after its first sentence.
- A journey that needs a reply that is not whole sends a line with `[MOCK_LIMIT]` (one sentence, then the length limit)
  or `[MOCK_BALANCE]` (no reply, the account is empty).
- Motion and layout are checked in the real browser (`look.journey.ts`): what moves, for how long, on which
  curve, and where things land. Never by reading CSS source.
- Deliberately slow scenarios (`memory-loading`, `shift-slow`) end once their waiting state is on screen.
- Any console error, warning or page error fails the journey unless the journey allows it with
  `console.allow(...)` (an intentional 401 or 503, for example).
- A pull request that changes the interface updates the affected journeys in the same pull request. A new
  dev-mock scenario needs a journey that opens it.

## Layout

| File | Covers |
| --- | --- |
| `login.journey.ts` | SG/β login, passcode, login failure, unreadable passcode, data fault and failed restore |
| `chat.journey.ts` | Streaming and slice replies, empty library, long fixture, ready delay, dropped connection, offline, errors |
| `sessions.journey.ts` | Session list actions, background replies, queued lines, unread marks |
| `rollback.journey.ts` | Rollback, edit-and-resend, busy blocking, stop-before-delete, `pr-104` regression |
| `memory.journey.ts` | Memory space plate, reading, archive and search, memory marks, every memory scenario |
| `system.journey.ts` | Worldline shift (success, failure, slow), updates, 05 data, model settings, voice input |
| `drafting.journey.ts` | [511] composer console and drafting sheets: slips, the desk and its keys, 联网, attachments, narrow window |
| `look.journey.ts` | Reduced motion (opacity-only, at most 120 ms), motion tiers and curves, worldline accents, fonts, wrapping, toasts and their stack, composer row, session list width, login verse by window size |
| `support/fixtures.ts` | `app` helpers (open a scenario, log in, send, find lines and sessions) and the console guard |
