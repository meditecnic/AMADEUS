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
