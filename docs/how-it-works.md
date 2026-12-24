# 技术细节

**中文** · [English](#under-the-hood)

```mermaid
flowchart LR
  subgraph Desktop["桌面端 (Tauri 2)"]
    UI["React 19 + TypeScript UI"]
  end
  subgraph Backend["Python 后端 (FastAPI, 本机回环, 系统分配端口)"]
    WS["/ws/chat 流式对话"]
    Persona["人格 + 提示词编译"]
    Mem["记忆: SQLite + jina"]
    Tr["字幕翻译"]
    TTS["TTS 队列"]
  end
  LLM["大模型服务<br/>(DeepSeek / GLM / OpenAI / Gemini / OpenAI 兼容)"]
  Sovits["GPT-SoVITS (可选)"]
  UI <--> WS
  WS --> Persona --> LLM
  Mem -- "常驻事实 + 过往经历" --> Persona
  WS --> Tr --> LLM
  WS --> TTS --> Sovits
```

- **单轮对话链路**：前端通过 WebSocket 发送消息，后端捞出当前世界线的常驻事实、匹配到的事实和相关过往经历，拼进人格提示词后流式请求日语回复。使用 DeepSeek 时，如果模型判断需要翻旧账，还会主动调用 `recall_memory` 工具，按自己想到的词或日期翻出以前聊天的原话（附件、网页内容和删过的不会翻出来），再生成。每句日语写完立刻推给前端，字幕翻译和语音各自走独立队列，不卡正文，晚到的字幕会在本轮结束时补齐。
- **本地记忆与检索**：事实和经历全部落在本地 SQLite，写入时用 `jina-embeddings-v5-text-nano-retrieval`（768 维）建向量索引；即使嵌入模型没加载起来，也会自动退回关键词检索，不影响正常聊天。
- **召回实测**：接真实模型（`deepseek-flash`）跑过一轮端到端实测——21 道需要翻以前聊天的题答对 20 道，22 道寒暄、闲聊、写代码和翻译之类的题 0 次误翻（自编题和虚构聊天，每题一次，数字仅代表该测试集与当时环境）。
- **打包与自动化验收**：Tauri 外壳把 PyInstaller 冻结的 Python 3.14 后端（连同嵌入模型）一起打进 NSIS 安装包；后端监听系统分配的随机本机端口，同一数据目录单实例运行，关窗时后端随主进程彻底退出。每次打包，CI（`.github/workflows/release.yml`、`packaging/windows/`）都会先做冻结后端自检，再到干净的 Windows 上跑 `install_smoke.py`，逐项验证静默安装、登录连本地模型端点、单实例、关窗进程全清、除登录后更新检查外无意外外连、卸载保留数据；发版前还会跑旧版升级演练，并用 `verify_update_signature.py` 核对更新签名。
- **安全与隔离**：WebSocket 校验 Origin；安装版的 API 密钥存在 Windows 凭据管理器里，源码运行默认只放内存。


---

## Under the hood

- **One chat turn.** The UI sends your message over a WebSocket. The backend loads the active worldline's resident facts, facts that match the message, and related past experiences into the persona prompt, then streams the Japanese reply. With DeepSeek, the model can call `recall_memory` to look back: it gives words or dates of its own and gets the lines you both really said in earlier conversations, never attachments, web results or anything you deleted. That adds a second model pass. Each sentence is sent as soon as it is complete; subtitles and speech follow on their own queues and may arrive after the turn ends.
- **Memory.** Facts and experiences live in local SQLite, embedded on write with `jina-embeddings-v5-text-nano-retrieval` (768 dimensions). If the embedding model fails to load, retrieval falls back to keyword matching and chat keeps working.
- **Measured recall.** In an end-to-end run against a real model (`deepseek-flash`), 20 of 21 questions about earlier conversations were answered correctly, and none of 22 greetings, small talk, coding and translation prompts made it look back. The questions and conversations were made up for the test and each was asked once; the result covers that set and environment only.
- **Installer.** The Tauri shell bundles the PyInstaller-frozen Python 3.14 backend (with the embedding model) into an NSIS installer, starts it on a system-assigned loopback port, allows one instance per data directory and stops it cleanly on exit. Every packaging run in CI (`.github/workflows/release.yml`, `packaging/windows/`) self-checks the frozen backend, then runs `install_smoke.py` on a clean Windows runner: silent install, login and a local model endpoint going online, single instance, full process exit on close, a check for unexpected outbound traffic with the post-login update check allowed, and an uninstall that keeps user data. Release builds also verify upgrade paths and the update signature (`verify_update_signature.py`).
- **Security.** WebSocket connections are origin-checked. Installed builds keep API keys in the Windows Credential Manager; source runs keep them in memory by default.
