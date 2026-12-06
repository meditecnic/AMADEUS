# Working in AMADEUS

## Repository rules

- Merge with merge commits only (no squash/rebase; `.git-blame-ignore-revs` depends on commit IDs).
- Never commit secrets or personal emails in files or commit metadata.
- Never add audio, voice weights, or original game materials (art, CG, logos, BGM, screenshots, or derivatives; those belong in the external asset pack).
- First-party generated images: never generate original-work characters or name the work, characters, or living artists in prompts; commit only final picks.
- Before importing `app` outside pytest, set `AMADEUS_DATA_DIR` to a fresh temp dir and unset `AMADEUS_DB_PATH`; never point dev code at user data.
- Preserve cross-module interfaces unless requested: WebSocket messages/close codes, audio, memory APIs, model services, `prompt_compiler`, ports, startup tokens.
- Linux checks do not establish Windows acceptance.
