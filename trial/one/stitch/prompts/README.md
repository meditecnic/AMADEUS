# Prompts for Generating One-Line Inner Notes

Three short Japanese prompts for DeepSeek Flash, taking a raw conversation transcript and outputting either a 1–2 sentence Japanese note with `(day X lines Y-Z)` (allowing two sources across different days) or `なし` when nothing is worth keeping. All three distinguish who proposed, who agreed, and who later changed their mind.

- `v1-direct.txt`: Direct rule-based instruction (extract shared idea, joke, or unfulfilled promise plus who proposed/agreed/changed mind).
- `v2-first-person.txt`: First-person inner-memo framing explicitly defining `私` (respondent) vs. `相手` (speaker).
- `v3-contrast.txt`: Keep-vs-drop filter first, calibrating useless little jokes (like the subway pigeon monthly-pass joke) against casual offhand/quiet exchanges (like staring at a ceiling bug).
