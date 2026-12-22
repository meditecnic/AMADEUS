# AMADEUS

**中文** · [English](README.en.md) · [日本語](README.ja.md)

**在自己的电脑上，和牧濑红莉栖说话。**

她用日语回你，屏幕上同步出中文字幕；聊过的事她会记下来，你能随时翻看，也能让她忘掉。

### [⬇ 下载 Windows 安装包](https://github.com/meditecnic/AMADEUS/releases/latest)

Windows 10/11（64 位）· 约 360 MB · 自备一个大模型的 API 密钥，或者接本地模型

![在 STEINS;GATE 世界线聊天：发一句话，她一句一句地回](assets/screenshots/sg-chat.webp)

| β 世界线 | 记忆图谱 |
|---|---|
| ![β 世界线的聊天界面](assets/screenshots/beta-chat.webp) | ![立体记忆图谱：每圈一个月，同主题的记忆连成线](assets/screenshots/memory-cone.webp) |

*画面是正在做的 v0.2，用的是测试数据；没装素材包，舞台上是自制的占位画面。*

*这是一个非官方、非商业的粉丝作品，和官方没有任何关系。仓库里没有原作的图像、音频和视频文件；登录页右下角那 6 行英文引自原作标题画面，跃迁动画则是我参考原作镜头用程序重做的。*

## 她能做什么

- **日语对话，中文字幕**：回复一句一句流出来，每句日语配一句中文。翻译慢一点不卡正文，漏翻会直接标出来。
- **记得你说过的事**：记忆全部存在你自己电脑上。她记了什么，你能看、能改、能删；清空一段对话时，可以把只属于那段对话的记忆一并抹掉。
- **两条世界线**：**STEINS;GATE** 和 **β** 各聊各的、各记各的，界面也是完全不同的两套。SG 线是个架空设定：在真实红莉栖还活着的世界里诞生的 Amadeus，你要是提起本尊，她还会争风吃醋。
- **模型随你选**：内置 DeepSeek、智谱 GLM、OpenAI、Google Gemini，也支持任何兼容 OpenAI 接口的服务，包括本地模型。想联网搜索，可以接 Tavily 或 Firecrawl。
- **可选语音**：接上本机的 GPT-SoVITS 就能听她开口，配法见 [语音说明](docs/voice.md)。
- **本机优先**：服务只监听本机。聊天内容只发给你自己配的模型服务；开了联网搜索，搜索词才会发给你选的搜索服务；登录后会连 GitHub 检查更新。

## 安装

去 [Releases](https://github.com/meditecnic/AMADEUS/releases/latest) 下最新的 `Amadeus_<版本>_x64-setup.exe`，装好打开，在「**系统 → 连接**」里填好模型和 API 密钥就能聊。以后在「**系统 → 关于**」里点一下就能更新，聊天记录和设置都会留着。

<a id="安装与常见问题"></a>

<details>
<summary><b>常见问题</b>：SmartScreen 提示、校验和、日志在哪</summary>

- **SmartScreen 提示「未知发布者」**：个人项目，实在还没买代码签名证书。确认是从本仓库 Releases 下的、校验和也对得上（看下一条），点「**更多信息 → 仍要运行**」就行。
- **核对校验和**：发布页附带 `SHA256SUMS.txt`。在 PowerShell 里跑 `Get-FileHash .\Amadeus_<版本>_x64-setup.exe -Algorithm SHA256`，和文件里对应那一行比对（不分大小写），完全一致再装。
- **WebView2 运行时**：电脑上没有的话，安装程序会自动联网补装。
- **日志在哪**：默认在 `%LOCALAPPDATA%\com.amadeus.desktop\logs`；设了 `AMADEUS_DATA_DIR` 就在 `<AMADEUS_DATA_DIR>\logs`。
- **数据在哪**：`%LOCALAPPDATA%\com.amadeus.desktop\data`，可以在「**系统 → 数据**」里换地方。卸载时默认保留。
- **遇到 Bug**：直接去 [Issues](https://github.com/meditecnic/AMADEUS/issues) 提。贴日志和截图前务必扫一眼，**千万别把 API 密钥、令牌和聊天内容贴出来**。

</details>

<details>
<summary><b>原作素材包</b>：立绘和 BGM 怎么装</summary>

本仓库不含原作的图像、音频和视频文件，不装素材包也能正常使用，舞台会显示我自制的占位画面。（版权问题，目前的解法就只能是单独的素材包了）

手里有素材包的话，在「**系统 → 角色与对话**」里选 `.zip` 或文件夹导入，立刻生效、不用重启，不想要了也在同一个地方卸载。也可以手动放到数据目录下的 `asset-pack/amadeus-original/`（根目录要有 `manifest.json`），重启应用即可。素材包单独分发，里面只有原作的人物立绘和 BGM；应用自己生成的底纹和插画随仓库发布，来源登记在 [assets/PROVENANCE.md](assets/PROVENANCE.md)。

</details>

## 想看代码

| | |
|---|---|
| [技术细节](docs/how-it-works.md) | 一轮对话怎么走、记忆怎么存怎么查、安装包怎么验收 |
| [本地开发运行](docs/development.md) | 一条命令起界面，不用密钥；或者接真模型 |
| [这个项目是怎么做出来的](docs/engineering/README.md) | 一个人带着多家厂商的 AI 编程代理协作，附单测和 CI 都漏掉的真实 bug |
| [参与贡献](CONTRIBUTING.md) | 先开 issue 聊一聊 |

## 许可与声明

代码采用 [MIT 许可](LICENSE)。安装程序内置了 CC BY-NC 4.0 许可的 Jina AI 嵌入模型，因此**安装包整体仅限非商业使用**。语音组件包含 eSpeak NG（GPLv3），对应的源码包 `amadeus-<版本>-speech-sources.zip` 随每个版本一并提供。模型供应商图标来自 [Lobe Icons](https://github.com/lobehub/lobe-icons)（MIT），各供应商的名称与商标归各自所有者所有。详见 [第三方说明](THIRD_PARTY_NOTICES.md)。

STEINS;GATE、STEINS;GATE 0 及其角色、名称与原作素材均归 MAGES. Inc. 及各自权利人所有。本项目不用于任何商业用途，权利人如有任何要求，我们会尽快配合处理。

## 个人的碎碎念吧

因为一直是个人开发，中途的困难挫折也攒了不少，目前最棘手的应该还是版权问题。最初说尽量 1 个月左右推出首个 MVP 安装包，一路打磨下来，真正端出来的第一个公开版是 v0.1.0，现在也走到 v0.1.3 了。

okeydokey，大概就是这些，那么来句帅气的收尾吧：El Psy Kongroo.
