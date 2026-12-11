# Working in AMADEUS

## Repository rules

- Merge with merge commits only (no squash/rebase; `.git-blame-ignore-revs` depends on commit IDs).
- Never commit secrets or personal emails in files or commit metadata.
- Never add audio, voice weights, or original game materials (art, CG, logos, BGM, screenshots, or derivatives; those belong in the external asset pack).
- First-party generated images: never generate original-work characters or name the work, characters, or living artists in prompts; commit only final picks.
- Before importing `app` outside pytest, set `AMADEUS_DATA_DIR` to a fresh temp dir and unset `AMADEUS_DB_PATH`; never point dev code at user data.
- Preserve cross-module interfaces unless requested: WebSocket messages/close codes, audio, memory APIs, model services, `prompt_compiler`, ports, startup tokens.
- Linux checks do not establish Windows acceptance.
- Test public contracts and observable behavior (`contracts/protocol.v1.json`, HTTP/WS frames, UI accessibility/results); do not bind tests to private attributes, internal helpers, or CSS/source literals.
- Pin real bug regressions as black-box tests that fail on pre-fix code; when a protocol contract changes, update `contracts/protocol.v1.json` first and keep backend and `dev-mock` checks green against it.
- Read `DESIGN.md` before changing architecture, module boundaries, or safety/data/protocol invariants.
- Agent skills live in `.agents/skills/`; read its `LOCAL.md` before using one. Before opening a PR, run `deslop` and `no-comments` on your own changes, write the PR body with `pr`, and close out with `full-stop` (never merge, never force push).
