# 语音（可选）

**中文** · [English](#voice-optional) · [日本語](#音声の権利について)

不配语音也能正常聊，她的台词就是纯文字加字幕。

- 语音合成接的是本机 [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS)，声音模型推荐 bysq 训练的 [TTS-KurisuMakise](https://huggingface.co/bysq/TTS-KurisuMakise)（GPT-SoVITS v2pro，Apache-2.0）。仓库既不带也不会帮你下载权重和参考音频，这些要自己准备。
  1. 起好 GPT-SoVITS 的 API 服务（默认 `http://127.0.0.1:9880`）。
  2. 把参考音频放进一个文件夹：文件叫 `neutral.wav`、`tsundere.wav`、`embarrassed.wav`、`intellectual.wav`、`happy.wav`、`surprised.wav`、`annoyed.wav`、`disappointed.wav`、`sad.wav`（前面带 `ref_` 也行），每段 3 到 10 秒。至少要有 `neutral.wav`，缺的语气用它代替。旁边可以放同名 `.txt`，写这段录音说的话。`.ckpt` 和 `.pth` 各放一个，会让 GPT-SoVITS 加载它们。
  3. 在「系统 → 声音」里选这个文件夹导入，点「听一句」，再打开「角色语音」。录音会复制进数据目录；模型文件只记位置，别挪走。

  想固定用别处的文件，也可以设 `AMADEUS_REF_*`、`SOVITS_GPT_WEIGHTS` 和 `SOVITS_SOVITS_WEIGHTS`，它们优先。
- 语音识别这边后端已经接好了（其实前端麦克风页面还没做，哈哈）。第一次用的时候会从 [sherpa-onnx releases](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models) 自动下载 SenseVoice int8（约 163 MB）和 Silero VAD 模型，校验完 SHA-256 存在数据目录的 `models/speech/` 下；手头已经有文件的话，也可以用 `SENSEVOICE_MODEL`、`SENSEVOICE_TOKENS` 和 `AMADEUS_VAD_MODEL` 直接指过去。

**关于声音的版权**：TTS-KurisuMakise 模仿的是《命运石之门》里牧濑红莉栖的声音。角色本身、原作录音以及声优的表演均归各自的权利人所有。模型页面上标注的 Apache-2.0 许可只覆盖上传者自己有权授权的部分，并不代表授予了角色、原作录音或声优表演的任何权利。AMADEUS 不会内置、下载或分发该模型及任何参考音频。请仅在个人、非商业场景下使用，不要用它去冒充声优本人，也不要制作让人误以为是官方出品的内容。权利人如果希望移除相关引用或内容，请在 GitHub 上提一个 issue，我们会第一时间处理。


---

## Voice (optional)

Without voice, her lines appear as text and subtitles.

- **Speech synthesis** uses a local [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) server with the voice model [TTS-KurisuMakise](https://huggingface.co/bysq/TTS-KurisuMakise) by bysq (GPT-SoVITS v2pro, Apache-2.0). Weights and reference audio are not included or downloaded. Start the GPT-SoVITS API (default `http://127.0.0.1:9880`) and put your reference clips in one folder: `neutral.wav`, `happy.wav` and so on for nine moods, 3 to 10 seconds each. Only `neutral.wav` is required; it stands in for the others. A `.txt` of the same name says what a clip says, and one `.ckpt` and one `.pth` are loaded into the service. Import the folder under System → Sound, play the test line, and turn her voice on. Clips are copied; the weight files are used where they are. `AMADEUS_REF_*`, `SOVITS_GPT_WEIGHTS` and `SOVITS_SOVITS_WEIGHTS` still take precedence.
- **Speech recognition** is wired up in the backend only (no microphone UI yet). On first use it downloads the SenseVoice int8 model (~163 MB) and Silero VAD from the [sherpa-onnx releases](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models), verifies fixed SHA-256 hashes, and stores them in `models/speech/` under the data directory. `SENSEVOICE_MODEL`, `SENSEVOICE_TOKENS` and `AMADEUS_VAD_MODEL` can point at local copies.

**About the voice.** TTS-KurisuMakise imitates the voice of Makise Kurisu from STEINS;GATE. The character, the original recordings and the voice actor's performance belong to their respective rights holders. The Apache-2.0 label on the model page covers only what its uploader can license; it does not grant any rights to the character, the original recordings or the performance. AMADEUS does not include, download or redistribute the model or any reference audio. Use the voice for personal, non-commercial purposes only, and do not use it to impersonate the voice actor or to make content that looks official. Rights holders who want this reference removed can open a GitHub issue; we will respond promptly.


---

## 音声の権利について

この音声は『STEINS;GATE』の牧瀬紅莉栖の声を模倣したものです。キャラクター、原作の録音、声優の実演に関する権利は、それぞれの権利者に帰属します。モデルページの Apache-2.0 は、アップロードした本人が許諾できる範囲にのみ適用され、キャラクター、原作の録音、実演に関する権利の許諾を意味するものではありません。個人かつ非商用の用途に限って使用し、声優へのなりすましや、公式と誤認されるようなコンテンツの制作には使わないでください。権利者の方が関連内容の削除を希望される場合は、GitHub で issue を作成してください。速やかに対応します。
