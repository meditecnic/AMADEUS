# skills

Two agent skills kept with the code. Codex, Factory and Antigravity read `.agents/skills/`; Claude Code reads
`.claude/skills/`, where each entry is a symlink to this directory. Where a skill and `AGENTS.md` disagree,
`AGENTS.md` wins.

Both are MIT, taken from upstream with only a Chinese trigger phrase added to `description`.

| Skill | Upstream | Commit | Licence |
|---|---|---|---|
| `benchmark-checklist` | `cursor/plugins` `pstack/skills/benchmark-checklist` | `8b41f6814e682e6c9614ab8537724a0dc72bdc3a` | `LICENSES/pstack-MIT.txt` |
| `diagnosing-bugs` | `mattpocock/skills` `skills/engineering/diagnosing-bugs` | `de544d8daf3a6da0c6e55fee8b0c136bef0b1b8e` | `LICENSES/mattpocock-skills-MIT.txt` |

To add one: put it here, add the symlink under `.claude/skills/`, allow both paths in `.gitignore`, and add a row.
