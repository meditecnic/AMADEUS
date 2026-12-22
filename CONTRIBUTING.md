# Contributing

AMADEUS is a non-commercial fan project maintained by one person. Issues are
welcome in Chinese, English or Japanese. Please open an issue to discuss a
change before sending a pull request, so we can agree on its scope.

Read the [repository rules](AGENTS.md#repository-rules) before changing code.
Include the checks you ran and any platform limits in your pull request; CI runs
the frontend, backend, and Rust suites on Windows, and Linux checks do not
establish Windows acceptance.

## Install and check

Use Python 3.14 (`3.14.11`) in an activated virtual environment, Node.js 22
(`22.13+`), and Rust (for `desktop/src-tauri/`). Commands follow
`.github/workflows/ci.yml` and `desktop/package.json`.

Backend (from `backend/`):

```sh
python -m pip install --require-hashes -r requirements-dev.lock
python -m pip install ruff==0.17.2
python -m pytest -q -rfEsx
ruff check .
ruff check --config ruff.toml --extend-ignore B,TID251 ../.github/scripts ../packaging/windows
python ../.github/scripts/type_ratchet.py
```

`ruff` also keeps the import direction: services never import routers, and
`app/domain` imports neither. `type_ratchet.py` (needs Node.js) fails on a new
type error, and on a lower count until you run it with `--update`.

Frontend (from `desktop/`):

```sh
npm ci
npx tsc
npm run lint
npm test -- --maxWorkers=2
npm run build
```

Desktop shell Rust tests (Windows, from `desktop/src-tauri/`; create empty
gitignored `resources/backend` and `resources/licenses` directories if absent):

```sh
cargo test --locked
```

## Contribution rules

- Isolate development data. Before importing the backend outside pytest, set
  `AMADEUS_DATA_DIR` to a fresh temporary directory and leave `AMADEUS_DB_PATH`
  unset. Never use an installed app's data directory. Keep pytest's isolation
  in place.
- Use merge commits only when merging. Do not squash or rebase merges;
  `.git-blame-ignore-revs` depends on preserving the normalization commit ID.
- Do not add audio, voice model weights, or original game materials (character
  art, CG, logos, BGM, game screenshots, or anything derived from them); those
  belong only in the separately distributed asset pack. First-party generated
  images are allowed under [Generated images](#generated-images).
- Do not commit secrets or personal email addresses, including in commit
  metadata. Use an official GitHub noreply address.
- Let Git handle line endings. Text is stored as LF in Git and checked out as
  CRLF per `.gitattributes`. Do not bulk-convert files; from a clean repository
  root, `git add --renormalize . && git diff --cached --name-only --exit-code`
  must produce no staged diff.

## Generated images

- First-party generated images (textures, illustrations) may be added. Do not
  generate characters from the original work, and do not name the original work,
  its characters, or a living artist in prompts.
- Commit only final, cropped picks in WebP or PNG format, at most 500 KB each
  (app icons under `desktop/src-tauri/icons/` may also use SVG, ICO, or ICNS
  within 500 KB; README screenshots belong under `assets/screenshots/` as PNG or
  WebP). Git history is permanent.
- Register every new image in [assets/PROVENANCE.md](assets/PROVENANCE.md) in
  the **same commit**: file path, generator, date (`YYYY-MM-DD`), who generated
  it, and a link to a non-empty prompt section. CI enforces format, size, and
  same-commit registration.

Report security vulnerabilities privately using [SECURITY.md](SECURITY.md).
