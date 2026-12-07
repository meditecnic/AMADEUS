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
python backend/evals/run_v02.py --mode live --suite baseline --cap-cny 3 --ops-root $opsRoot --output $baselineOutput
python backend/evals/run_v02.py --mode live --suite dual --cap-cny 5 --ops-root $opsRoot --output $dualOutput
python backend/evals/grade.py $dualOutput @blindGrades
```

双轨实跑只在谷价时段启动，运行跨入峰价时在下一条请求前停机。`--allow-peak` 仅适用于基线。审计只向官方 DeepSeek `chat/completions` 发请求，预算以产品价格表预留峰价和最大输出，并在每次调用前后记入本地 `usage.jsonl`。同一产物根目录只允许一次实跑持锁，所有历史账本的已结算金额和未结算预留都占用各阶段累计额度。遇到预算余量不足、上报缺失或输出截断时结束该次运行，保留此前样本。基线覆盖记忆、编造与人格的实跑子集。

把 `review/` 下的 JSON 包逐个交给 Windows Factory Opus，每次会话一包。基线的语义样本为一包，双轨按方案与身份每格最多 72 轮一包。每包含判法、判据和结构失败样本。评委按照包内 `checks_by_category` 只给待判样本打分，每包交一个含 `batch`、`judge`、`rows` 的 JSON 对象。每行给出原盲样 `id`、布尔对象 `checks` 和引述输出证据的 `reason`。先收齐评分再打开 `review-key.json`。计分命令接受多个评分文件，在原产物目录写 `graded-summary.json`。
