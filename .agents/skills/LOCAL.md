# 本仓 skill 的本地口径

上游 skill 的正文原样保留（来源见同目录 `README.md`），本仓的口径写在这里。用本目录任一 skill 前先读这一页。上游写法和本仓 `AGENTS.md` 冲突的，以 `AGENTS.md` 为准；派单写得更严的，照派单。

## 通用

- 上游写的「the user」，指派单人：U，或者 C 转来的派单。提到 U 不用「他」「她」。
- 上游让读的 `GLOSSARY.md`，本仓没有，读 ops 仓根的 `GLOSSARY.md`。
- 回执用中文写，用词照 ops 的 `GLOSSARY.md`，一个东西一个叫法。
- 上游提到、本仓没带的 skill，一律不去找、不去装，按下面各条替代。

## 推送和合并

- 不 force push，`--force-with-lease` 也不行。
- 已推的分支不 rebase。跟进 `main` 用 merge commit 合进来（`AGENTS.md`：只用 merge commit）。
- 不合并，不开 auto-merge，不进 merge queue，不推 `main`，不绕分支保护。
- PR 开 draft，等 C 审、U 批。不自己把 PR 转成 ready。
- `full-stop`、`full-send` 里允许的 rebase、`--force-with-lease`、合并，在本仓一律不行。

## 各 skill

- **full-stop**：收尾照它的「Stop at the gate」核一遍（CI、头号、可合并），交回时报 PR 链接、头号、CI 结果、怎么证明的、还剩什么风险。它说的「ready to merge」在本仓指 draft PR 的 CI 全绿、等 C 审；不把 PR 转成 ready，不加 `WIP:` 前缀。它赋予的测试许可不压过 `AGENTS.md` 和派单的限制：不碰用户数据，不调真实模型或 TTS（派单写明上限的除外），不占用正式端口起真实后端。T3 Code 的 `watch_pull_request` 本仓没有，不用。
- **full-send**：只当 `full-stop` 的参考读（已设 `disable-model-invocation: true`）。第 3 步 `sol-loop` 跳过（U 12-11 定不用）；第 4 步 `file-pr` 换成 `pr`；第 5 步 `babysit-pr` 没带，worker 自己把 CI 跑绿再交回，交回之后盯 CI 是 C 的事；第 6 步合并不做。它的「Asking the user」照做：问不了就停在 draft，回执第一句写问题。
- **no-comments**：
  - 范围只限本 PR 改到的行，不扫全仓，不碰本 PR 没改的注释。
  - 不删：许可头；`noqa`、`type: ignore`、`pyright: ignore`、`@ts-expect-error` 这类类型检查和 lint 忽略；契约和协议说明（`contracts/protocol.v1.json` 相关、WebSocket 消息和关闭码、HTTP 接口的说明）；`DESIGN.md` 要求留的注释。Comment Sicko 报了这些，一律驳回。
  - 子代理：Claude Code 用 `.claude/agents/comment-sicko.md`，Factory 用 `.factory/droids/comment-sicko.md`，`subagent_type` 都填 `comment-sicko`。召唤不了子代理的工具（Antigravity，或 Windows 上软链接没展开的 Claude Code），读 `.agents/agents/comment-sicko.md`，照它的内容自己执行一遍，回执写明「未用子代理」。
  - 正文提到的 `poteto-mode` 没带，推理档位按派单或默认；`/why` 换成 `git log`、`git blame` 和 ops 的 `DECISIONS.md`、`dispatch/`、`reports/`；`/architect` 没带，需要改形状时只在 PR 说明里写草图，不扩大范围。第 5 步要等批准的地方，等 C 或 U 回话；无人值守就照它写的删掉并在回执列为未落实的约束。
- **deslop**：范围同 `no-comments`，只动本 PR 改到的行；不改行为，例外同上。Python 里的 `cast(Any, …)`、`# type: ignore` 对应上游说的「cast to any」，只删本 PR 新加的。
- **pr**：PR 说明照它的结构写（Summary、Evidence、Merge Danger）。不写会话链接，不写 `Co-Authored-By`，否则 `guards` 判红。标题末尾照现有惯例带括号署名。Evidence 贴命令输出或测试结果；截图不进仓、不贴含原作素材的图。
- **tdd**：照 `AGENTS.md`，测公开契约和看得到的行为（`contracts/protocol.v1.json`、HTTP/WS 帧、UI 可访问性和结果），不绑私有属性、内部 helper、CSS 或源码字面量。「先和 user 确认 seam」：派单写了就照派单；没写就按上面的公开契约选，在 PR 说明里列出选了哪些 seam、各自能抓什么，不停下来等。`codebase-design` 没带，不调用；重构那步交给审查。
- **diagnosing-bugs**：真 bug 要钉成黑盒回归测试，这条测试在修之前的代码上必须失败；PR 说明写明在修前跑过、红了。复现时照 `AGENTS.md` 设好 `AMADEUS_DATA_DIR`，不碰用户数据。`scripts/hitl-loop.template.sh` 是模板，复制到临时目录改了再跑，不在仓里改它。
- **benchmark-checklist**：报速度、延迟、体积数字之前先过一遍。回执写明跑了几次、在什么环境跑的（机器、系统、Python/Node 版本、冷启动还是热启动）。Linux 上测的数字不代表 Windows。

## 软链接

`.claude/skills/<name>` 和 `.claude/agents/comment-sicko.md` 是软链接，正本在 `.agents/`。`.factory/droids/comment-sicko.md` 不是软链接，是 `.agents/agents/comment-sicko.md` 逐字节相同的拷贝，改正本时两边一起改（`cmp` 核一下）。Windows 上 `core.symlinks` 没开时，检出出来是一个内容为路径的普通文件，Claude Code 读不到这几个 skill 和子代理。要用就开 Windows 开发者模式，`git config core.symlinks true`，再 `git checkout -- .claude` 重新检出。Factory 和 Antigravity 读 `.agents/skills/`，Factory 的 droid 是拷贝，都不受影响。
