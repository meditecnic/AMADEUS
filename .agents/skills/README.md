# skills

写码一侧的 agent skill。Factory droid 和 Antigravity 读 `.agents/skills/`；Claude Code 读 `.claude/skills/`，那边每一项都是指向这里的软链接。用法和本仓口径见 `LOCAL.md`，用任一 skill 前先读它。

新增 skill 放这里，再做三件事：`.claude/skills/` 加同名软链接，`.gitignore` 里给目录和软链接各加一行放行，下表加一行。`.gitignore` 只放行列出来的路径，`.agents/`、`.claude/`、`.factory/` 下别的东西（包括本机旧的 `amadeus-*` 规则和 skill）一律照旧忽略。

## 借来的（MIT，许可证在 `LICENSES/`）

正文一字不改，附属文件整个目录带上。改动只在 frontmatter：`description` 末尾加了中文触发词，`full-send` 加了 `disable-model-invocation: true`（它只给 `full-stop` 当参考读，不单独触发）。上游 SHA-256 是下载时的原文件，`SKILL.md` 改过 frontmatter，所以和本地文件对不上；附属文件没改，对得上。

| skill | 来源 | 上游提交 | 上游 `SKILL.md` SHA-256（前 12 位） | 本地改动 |
|---|---|---|---|---|
| `no-comments` | `cursor/plugins` `pstack/skills/no-comments` | `8b41f68` | `054a46f2662c` | 加中文触发词 |
| `deslop` | `cursor/plugins` `cursor-team-kit/skills/deslop` | `8b41f68` | `2f7b7def74af` | 加中文触发词 |
| `benchmark-checklist` | `cursor/plugins` `pstack/skills/benchmark-checklist` | `8b41f68` | `5efd79495e3e` | 加中文触发词 |
| `full-stop` | `t3dotgg/tstack` `skills/full-stop` | `1b7c50e` | `f872d73c6db0` | 加中文触发词 |
| `full-send` | `t3dotgg/tstack` `skills/full-send` | `1b7c50e` | `837647684178` | 加 `disable-model-invocation: true` |
| `pr` | `mattpocock/skills` `skills/engineering/pr` | `de544d8` | `ab63f1cf7864` | 加中文触发词 |
| `tdd` | `mattpocock/skills` `skills/engineering/tdd` | `de544d8` | `5505d25bbaa8` | 加中文触发词 |
| `diagnosing-bugs` | `mattpocock/skills` `skills/engineering/diagnosing-bugs` | `de544d8` | `849198df88cd` | 加中文触发词 |

附属文件（未改，SHA-256 前 12 位）：

| 文件 | 来源 | SHA-256 |
|---|---|---|
| `../agents/comment-sicko.md`（`no-comments` 召唤的子代理） | `cursor/plugins` `pstack/agents/comment-sicko.md` | `0fb37221ab2a` |
| `full-stop/agents/openai.yaml` | `t3dotgg/tstack` | `6029e872a883` |
| `full-send/agents/openai.yaml` | `t3dotgg/tstack` | `8a1e8ce04a77` |
| `pr/CREDITS.md` | `mattpocock/skills` | `a7a087127665` |
| `pr/agents/openai.yaml` | `mattpocock/skills` | `2295b586624d` |
| `tdd/tests.md` | `mattpocock/skills` | `859f9e592c18` |
| `tdd/mocking.md` | `mattpocock/skills` | `3ceb807fdf4a` |
| `tdd/agents/openai.yaml` | `mattpocock/skills` | `ea6f01cf1b8c` |
| `diagnosing-bugs/scripts/hitl-loop.template.sh` | `mattpocock/skills` | `35103539fc36` |
| `diagnosing-bugs/agents/openai.yaml` | `mattpocock/skills` | `3e430dbe4334` |

上游完整提交号（12-11 抓取）：

- `cursor/plugins` `8b41f6814e682e6c9614ab8537724a0dc72bdc3a`
- `t3dotgg/tstack` `1b7c50ecfdd85154180fa0282a75a7f635ea451e`
- `mattpocock/skills` `de544d8daf3a6da0c6e55fee8b0c136bef0b1b8e`

## 版权方

| 许可证文件 | 版权方 | 覆盖 |
|---|---|---|
| `LICENSES/pstack-MIT.txt` | Lauren Tan（poteto） | `no-comments`、Comment Sicko、`benchmark-checklist` |
| `LICENSES/cursor-team-kit-MIT.txt` | Cursor | `deslop` |
| `LICENSES/tstack-MIT.txt` | Theo Browne | `full-stop`、`full-send` |
| `LICENSES/mattpocock-skills-MIT.txt` | Matt Pocock | `pr`、`tdd`、`diagnosing-bugs` |

`pr` 的 Summary 一节按上游 `pr/CREDITS.md` 的说法，几乎逐字取自 Dex Horthy（Humanlayer）的 `show-me` skill，署名保留在该文件和 `pr` 的 frontmatter 里。

## 子代理放在哪

Comment Sicko 的正本是 `.agents/agents/comment-sicko.md`，和上游 `pstack/agents/` 与 `pstack/skills/` 并排的布局一致。

- Claude Code：`.claude/agents/comment-sicko.md`，软链接。
- Factory：`.factory/droids/comment-sicko.md`，**普通文件，和正本逐字节相同的拷贝**（Windows 检出默认不开软链接，软链接会变成一行路径，Factory 会把它当坏掉的 droid）。改正本时两边一起改。Factory 文档写明项目 droid 放 `<repo>/.factory/droids/`，frontmatter 只要求 `name`，`Task` 的 `subagent_type` 填 droid 名；能直接用，但未实测。
- Antigravity：没有按名字召唤的子代理，照 `LOCAL.md` 直接执行那份文件。

## 不收的

- `babysit-pr`（tstack）：靠作者自己的 T3 Code 和 `pr-wait` 脚本；盯 CI 在我们这里是 C 的事。
- `sol-loop`、`council`（tstack）：U 12-11 定不用。`full-send` 第 3 步要用 `sol-loop`，本仓跳过，见 `LOCAL.md`。
- `no-comments`、`full-send`、`tdd` 正文里提到的其他 skill（`poteto-mode`、`why`、`architect`、`principle-*`、`file-pr`、`codebase-design`、`code-review`）没带，各自怎么替代见 `LOCAL.md`。
- 协作那一侧的 skill（`ketchup`、`bro`、`unslop`、`grill-me` 等）在 ops 仓，不放这里。
