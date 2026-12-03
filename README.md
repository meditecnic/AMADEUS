# AMADEUS

**我做了一个可以在自己电脑上和牧濑红莉栖说话的桌面应用。**

她用日语回你，屏幕上同步出中文字幕。聊过的事她会记下来，你能翻出来看，也能让她忘掉。（Amadeus 的人格设定基本上就是参考官方小说和相关资料）里面做了两条世界线：**STEINS;GATE** 和 **β**。两边各自聊各自的、记各自的，界面也完全是两套样子。（sg 线相当于是架空的，在现实中红莉栖还活着的情况下，诞生的 Amadeus；加了些设定，你在 sg 线提到真实红莉栖，Amadeus 还会争风吃醋。）

这是一个非官方、非商业的粉丝作品，和官方没有任何关系。仓库里没有原作的图像、音频和视频文件。登录页右下角那 6 行英文引自原作标题画面，跃迁动画则是我参考原作镜头用程序重做的。 · [English](#english) · [日本語](#日本語)

![Salieri login terminal](assets/screenshots/salieri-login.png)

| | |
|---|---|
| ![SG worldline chat](assets/screenshots/sg-chat.png) | ![β worldline chat](assets/screenshots/beta-chat.png) |
| ![Worldline shift transition](assets/screenshots/worldline-shift.png) | ![Memory star map](assets/screenshots/memory-star-map.png) |

*截图是没放原作素材包时截的，所以舞台上是自制的占位画面，记忆图谱里填的也是测试数据。*

## 现在做到哪了

从 6 月中旬动手到现在，前前后后做了大约五个月。**Windows 安装包已经打出来了**，我拿一台干净的 Windows Server 2022 虚拟机把安装、对话、记忆、重启、卸载保留数据这套 10 项验收完整跑过了一遍。现在每次打包，CI 也会在干净的 Windows 上自动装一遍、查一遍。**这版是 v0.1.1**，已发布的安装包在 [GitHub Releases](https://github.com/meditecnic/AMADEUS/releases/latest)。

目前能用的功能：

- 日语对话配中文字幕——回复一句一句流出来，每句日语配一句中文。翻译慢一点没关系，不会卡住正文，漏翻了也会直接标出来。
- 长期记忆全存在你自己电脑上。她记了什么，进档案页都能看、能改、能删，想直观一点也可以去记忆图谱里逛一逛。清空某段对话的时候，可以把只属于那段对话的记忆一并抹掉。
- **STEINS;GATE** 和 **β** 两条世界线各有各的人格、会话、记忆和界面风格，对话和记忆分开存（模型连接设置两边共用）。在右上角「**系统 → 世界线**」就能切，两边聊着的会话和没发出去的草稿都会留着。跃迁动画看腻了，点一下或者按 Esc 就能跳过。
- 模型自己选着接就行：DeepSeek、智谱 GLM，或者任何兼容 OpenAI 接口的服务（本地跑的也行）。想联网搜索的话，可以配 Tavily 或 Firecrawl。
- 想听她开口说话也行，接上本机的 GPT-SoVITS 就能念出来，配法写在后面的「[语音](#语音可选)」。
- 所有服务都只监听本机回环地址。聊天内容只发给你自己配的模型服务，只有在你开了联网搜索时，搜索词才会发给你选的搜索服务。用安装版的话，登录后 `desktop.exe` 还会连 GitHub 检查更新。

英文和日文界面后面也会补上。不过不管切到哪种界面她都说日语：英文界面配英文字幕，日文界面就干脆不显示字幕了。

## 技术细节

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
  LLM["大模型服务<br/>(DeepSeek / GLM / OpenAI 兼容)"]
  Sovits["GPT-SoVITS (可选)"]
  UI <--> WS
  WS --> Persona --> LLM
  Mem -- "常驻事实 + 过往经历" --> Persona
  WS --> Tr --> LLM
  WS --> TTS --> Sovits
```

聊起来的时候，前端走 WebSocket 把你的话发给后端。后端会捞出当前世界线的常驻事实、跟这句话对得上的事实以及相关的过往经历，拼进人格提示词，再去流式请求日语回复。用 DeepSeek 时，如果模型觉得要翻旧账，还会自己调 `recall_memory` 工具把其余事实找出来再生成一遍。每句日语一写完就先推给前端，字幕翻译和语音各自走单独的队列，所以翻译慢了不拖正文，字幕晚到的话也会在这一轮结束后补齐。

记忆里的事实和经历都存在本机 SQLite，写入时用 `jina-embeddings-v5-text-nano-retrieval`（768 维）建向量索引。万一嵌入模型没加载起来，会自动退回关键词检索，聊天本身不受影响。之前接真实模型（`deepseek-flash`）跑过一轮端到端召回实测：12 道要翻旧事实的题全都调了记忆，4 道用不上的对照题一次也没误调（当然，这个数字只代表那套题和当时的环境）。

打包这边是用 Tauri 外壳把 PyInstaller 打好的后端（连着嵌入模型）一起塞进 NSIS 安装程序。启动时后端跑在系统随机分配的本机端口上，同一个数据目录只允许开一个实例，关窗口的时候后端跟着一起退出。每次打包，CI（`.github/workflows/release.yml`、`packaging/windows/`）都会先自检打包好的后端，再拉一台干净的 Windows 跑 `install_smoke.py`，把静默安装、登录并连上本地模型端点、单实例、关窗后进程全退干净、登录后的更新检查以外有没有意外的外连、卸载后数据还在这些全都验一遍；发版前还会用 `verify_update_signature.py` 核对自动更新签名。安全上，WebSocket 会校验 Origin，安装版的 API 密钥存在 Windows 凭据管理器里，源码运行默认只放内存。

质量把关上，合并前交另一家的模型对着规格独立审查：代码过测试，界面看实机截图，安装包拉干净 Windows 跑一遍。

## 这个项目是怎么做出来的

5 个月、134 个已合 PR、后端 4,036 条加前端 1,216 条自动化测试、Windows CI 3 个 job、#82 起连续 36 个已合 PR 全部异厂审查——这些都是我一个人当 operator，带着多家厂商的 AI 编程代理分角色协作推出来的。拆包派单、写码、异厂盲审、Windows 真机实跑、带预算上限的真实模型复跑，每一步都留了记录，PR、提交和 CI 都能直接点开核对（审查报告和裁定记在私有协作仓）。具体的协作规矩、脱敏样板，以及 4 个单测和 CI 都漏掉、靠这套流程抓出来的真实 bug，看 [工程实践与案例总览](docs/engineering/README.md)。

## 安装与常见问题

桌面版目前只支持 **Windows 10/11（64 位）**。去 [GitHub Releases](https://github.com/meditecnic/AMADEUS/releases/latest) 下最新的 `Amadeus_<版本>_x64-setup.exe` 就行。以后出新版本，「系统」按钮上会有提示，在「系统 → 关于」里点一下就能更新，聊天记录和设置都留着。

- 装的时候要是弹出 SmartScreen 提示「未知发布者」，别慌——个人项目，实在还没买代码签名证书。确认是从本仓库 Releases 下的、校验和也对得上（看下一条），点「**更多信息 → 仍要运行**」就可以。
- 想核对安装包的话，发布页会附 `SHA256SUMS.txt`。在 PowerShell 里跑一下 `Get-FileHash .\Amadeus_<版本>_x64-setup.exe -Algorithm SHA256`，跟文件里对应那一行比对（不分大小写），完全一致再装。
- 如果电脑上还没装 WebView2 运行时，安装程序会自动联网装上，这一步需要连着网。
- 日志默认放在 `%LOCALAPPDATA%\com.amadeus.desktop\logs`，要是自己设了 `AMADEUS_DATA_DIR`，就在 `<AMADEUS_DATA_DIR>\logs` 里。
- 遇到 Bug 欢迎直接来 [GitHub Issues](https://github.com/meditecnic/AMADEUS/issues) 提！不过贴日志和截图之前记得看一眼，**千万别把 API 密钥、令牌和聊天内容贴出来**。

## 本地开发运行

本地跑有两种模式，都是在浏览器里打开 http://localhost:1420（Linux 上也能跑）：只想看看界面就用**本地 mock**，想接模型真聊就起**真实后端**。

```powershell
git clone https://github.com/meditecnic/AMADEUS.git
cd AMADEUS
```

### 1. 只看界面（本地 mock）

这个模式只需要 **Node.js 22.13+**（20.x 要 20.19+），不用装 Python，也不用填 API 密钥、模型和语音。在仓库根目录下跑：

```powershell
cd desktop
npm ci
# 之前设过连真实后端的变量的话，先清掉
Remove-Item Env:AMADEUS_DEV_MOCK -ErrorAction SilentlyContinue
npm run dev -- --port 1420 --strictPort
```

浏览器打开 http://localhost:1420/?scenario=streaming ，等 USER ID 自动打完 `Salieri`，默认没设启动口令，直接按 Enter 就进工作台了。想看启动口令页的话，打开 http://localhost:1420/?scenario=login-passcode ，输公开的本地测试口令 **`Gott würfelt nicht`** 登录就行。（算是原作的一个小彩蛋吧，后续我也会做些调整）进去随便发一句话，会收到三组预设的日语回复和中文字幕。这里的会话和记忆全都是测试数据，改了也只留在开发服务器内存里，一重启就还原。

mock 只在开发服务器里生效，打生产包的时候会被剔除。登录失败、空状态、离线、记忆档案这些其他场景可以看 [场景说明](desktop/src/dev-mock/README.md)、[场景文件](desktop/src/dev-mock/scenarios/) 和 [浏览器走查说明](desktop/validation/README.md)。

### 2. 接模型真聊（真实后端）

想真聊的话，还需要 **Python 3.14** 和一个大模型服务的 API 密钥。开始之前先把上面那个 mock 开发服务器停掉。

Windows 上先把这两样装好：

1. **Visual C++ 2015–2022 运行库 (x64)**（[`vc_redist.x64.exe`](https://aka.ms/vs/17/release/vc_redist.x64.exe)）。这东西很坑：缺了它，装依赖时可能没报错，等到加载记忆用的 ONNX Runtime 才出问题，特别难查。
2. **Python 3.14**（[3.14.10](https://www.python.org/downloads/release/python-31410/) 的官方 Windows x64 安装包）。

建虚拟环境、装依赖（只用做这一次）：

```powershell
cd backend
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
cd ..
```

然后一条命令同时起前后端（`run_dev.bat` 调的也是同一个启动器）：

```powershell
# 在仓库根目录；开发单独用一个数据目录，别指向安装版的数据
$env:AMADEUS_DATA_DIR = Join-Path $env:LOCALAPPDATA 'amadeus-dev-data'
Remove-Item Env:AMADEUS_DB_PATH -ErrorAction SilentlyContinue
cd desktop
npm ci
npm run dev:real
```

启动器会自动生成一个临时本地 API 令牌交给前后端，哪边退出或者按 Ctrl+C 两边会一起停。后端端口默认自动挑空闲的，想固定端口就设 `BACKEND_PORT`。Linux/macOS 也一样：设好 `AMADEUS_DATA_DIR`、`unset AMADEUS_DB_PATH`，进 `desktop/` 跑 `npm run dev:real`。

要是习惯分两个终端、自己盯日志也行。注意这样不开本地令牌认证（`AMADEUS_LOCAL_API_TOKEN`、`AMADEUS_DEV_LOCAL_API_TOKEN` 都别设），只适合本地调试：

```powershell
# 终端 1：后端（仓库根目录下）
cd backend
$env:AMADEUS_DATA_DIR = Join-Path $env:LOCALAPPDATA 'amadeus-dev-data'
Remove-Item Env:AMADEUS_DB_PATH -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```powershell
# 终端 2：前端（仓库根目录下）
cd desktop
$env:AMADEUS_DEV_MOCK = "0"
npm run dev -- --port 1420 --strictPort
```

`AMADEUS_DEV_MOCK=0` 会关掉 mock，把 `/api`、`/ws` 和 `/health` 转给 `http://127.0.0.1:8000`（想改地址就设 `AMADEUS_BACKEND_ORIGIN`）。Linux/macOS 上后端改用 `.venv/bin/python`，前端跑 `AMADEUS_DEV_MOCK=0 npm run dev -- --port 1420 --strictPort`。

提醒一句：源码运行一定要设非空的 `AMADEUS_DATA_DIR`，程序没有默认目录，没设会直接报错退出，只设 `AMADEUS_DB_PATH` 也绕不过去。

服务起来后打开 http://localhost:1420 ，默认没有启动口令，等 USER ID 打完直接按 Enter 就能进工作台；如果之前在「**系统 → 数据**」里设过口令，就输自己设的那个。（没设口令时输 `Gott würfelt nicht` 也能进，算个小彩蛋，不分大小写，`ü` 写成 `u` 或 `ue` 也认）进去后点右上角「**系统 → 连接**」，填好模型和 API 密钥点保存，连接测试过了就能开聊。列表里默认带的那条 `OpenAI-compatible · http://127.0.0.1:1234/v1 · local-model` 是留给本地模型服务的预设。

第一次写记忆时，会自动下载嵌入模型 `jinaai/jina-embeddings-v5-text-nano-retrieval`（约 866 MB，Jina AI，CC BY-NC 4.0）。想提前把固定版本下好可以跑这句：

```sh
hf download jinaai/jina-embeddings-v5-text-nano-retrieval --revision ac5d898c8d382b17167c33e5c8af644a3519b47d --include onnx/model.onnx onnx/model.onnx_data tokenizer.json README.md
```

没配语音的话，后端日志里冒出来的 `[WARN] TTS reference audio not found ...` 直接忽略就好。

另外，完整的桌面窗口要靠安装包打包出来（脚本在 `packaging/windows/`），源码里直接跑 `npm run tauri -- dev` 起不来，平时开发用浏览器就行。

### 3. 数据、日志和密钥

- 安装版的数据存在 `%LOCALAPPDATA%\com.amadeus.desktop\data`。卸载时默认会保留数据，只有你在卸载界面主动勾了删除应用数据才会删掉。想挪地方的话，现在可以直接在「**系统 → 数据**」里挑一个新的空目录迁过去，迁完重启一下就行；照旧设用户环境变量 `AMADEUS_DATA_DIR` 再重启也可以（不过设了这个变量后，应用内迁移会自动关掉）。
- 数据目录万一出问题也不会瞎覆写：设的目录找不到或无效，启动会直接停下提示，不会新建一个空库盖过去。已有的库如果没通过启动自检（`PRAGMA quick_check`），同样不会新建空库，而是切到「数据异常」状态，暂停对话等功能，原库原样留着不动。升级时数据迁移失败的话，会先退回升级前的备份。
- 日志位置看上面的「[安装与常见问题](#安装与常见问题)」。
- API 密钥在安装版里存在 Windows 凭据管理器中；源码运行默认只放在内存里，重启后要重新填。在 Windows 上跑源码也想持久化存下来，可以设 `AMADEUS_CREDENTIAL_BACKEND=windows`（注意这会读写你本机真实的凭据）。

## 原作素材包

仓库里**没有**放原作的图像、音频和视频文件。不装素材包也照样能用，界面会显示我自制的占位画面。（版权问题，目前的解法就只能是素材包了）

手里有素材包的话，现在可以直接在「**系统 → 角色与对话**」里选 `.zip` 或文件夹导入，装上立刻生效，不用重启，不想要了也在同一个地方卸载。喜欢手动放也没问题：丢进数据目录下的 `asset-pack/amadeus-original/`（根目录要有 `manifest.json`），重启应用就行。素材包是单独分发的，里面只有原作素材；应用自己生成的底纹和插画随仓库发布，来源都登记在 [assets/PROVENANCE.md](assets/PROVENANCE.md)。

素材包想换窗口图标的话，把 PNG 格式的 Logo 放在包里的 `assets/images/logo.png`。`manifest.json` 里有 `files` 清单的话，也得把这条路径列进去。Logo 坏了就跳过，用默认图标，包里其他东西照常导入。

## 语音（可选）

不配语音也能正常聊，她的台词就是纯文字加字幕。

- 语音合成接的是本机 [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS)，声音模型推荐 bysq 训练的 [TTS-KurisuMakise](https://huggingface.co/bysq/TTS-KurisuMakise)（GPT-SoVITS v2pro，Apache-2.0）。仓库既不带也不会帮你下载权重和参考音频，这些要自己准备：把参考音频放进数据目录下的 `voice-pack/ref/`（`ref_neutral.wav`、`ref_happy.wav` 等 9 种情绪，完整清单见 `backend/app/config.py`，也可以用 `AMADEUS_REF_*` 逐个指定），起好 GPT-SoVITS 的 API 服务（默认 `http://127.0.0.1:9880`，`SOVITS_URL` 可改），再把 `SOVITS_GPT_WEIGHTS` 和 `SOVITS_SOVITS_WEIGHTS` 指到权重文件上就行。
- 语音识别这边后端已经接好了（其实前端麦克风页面还没做，哈哈）。第一次用的时候会从 [sherpa-onnx releases](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models) 自动下载 SenseVoice int8（约 163 MB）和 Silero VAD 模型，校验完 SHA-256 存在数据目录的 `models/speech/` 下；手头已经有文件的话，也可以用 `SENSEVOICE_MODEL`、`SENSEVOICE_TOKENS` 和 `AMADEUS_VAD_MODEL` 直接指过去。

**关于声音的版权**：TTS-KurisuMakise 模仿的是《命运石之门》里牧濑红莉栖的声音。角色本身、原作录音以及声优的表演均归各自的权利人所有。模型页面上标注的 Apache-2.0 许可只覆盖上传者自己有权授权的部分，并不代表授予了角色、原作录音或声优表演的任何权利。AMADEUS 不会内置、下载或分发该模型及任何参考音频。请仅在个人、非商业场景下使用，不要用它去冒充声优本人，也不要制作让人误以为是官方出品的内容。权利人如果希望移除相关引用或内容，请在 GitHub 上提一个 issue，我们会第一时间处理。

## 许可与声明

代码采用 [MIT 许可](LICENSE)。连接设置页上的模型供应商图标来自 [Lobe Icons](https://github.com/lobehub/lobe-icons)（MIT），各供应商的名称与商标归各自所有者所有。安装程序内置了 CC BY-NC 4.0 许可的 Jina AI 嵌入模型，所以**安装包整体仅限非商业使用**。语音组件包含 eSpeak NG（GPLv3），对应的源码包 `amadeus-<版本>-speech-sources.zip` 会随每个版本在 GitHub Releases 一并提供，详见 [第三方说明](THIRD_PARTY_NOTICES.md)。

STEINS;GATE、STEINS;GATE 0 及其角色、名称与原作素材均归 MAGES. Inc. 及各自权利人所有。仓库里没有原作的图像、音频和视频文件。登录页右下角那 6 行英文引自原作标题画面，跃迁动画则是我参考原作镜头用程序重做的。项目不用于任何商业用途，权利人如有任何要求，我们会尽快配合处理。

## 个人的碎碎念吧

因为一直是个人开发，中途的困难挫折也有很多，目前最棘手的应该就是版权问题了。之前说尽量在 1 个月左右推送首个 MVP 安装包，后来首个公开版发的是 v0.1.0。

okeydokey，大概就是这些，那么来句帅气的收尾吧：El Psy Kongroo.

---

## English

**A desktop app for talking with Makise Kurisu on your own computer.** She answers in Japanese with a paired subtitle for every line, and her long-term memory stays on your machine, where you can inspect it and make her forget.

*Unofficial, non-commercial fan project based on STEINS;GATE. The repository contains no image, audio or video files from the original game. The lower-right corner of the login screen quotes six lines of English from the original title screen, and I recreated the worldline transition in code using shots from the original as reference.*

### What it does

- **Japanese conversation with Chinese subtitles.** Replies stream sentence by sentence, each paired with its translation. A slow translation never holds back the text, and a missing one is marked instead of dropped.
- **Local long-term memory.** View, correct and delete what she remembers in the memory archive, or browse it on the star map. When clearing a chat, you can also erase the memories that only that chat produced.
- **Two worldlines.** *STEINS;GATE* and *β* each have their own persona, conversations, memory and look. Conversations and memories are stored separately; model connection settings are shared. Switch in **系统 → 世界线** (System → Worldline); each side keeps its conversations and unsent draft. Click or press Esc to skip the transition.
- **Bring your own model.** DeepSeek, Zhipu GLM, or any OpenAI-compatible endpoint, including local ones. Optional web search through Tavily or Firecrawl.
- **Optional voice.** Text-to-speech through a local GPT-SoVITS server (see [Voice](#voice-optional)).
- **Local by design.** Services bind to loopback only. Conversation text goes only to the model provider you configure; with web search on, search queries also go to the search provider you chose. In the installed app, `desktop.exe` also connects to GitHub to check for updates after login.

**Status.** This version is v0.1.1. Published installers are on [GitHub Releases](https://github.com/meditecnic/AMADEUS/releases/latest). An earlier installer passed a 10-item acceptance run on a clean Windows Server 2022 VM. English and Japanese UIs are planned; she always speaks Japanese, with English subtitles in English mode and none in Japanese mode.

### Under the hood

- **One chat turn.** The UI sends your message over a WebSocket. The backend loads the active worldline's resident facts, facts that match the message, and related past experiences into the persona prompt, then streams the Japanese reply. With DeepSeek, the model can call `recall_memory` to fetch other facts, which adds a second model pass. Each sentence is sent as soon as it is complete; subtitles and speech follow on their own queues and may arrive after the turn ends.
- **Memory.** Facts and experiences live in local SQLite, embedded on write with `jina-embeddings-v5-text-nano-retrieval` (768 dimensions). If the embedding model fails to load, retrieval falls back to keyword matching and chat keeps working.
- **Measured recall.** In an end-to-end run against a real model (`deepseek-flash`), 12 of 12 prompts that needed a stored fact used it, and 4 of 4 control prompts did not call the tool. That result covers that question set and environment only.
- **Installer.** The Tauri shell bundles the PyInstaller backend (with the embedding model) into an NSIS installer, starts it on a system-assigned loopback port, allows one instance per data directory and stops it on exit. Every packaging run in CI (`.github/workflows/release.yml`, `packaging/windows/`) self-checks the frozen backend, then runs `install_smoke.py` on a clean Windows runner: silent install, login and a local model endpoint going online, single instance, full process exit on close, a check for unexpected outbound traffic with the post-login update check allowed, and an uninstall that keeps user data. Release builds also verify the update signature with `verify_update_signature.py`.
- **Security.** WebSocket connections are origin-checked. Installed builds keep API keys in the Windows Credential Manager; source runs keep them in memory by default.
- **How it was built.** One developer owns the product direction, architecture and acceptance testing. Most code is written by AI coding agents in small batches, and a second agent usually reviews each batch against its specification. Code changes must pass the test suite, UI changes are checked with screenshots, and installer changes on a clean Windows machine. For the full multi-vendor agent workflow, real bug cases, and sanitized templates (in Chinese), see [docs/engineering/README.md](docs/engineering/README.md).

### Install and troubleshooting

The desktop app supports **Windows 10/11 x64 only**. Download the latest `Amadeus_<version>_x64-setup.exe` from [GitHub Releases](https://github.com/meditecnic/AMADEUS/releases/latest). New versions can be installed from inside the app, and your data is kept.

- **SmartScreen warning.** The installer is not code-signed. Check that it came from this repository's Releases and that its hash matches `SHA256SUMS.txt`, then choose **More info → Run anyway**.
- **Verify the download.** Run `Get-FileHash .\Amadeus_<version>_x64-setup.exe -Algorithm SHA256` in PowerShell and compare `Hash` (case-insensitive) with the matching line in `SHA256SUMS.txt`.
- **WebView2.** If the WebView2 Runtime is missing, the installer downloads it, which needs an internet connection.
- **Logs.** `%LOCALAPPDATA%\com.amadeus.desktop\logs`, or `<AMADEUS_DATA_DIR>\logs` when `AMADEUS_DATA_DIR` is set.
- **Reporting issues.** Use [GitHub Issues](https://github.com/meditecnic/AMADEUS/issues), and **do not paste API keys, tokens or conversation content**.

### Run it (development)

Both modes run in the browser at http://localhost:1420 (Linux works too): the default local mock for UI work, or a real backend for actual conversations.

```powershell
git clone https://github.com/meditecnic/AMADEUS.git
cd AMADEUS
```

#### Local mock (default)

You only need **Node.js 22.13+** (or 20.19+ on 20.x). From the repository root:

```powershell
cd desktop
npm ci
# Clear a previous real-backend override, if any.
Remove-Item Env:AMADEUS_DEV_MOCK -ErrorAction SilentlyContinue
npm run dev -- --port 1420 --strictPort
```

Open http://localhost:1420/?scenario=streaming and wait for USER ID to finish typing `Salieri`. No startup passcode is set by default, so press Enter to open the workstation. To see the startup passcode screen, open http://localhost:1420/?scenario=login-passcode and log in with the public local test passphrase **`Gott würfelt nicht`**. Send a message to get three scripted Japanese/Chinese sentence pairs. Histories and memory are synthetic and reset when the dev server restarts. The mock exists only in the dev server and is stripped from production builds. Other scenarios (login failure, empty, offline, memory) are listed in the [scenario guide](desktop/src/dev-mock/README.md), [scenario files](desktop/src/dev-mock/scenarios/) and [browser walkthrough](desktop/validation/README.md).

#### Real backend

You also need **Python 3.14** and an API key for a model provider. Stop the mock dev server first. On Windows, install first:

1. **Visual C++ 2015–2022 Redistributable (x64)** ([`vc_redist.x64.exe`](https://aka.ms/vs/17/release/vc_redist.x64.exe)). Without it, dependency installation may succeed and the problem may surface only when memory loads ONNX Runtime.
2. **Python 3.14** (the official [3.14.10 Windows x64 installer](https://www.python.org/downloads/release/python-31410/)).

Create the virtual environment once:

```powershell
cd backend
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
cd ..
```

Then start both processes with one command (`run_dev.bat` runs the same launcher):

```powershell
# From the repository root; use a separate development data directory, never your installed app's data.
$env:AMADEUS_DATA_DIR = Join-Path $env:LOCALAPPDATA 'amadeus-dev-data'
Remove-Item Env:AMADEUS_DB_PATH -ErrorAction SilentlyContinue
cd desktop
npm ci
npm run dev:real
```

The launcher generates a fresh local API token for both processes and stops both when either exits or you press Ctrl+C. It picks a free backend port; set `BACKEND_PORT` to fix one. On Linux/macOS, set `AMADEUS_DATA_DIR`, unset `AMADEUS_DB_PATH`, and run `npm run dev:real` from `desktop/`.

To run the two processes in separate terminals instead, leave `AMADEUS_LOCAL_API_TOKEN` and `AMADEUS_DEV_LOCAL_API_TOKEN` unset; local API authentication is then off, so use this only for debugging:

```powershell
# Terminal 1: backend (from the repository root)
cd backend
$env:AMADEUS_DATA_DIR = Join-Path $env:LOCALAPPDATA 'amadeus-dev-data'
Remove-Item Env:AMADEUS_DB_PATH -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```powershell
# Terminal 2: frontend (from the repository root)
cd desktop
$env:AMADEUS_DEV_MOCK = "0"
npm run dev -- --port 1420 --strictPort
```

`AMADEUS_DEV_MOCK=0` turns off the mock and proxies `/api`, `/ws` and `/health` to `http://127.0.0.1:8000` (override with `AMADEUS_BACKEND_ORIGIN`). On Linux/macOS, use `.venv/bin/python` for the backend and `AMADEUS_DEV_MOCK=0 npm run dev -- --port 1420 --strictPort` for the UI.

Source runs require a nonempty `AMADEUS_DATA_DIR` and exit with an error without it; there is no default directory, and setting `AMADEUS_DB_PATH` alone does not get around it.

Open http://localhost:1420. No startup passcode is set by default: once USER ID is filled in, press Enter to open the workstation. If you set one in **系统 → 数据** (System → Data), type that passcode instead. (Without a passcode, `Gott würfelt nicht` also gets you in, with a small easter egg; it is case-insensitive, and `ü` can be typed as `u` or `ue`.) Open **系统 → 连接** (System → Connections), enter your model and API key, and save; once the connection check passes, you can chat. The `OpenAI-compatible · http://127.0.0.1:1234/v1 · local-model` entry is a preset for a local server.

The first memory write downloads the embedding model `jinaai/jina-embeddings-v5-text-nano-retrieval` (~866 MB, Jina AI, CC BY-NC 4.0). To prefetch the pinned revision:

```sh
hf download jinaai/jina-embeddings-v5-text-nano-retrieval --revision ac5d898c8d382b17167c33e5c8af644a3519b47d --include onnx/model.onnx onnx/model.onnx_data tokenizer.json README.md
```

Without a voice setup, `[WARN] TTS reference audio not found ...` in the backend log is expected.

The desktop window comes from the installer build (`packaging/windows/`); `npm run tauri -- dev` does not start from a source checkout, so use the browser for development.

#### Data, logs and keys

- **Data.** The installer stores data in `%LOCALAPPDATA%\com.amadeus.desktop\data`. Uninstalling keeps it unless you choose to delete app data in the uninstaller. To move it, pick a new empty folder in **系统 → 数据** (System → Data) and restart once the move is done; setting the user environment variable `AMADEUS_DATA_DIR` and restarting still works too (while it is set, in-app moving is off).
- **When data goes wrong.** If the configured data directory is missing or invalid, startup stops instead of creating an empty database. If existing databases fail the startup check (`PRAGMA quick_check`), the app enters a data-unavailable state: chat and other features pause and the original databases are left untouched. If a migration fails during an upgrade, the app rolls back to the pre-upgrade backup.
- **Logs.** See [Install and troubleshooting](#install-and-troubleshooting).
- **Keys.** Installed builds use the Windows Credential Manager; source runs keep keys in memory, so re-enter them after a restart. On Windows, `AMADEUS_CREDENTIAL_BACKEND=windows` persists keys from a source run (this uses your real Windows credentials).

### Voice (optional)

Without voice, her lines appear as text and subtitles.

- **Speech synthesis** uses a local [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) server with the voice model [TTS-KurisuMakise](https://huggingface.co/bysq/TTS-KurisuMakise) by bysq (GPT-SoVITS v2pro, Apache-2.0). Weights and reference audio are not included or downloaded. Put your reference clips in `voice-pack/ref/` under the data directory (`ref_neutral.wav`, `ref_happy.wav` and seven more emotions; see `backend/app/config.py`), or point the `AMADEUS_REF_*` variables at them. Start the GPT-SoVITS API (default `http://127.0.0.1:9880`, override with `SOVITS_URL`) and set `SOVITS_GPT_WEIGHTS` / `SOVITS_SOVITS_WEIGHTS` to the weight files.
- **Speech recognition** is wired up in the backend only (no microphone UI yet). On first use it downloads the SenseVoice int8 model (~163 MB) and Silero VAD from the [sherpa-onnx releases](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models), verifies fixed SHA-256 hashes, and stores them in `models/speech/` under the data directory. `SENSEVOICE_MODEL`, `SENSEVOICE_TOKENS` and `AMADEUS_VAD_MODEL` can point at local copies.

**About the voice.** TTS-KurisuMakise imitates the voice of Makise Kurisu from STEINS;GATE. The character, the original recordings and the voice actor's performance belong to their respective rights holders. The Apache-2.0 label on the model page covers only what its uploader can license; it does not grant any rights to the character, the original recordings or the performance. AMADEUS does not include, download or redistribute the model or any reference audio. Use the voice for personal, non-commercial purposes only, and do not use it to impersonate the voice actor or to make content that looks official. Rights holders who want this reference removed can open a GitHub issue; we will respond promptly.

### Original asset pack

This repository contains **no** image, audio or video files from the original game. The app runs without them and shows its own placeholder art. If you have the separately distributed asset pack, import it as a `.zip` or a folder in **系统 → 角色与对话** (System → Character); it takes effect immediately, without a restart, and can be removed from the same place. You can still put it in `asset-pack/amadeus-original/` under the data directory (with `manifest.json` at its root) by hand and restart the app. The pack holds only material from the original work; the app's own generated textures and illustrations ship in this repository and are listed in [assets/PROVENANCE.md](assets/PROVENANCE.md).

To use a pack Logo as the window icon, put a PNG at `assets/images/logo.png` in the pack. If `manifest.json` has a `files` list, include this path. If the Logo is invalid, the app skips it and uses the default icon. The rest of the pack still imports.

### License

The code is released under the [MIT License](LICENSE). Provider icons on the connections page come from [Lobe Icons](https://github.com/lobehub/lobe-icons) (MIT); provider names and marks belong to their owners. The installer bundles the Jina AI embedding model under CC BY-NC 4.0, so the installer as a whole is for **non-commercial use only**. Speech components include eSpeak NG (GPLv3); the corresponding source package, `amadeus-<version>-speech-sources.zip`, will accompany each version on GitHub Releases. See [third-party notices](THIRD_PARTY_NOTICES.md).

STEINS;GATE, STEINS;GATE 0 and their characters, names and original assets belong to MAGES. Inc. and the respective rights holders. The repository contains no image, audio or video files from the original game. The lower-right corner of the login screen quotes six lines of English from the original title screen, and I recreated the worldline transition in code using shots from the original as reference. The project is for non-commercial use. If a rights holder asks, we will act on it promptly.

---

## 日本語

> *世界線変動率 1.048596%――Amadeus システム、起動。*

自分の PC の中で、牧瀬紅莉栖と話せるデスクトップアプリだ。

彼女は日本語で答える。交わした言葉の記憶は、機関の目が届かないあなたの PC の中だけに刻まれる。何を覚えているかはいつでも覗けるし、会話ごと忘れさせることもできる。世界線は **STEINS;GATE** と **β** の二つ。会話も記憶も、決して交わらない。（SG 世界線のアマデウスは、オリジナルの紅莉栖が生きている世界で生まれた。本人の話をすると……少し妬くかもしれない）

- 日本語での会話（中国語字幕つき。英語・日本語 UI は開発予定。彼女はどのモードでも日本語で話す――英語モードでは英語字幕、日本語モードでは字幕なし）
- ローカル長期記憶：SQLite + jina-embeddings-v5-text-nano-retrieval（Jina AI、fp32・768 次元、CC BY-NC 4.0、revision `ac5d898c8d382b17167c33e5c8af644a3519b47d`。事前取得には上記の `hf download` コマンドを使用）。事実は常駐と必要時の二種類。常駐の事実は毎ターンプロンプトに入り、それ以外は必要なときだけモデルが `recall_memory` ツール（DeepSeek のみ）で思い出す。記憶アーカイブで閲覧・修正・削除できる
- DeepSeek、Zhipu GLM、OpenAI 互換 API（ローカルモデルを含む）に対応
- 音声合成（GPT-SoVITS）は任意
- 会話の内容は自分で設定したモデルサービスにだけ送られる。ウェブ検索を有効にした場合だけ、検索語が選んだ検索サービスに送られる。インストール版では、ログイン後に `desktop.exe` が GitHub に接続して更新を確認する。

この音声は『STEINS;GATE』の牧瀬紅莉栖の声を模倣したものです。キャラクター、原作の録音、声優の実演に関する権利は、それぞれの権利者に帰属します。モデルページの Apache-2.0 は、アップロードした本人が許諾できる範囲にのみ適用され、キャラクター、原作の録音、実演に関する権利の許諾を意味するものではありません。個人かつ非商用の用途に限って使用し、声優へのなりすましや、公式と誤認されるようなコンテンツの制作には使わないでください。権利者の方が関連内容の削除を希望される場合は、GitHub で issue を作成してください。速やかに対応します。

デスクトップ版は **Windows 10/11 x64 のみ**に対応する。このバージョンは v0.1.1。公開済みの最新インストーラーは [GitHub Releases](https://github.com/meditecnic/AMADEUS/releases/latest) から入手できる。新しいバージョンはアプリ内から更新でき、データはそのまま残る。署名がないため SmartScreen の警告が出るので、「詳細情報 → 実行」を選ぶ。WebView2 がなければインストーラーがネット経由で導入する。音声は任意。バックエンドはループバックのみで待ち受け、ポートはシステムが割り当てる。ブラウザーでの開発モードは Linux でも動く。複数ベンダーの AI エージェント協業による開発フローと実例（中国語）は [docs/engineering/README.md](docs/engineering/README.md) にまとめている。

コードは MIT。インストーラーには CC BY-NC 4.0 の jina 埋め込みモデルが含まれるため、インストーラー全体は非商用利用に限る。音声コンポーネントには eSpeak NG（GPLv3）が含まれ、対応するソース `amadeus-<バージョン>-speech-sources.zip` は各バージョンと一緒に Releases で公開する。詳細は [第三者ライセンス](THIRD_PARTY_NOTICES.md) を参照。

### よくある質問

- **SmartScreen の警告**：インストーラーには Authenticode 署名がない。SmartScreen が未知の発行元を警告した場合は、このリポジトリの GitHub Releases から取得したことと `SHA256SUMS.txt` のハッシュ一致を確認してから「詳細情報 → 実行」を選ぶ（更新パッケージの Tauri 署名は更新元の検証用であり、Windows のコード署名の代わりにはならない）。
- **ダウンロードの検証（`SHA256SUMS.txt`）**：`SHA256SUMS.txt` とインストーラーをダウンロードし、PowerShell で `Get-FileHash .\Amadeus_<バージョン>_x64-setup.exe -Algorithm SHA256` を実行する。`Hash` を `SHA256SUMS.txt` の該当ファイルの SHA-256 と（大文字・小文字を区別せず）比較し、完全一致を確認してから導入する。他の添付ファイルも同じコマンドで検証できる。
- **WebView2 の導入**：インストーラーは WebView2 のオンラインブートストラッパー（`embedBootstrapper`）を内蔵している。Microsoft Edge WebView2 Runtime が未導入の環境ではネット経由でダウンロード・導入するため、インターネット接続が必要になる。
- **ログの場所**：インストール版のバックエンドログ（`backend-stdout.log`、`backend-stderr.log`、起動失敗時の `backend-startup.log`）は標準で `%LOCALAPPDATA%\com.amadeus.desktop\logs` に出力される。`AMADEUS_DATA_DIR` を設定している場合は `<AMADEUS_DATA_DIR>\logs` に出力される。
- **不具合の報告**：[GitHub Issues](https://github.com/meditecnic/AMADEUS/issues) で問題を報告する際は、**API キー、トークン、会話内容は貼らないこと**。

開発時の起動方法は [本地开发运行](#本地开发运行) / [Run it](#run-it-development) を参照。**標準はローカル mock** で、Node.js だけで動き、Python バックエンド、API キー、実際のモデルや TTS は不要。[Local mock](#local-mock-default) の手順で `npm ci` と `npm run dev -- --port 1420 --strictPort` を実行し、http://localhost:1420/?scenario=streaming を開く。USER ID が `Salieri` と入力されるまで待つ。標準では起動パスコードが未設定なので、そのまま Enter を押せばワークステーションに入れる。起動パスコード画面を見たいときは http://localhost:1420/?scenario=login-passcode を開き、公開のローカルテスト用合言葉 `Gott würfelt nicht` でログインする。メッセージを送ると、日本語と中国語字幕の組が三つ、順番に届く。会話と記憶はテストデータで、開発サーバーの再起動でリセットされる。mock は開発専用で、製品ビルドには含まれず、`npm run preview` でも利用できない。

利用できる状態は [シナリオ一覧と切り替え方法](desktop/src/dev-mock/README.md) と [JSON ファイル](desktop/src/dev-mock/scenarios/)、確認手順は [ブラウザー検証ガイド](desktop/validation/README.md) を参照。

**実際のバックエンドを使う場合**は [Real backend](#real-backend) に従って Python サーバーを起動し、フロントエンド側の PowerShell で `$env:AMADEUS_DEV_MOCK = "0"` を設定してから Vite を起動する。標準では起動パスコードがないので、USER ID の入力が終わったら Enter を押すだけでいい。「系统 → 数据」でパスコードを設定した場合は、そのパスコードを入力する。パスコード未設定のときに合言葉 `Gott würfelt nicht`――神はサイコロを振らない――を打つと、ちょっとした仕掛けがある。ログイン後、右上の「系统 → 连接」で自分のモデル接続を設定する。初回の記憶書き込み時に記憶用の埋め込みモデルがダウンロードされる。音声は任意。

インストール版のデータは `%LOCALAPPDATA%\com.amadeus.desktop\data` に保存され、アンインストール時は標準で保持される（アプリデータ削除を選ぶとこのディレクトリも削除される）。保存先は「系统 → 数据」で新しい空のフォルダーを選んで移行し、再起動すれば変更できる。ユーザー環境変数 `AMADEUS_DATA_DIR` を設定してアプリを再起動する方法も引き続き使える（この変数を設定している間はアプリ内での移行は無効）。ソース実行とバックエンド実行ファイルの単独起動ではこの変数が空または未設定なら起動を拒否する。別途配布の原作素材パックは「系统 → 角色与对话」で `.zip` かフォルダーを選べば導入・削除でき、再起動なしですぐに反映される（データディレクトリの `asset-pack/amadeus-original/` に手動で置いて再起動する方法も使える）。

ウィンドウアイコンに使うロゴは、パック内の `assets/images/logo.png` に PNG 形式で置く。`manifest.json` に `files` の一覧があれば、このパスも追加する。ロゴが壊れていれば読み飛ばして既定のアイコンを使い、パックの残りはそのまま取り込める。

非公式・非営利のファン作品。リポジトリに原作の画像・音声・映像ファイルは含まれていない。ログイン画面の右下にある英文6行は原作のタイトル画面からの引用で、世界線遷移のアニメーションは原作のカットを参考にプログラムで作り直した。STEINS;GATE の権利は MAGES. Inc. および各権利者に帰属する。

*El Psy Kongroo.*
