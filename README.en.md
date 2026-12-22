# AMADEUS

[中文](README.md) · **English** · [日本語](README.ja.md)

**Talk with Makise Kurisu on your own computer.**

She answers in Japanese, with a Chinese subtitle for every line. She remembers what you talked about; you can look through it, correct it, or make her forget.

### [⬇ Download for Windows](https://github.com/meditecnic/AMADEUS/releases/latest)

Windows 10/11 x64 · about 360 MB · bring an API key for a model provider, or a local model · the interface is in Chinese for now

![Chatting on the STEINS;GATE worldline: she replies line by line](assets/screenshots/sg-chat.webp)

| β worldline | Memory graph |
|---|---|
| ![The chat window on the β worldline](assets/screenshots/beta-chat.webp) | ![The memory graph in 3D: one ring per month, memories on one topic joined by a line](assets/screenshots/memory-cone.webp) |

*Shown: v0.2 in progress, with test data. No asset pack is installed, so the stage shows the placeholder art made for this project.*

*Unofficial, non-commercial fan project based on STEINS;GATE. The repository contains no image, audio or video files from the original game. The lower-right corner of the login screen quotes six lines of English from the original title screen, and I recreated the worldline transition in code using shots from the original as reference.*

## What it does

- **Japanese conversation with Chinese subtitles.** Replies stream sentence by sentence, each paired with its translation. A slow translation never holds back the text, and a missing one is marked instead of dropped.
- **Local long-term memory.** View, correct and delete what she remembers in the memory archive, or browse it in the memory graph. When clearing a chat, you can also erase the memories that only that chat produced.
- **Two worldlines.** *STEINS;GATE* and *β* each have their own persona, conversations, memory and look. Conversations and memories are stored separately; model connection settings are shared. Switch in **系统 → 世界线** (System → Worldline); each side keeps its conversations and unsent draft. Click or press Esc to skip the transition.
- **Bring your own model.** DeepSeek, Zhipu GLM, OpenAI and Google Gemini are built in, or use any OpenAI-compatible endpoint, including local ones. Optional web search through Tavily or Firecrawl.
- **Optional voice.** Text-to-speech through a local GPT-SoVITS server (see [Voice](docs/voice.md#voice-optional)).
- **Local by design.** Services bind to loopback only. Conversation text goes only to the model provider you configure; with web search on, search queries also go to the search provider you chose. In the installed app, `desktop.exe` also connects to GitHub to check for updates after login.

## Install

The desktop app supports **Windows 10/11 x64 only**. Download the latest `Amadeus_<version>_x64-setup.exe` from [GitHub Releases](https://github.com/meditecnic/AMADEUS/releases/latest). New versions can be installed from inside the app (**系统 → 关于**), and your data is kept.

- **SmartScreen warning.** The installer is not code-signed. Check that it came from this repository's Releases and that its hash matches `SHA256SUMS.txt`, then choose **More info → Run anyway**.
- **Verify the download.** Run `Get-FileHash .\Amadeus_<version>_x64-setup.exe -Algorithm SHA256` in PowerShell and compare `Hash` (case-insensitive) with the matching line in `SHA256SUMS.txt`.
- **WebView2.** If the WebView2 Runtime is missing, the installer downloads it, which needs an internet connection.
- **Logs.** `%LOCALAPPDATA%\com.amadeus.desktop\logs`, or `<AMADEUS_DATA_DIR>\logs` when `AMADEUS_DATA_DIR` is set.
- **Reporting issues.** Use [GitHub Issues](https://github.com/meditecnic/AMADEUS/issues), and **do not paste API keys, tokens or conversation content**.

<a id="install-and-troubleshooting"></a>

### Original asset pack

This repository contains **no** image, audio or video files from the original game. The app runs without them and shows its own placeholder art. If you have the separately distributed asset pack, import it as a `.zip` or a folder in **系统 → 角色与对话** (System → Character); it takes effect immediately, without a restart, and can be removed from the same place. You can still put it in `asset-pack/amadeus-original/` under the data directory (with `manifest.json` at its root) by hand and restart the app. The pack holds only character sprites and background music from the original game; the app's own generated textures and illustrations ship in this repository and are listed in [assets/PROVENANCE.md](assets/PROVENANCE.md).

## Look inside

- [How it works](docs/how-it-works.md#under-the-hood): one chat turn, memory, and how the installer is checked.
- [Run it from source](docs/development.md#run-it-development): the interface alone needs only Node.js, no API key.
- [How it was built](docs/engineering/README.md) (in Chinese): one person working with AI coding agents from several vendors, with real bugs that unit tests and CI had missed.
- [Contributing](CONTRIBUTING.md): please open an issue first.

## License

The code is released under the [MIT License](LICENSE). Provider icons on the connections page come from [Lobe Icons](https://github.com/lobehub/lobe-icons) (MIT); provider names and marks belong to their owners. The installer bundles the Jina AI embedding model under CC BY-NC 4.0, so the installer as a whole is for **non-commercial use only**. Speech components include eSpeak NG (GPLv3); the corresponding source package, `amadeus-<version>-speech-sources.zip`, will accompany each version on GitHub Releases. See [third-party notices](THIRD_PARTY_NOTICES.md).

STEINS;GATE, STEINS;GATE 0 and their characters, names and original assets belong to MAGES. Inc. and the respective rights holders. The repository contains no image, audio or video files from the original game. The lower-right corner of the login screen quotes six lines of English from the original title screen, and I recreated the worldline transition in code using shots from the original as reference. The project is for non-commercial use. If a rights holder asks, we will act on it promptly.
