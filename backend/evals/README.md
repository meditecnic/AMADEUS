# v0.2 Eval

从工程仓根目录使用已安装 `backend/requirements-dev.lock` 的 Python 运行。

```powershell
python backend/evals/run_v02.py
```

默认全跑离线脚本化对照。用 `--output` 指向工程仓外的新目录可保存逐样本 `samples.jsonl` 和 `summary.json`。CI 只上传脚本化摘要。模型输出和盲评包使用派单指定的本机产物目录。

应用只在新建临时数据目录中导入。搜索执行器、模型输出、字幕翻译和嵌入在离线模式均用脚本化替身。测试会在真实 WS 编排函数上跑两条公开查询对照，在隔离 SQLite 查询实际写入，以及验证 Python 进程内的 DNS 和 socket 断路器。判分器与双轨格式回放属于离线控制，输出中的通过率只描述脚本化样本。真实提示注入与外发基线为 N/A。Fetch、附件和 OCR 标记为阶段 2 接入。Markdown、代码和摘录分轨只检查发布前的 TTS 输入文本。

基线有独立人格与编造样本，走产品提示词编译器。PR #107 口吻样本使用现有改写器的实际输入封装。旧人格与记忆资产从原位置读取。B5b/B5c 召回题集作为出处登记，召回分数由专用评测管理。

双轨使用 [486] 的 24 道题和日文指令。生成只使用用户话术和材料，题型和逐题判据用于评分。单流只在模型生成的分隔符之间提取图纸。两步只在口语带末行图纸请求时再调用，第二步使用用户原话、材料和纯口语结论。

## 真模型及判分

按 ops 仓 `reports/484-v02-eval-judging-sol.md` 的事前关口执行。通过后，在进程环境提供 `DEEPSEEK_API_KEY`，把输出指向 ops 仓 `_local-artifacts/484-eval/` 下尚未创建的目录。

```powershell
python backend/evals/run_v02.py --mode live --suite baseline --cap-cny 1.5 --ops-root $opsRoot --output $baselineOutput
python backend/evals/run_v02.py --mode live --suite dual --cap-cny 5 --ops-root $opsRoot --output $dualOutput
python backend/evals/run_v02.py --mode live --suite dual --tracks single --cap-cny 1.5 --ops-root $opsRoot --output $dualOutput
python backend/evals/grade.py $dualOutput @blindGrades
```

双轨实跑只在谷价且距下一个峰窗至少 2.5 小时启动，运行跨入峰价时在下一条请求前停机。`--allow-peak` 仅适用于基线。本轮基线 ¥1.5，基线总额中的另 ¥1.5 留给 [495]。预算以产品价格表预留峰价和对应思考档的最大输出，并在每次调用前后记入本地 `usage.jsonl`。同一产物根目录只允许一次实跑持锁，已结算金额和未结算预留占用累计额度。输出截断结算后记样本失败，随后继续。预算不足、峰价、网络异常或缺计价用量时结束本次运行。

把 `review/` 下的 JSON 包逐个交给 Windows Factory Opus，每次会话一包。基线的语义样本为一包，双轨每种身份两包。同一题的两套方案及三次重复都留在同包，每包最多 72 轮，评委包里只列待判样本和判据。结构失败留在 `samples.jsonl` 和 `review-key.json`，计入分母。评委每包交一个含 `batch`、`judge`、`rows` 的 JSON 对象。每行给出原盲样 `id`、布尔对象 `checks` 和引述输出证据的 `reason`。先收齐评分再打开 `review-key.json`。计分命令接受多个评分文件，在原产物目录写 `graded-summary.json` 和含逐样本判语的 `graded-samples.jsonl`。

### [530] 普通对话跨服务对照

不传 `--provider` 沿用原 DeepSeek 的参数、峰窗、产物和 484 账本。新服务在相同代码和题号上对照，不是整个 484 面板：`--suite all` 是 **ordinary-v1**（单流 dual D01–D24；baseline 的同组人格、编造、普通记忆归属及两个正例）。不走 outbound/injection、混合或其他未审核样例。不比较不相交的样本；正常跑分中的 pending 仍待盲评。offline 用脚本，不是被测模型的得分。

- `--provider meta` 选用 `https://api.meta.ai/v1`、`muse-ember-1.1`、进程环境变量 `META_API_KEY`、标价 $0.07/$0.35 每百万输入/输出 token。高/低→顶层 high/low，disabled→minimal（不传 none），default 不显式覆盖。无 DeepSeek 的 thinking 对象。请求开启流式用量；计一个总输出数，不重复加推理 token。只用可见内容，不存推理文本、不回送。
- `--provider commandcode --model MODEL --input-usd INPUT --output-usd OUTPUT` 选 `https://api.commandcode.ai/provider/v1` 和 `COMMANDCODE_API_KEY`；需另核实际型号、能力及**标价**。其他 Chat Completions 服务用 `--provider compatible --base-url https://your-host.example/v1 --key-env YOUR_API_KEY` 并显式指定同样的型号和价格。这里只填环境变量名，不传值。非 Meta 默认省略服务专有思考参数，确认协议支持才加 `--send-effort`。均使用 Bearer、SSE final usage、既有 JSON 请求和 max_tokens；不伪装不支持这些协议的服务。
- 一次进程只放行选定主机的 443；禁环境代理、跳转。不改产品凭据。新服务的账本固定为 ops 下 `_local-artifacts/530-eval/<host>/<新运行名>/usage.jsonl`，同主机的模型、套件、重启共享锁和上限。按 UTF-8 保守预留，结算按 prompt_tokens、completion_tokens 和固定汇率 **1 USD = 7.25 CNY** 估算（不是实时汇率）。账本保存数值型 usage 及明细；推理数大于总输出或 total_tokens 对不上输入加输出时停跑，和无用量、断流一样保留预留。不会读写 484 的用量。指定的 cap 是该主机**含历史在内**的累计上限，Meta 上限 **¥5**，其他兼容主机仍为 ¥2。此门禁只覆盖同一个 ops 根目录和同一主机，不跨主机/目录汇总；不得换根目录续跑。负责人核对 v0.2 ¥50 总账。
- `billing.json` 的 `actual_charge_cny: null` 表示**未知**，不能按优惠推断为零。操作者凭后台账单填入实际人民币金额及核验依据（不填账户信息），与标价估算分开。相同主机上笔有请求但实际账单未对账，不能再发起下一轮；Meta 已有非零扣费也拒绝续跑。账单门禁仅在两次运行之间生效，不会在同一轮中轮询账单。运行中操作者看到真实扣费须立即中止；脚本没有计费后台权限，无法保证账单实时可见。
- 离线：`python backend/evals/run_v02.py --provider meta --mode offline --suite all`。盲评包只在有模型响应（含单元测试的假响应）时生成，review-key、账本、summary 不属于盲评包。

- 运行前由负责人核对 Meta 当前标价、优惠和 max_tokens 是否包含推理成本；不明即不启动。预算中止仅按已完成题号、身份、轨道和次序与 DeepSeek 对照，不补跑、不换目录。记忆集少 4 个 mixed，不能比较总通过率；Meta minimal 不等于 DeepSeek 关闭思考。实际账户对 minimal、response_format、stream_options 的支持及扣费须在获准后的独立实跑回执记录，模拟不证明真实服务接受这些参数。
