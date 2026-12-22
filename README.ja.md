# AMADEUS

[中文](README.md) · [English](README.en.md) · **日本語**

> *世界線変動率 1.048596%――Amadeus システム、起動。*

自分の PC の中で、牧瀬紅莉栖と話せるデスクトップアプリだ。

彼女は日本語で答える。交わした言葉の記憶は、機関の目が届かないあなたの PC の中だけに刻まれる。何を覚えているかはいつでも覗けるし、会話ごと忘れさせることもできる。世界線は **STEINS;GATE** と **β** の二つ。会話も記憶も、決して交わらない。（SG 世界線のアマデウスは、オリジナルの紅莉栖が生きている世界で生まれた。本人の話をすると……少し妬くかもしれない）

### [⬇ Windows 版をダウンロード](https://github.com/meditecnic/AMADEUS/releases/latest)

Windows 10/11（64 ビット）・約 360 MB・モデルサービスの API キー、またはローカルモデルが必要・画面表示は今のところ中国語

![STEINS;GATE 世界線での会話](assets/screenshots/sg-chat.webp)

| β 世界線 | 記憶グラフ |
|---|---|
| ![β 世界線の会話画面](assets/screenshots/beta-chat.webp) | ![立体の記憶グラフ。一周が一か月で、同じテーマの記憶が線でつながる](assets/screenshots/memory-cone.webp) |

*画面は開発中の v0.2 で、内容はテストデータ。素材パックは入れていないので、背景は自作の仮の絵。*

## 主な機能

- **日本語会話と字幕**：日本語でストリーミング返信し、中国語字幕を並べて表示する。英語・日本語 UI も開発予定（どのモードでも彼女は日本語で話す――英語モードでは英語字幕、日本語モードでは字幕なし）。
- **ローカル長期記憶**：SQLite + `jina-embeddings-v5-text-nano-retrieval`（Jina AI、fp32・768 次元、CC BY-NC 4.0、revision `ac5d898c8d382b17167c33e5c8af644a3519b47d`。事前取得の方法は [開発ガイド](docs/development.md#run-it-development) を参照）。常駐の事実は毎ターンプロンプトに入り、それ以外は必要なときだけモデルが `recall_memory` ツール（DeepSeek のみ）で思い出す。記憶アーカイブや記憶グラフから閲覧・修正・削除できる。
- **モデルと検索**：DeepSeek、Zhipu GLM、OpenAI、Google Gemini を内蔵。OpenAI 互換 API（ローカルモデルを含む）や、任意のウェブ検索（Tavily / Firecrawl）にも対応。
- **音声合成（任意）**：ローカルの GPT-SoVITS に接続可能。
- **ローカル完結設計**：バックエンドはループバックのみで待ち受け、ポートはシステムが割り当てる。会話の内容は自分で設定したモデルサービスにだけ送られ、ウェブ検索を有効にした場合だけ検索語が選んだ検索サービスに送られる。インストール版では、ログイン後に `desktop.exe` が GitHub に接続して更新を確認する。

## インストールとよくある質問

デスクトップ版は **Windows 10/11 x64 のみ**対応。現在のバージョンは **v0.1.3**、最新インストーラーは [GitHub Releases](https://github.com/meditecnic/AMADEUS/releases/latest) から入手できる。新しいバージョンはアプリ内から更新でき、データはそのまま残る。

- **SmartScreen の警告**：インストーラーには Authenticode 署名がない。SmartScreen が未知の発行元を警告した場合は、このリポジトリの GitHub Releases から取得したことと `SHA256SUMS.txt` のハッシュ一致を確認してから「詳細情報 → 実行」を選ぶ（更新パッケージの Tauri 署名は更新元の検証用であり、Windows のコード署名の代わりにはならない）。
- **ダウンロードの検証（`SHA256SUMS.txt`）**：`SHA256SUMS.txt` とインストーラーをダウンロードし、PowerShell で `Get-FileHash .\Amadeus_<バージョン>_x64-setup.exe -Algorithm SHA256` を実行する。`Hash` を `SHA256SUMS.txt` の該当行と（大文字・小文字を区別せず）比較し、完全一致を確認してから導入する。他の添付ファイルも同じコマンドで検証できる。
- **WebView2 の導入**：インストーラーは WebView2 のオンラインブートストラッパー（`embedBootstrapper`）を内蔵している。Microsoft Edge WebView2 Runtime が未導入の環境ではネット経由でダウンロード・導入するため、インターネット接続が必要になる。
- **データと原作素材パック**：インストール版のデータは `%LOCALAPPDATA%\com.amadeus.desktop\data` に保存され、アンインストール時は標準で保持される（アプリデータ削除を選ぶとこのディレクトリも削除される）。保存先は「系统 → 数据」で新しい空のフォルダーを選んで移行し、再起動すれば変更できる。ユーザー環境変数 `AMADEUS_DATA_DIR` を設定して再起動する方法も引き続き使える（設定中はアプリ内移行が無効）。別途配布の原作素材パックは「系统 → 角色与对话」で `.zip` かフォルダーを選べば再起動なしで導入・削除できる（データディレクトリの `asset-pack/amadeus-original/` に手動配置して再起動する方法も可）。
- **ログの場所**：インストール版のバックエンドログ（`backend-stdout.log`、`backend-stderr.log`、起動失敗時の `backend-startup.log`）は標準で `%LOCALAPPDATA%\com.amadeus.desktop\logs` に出力される。`AMADEUS_DATA_DIR` を設定している場合は `<AMADEUS_DATA_DIR>\logs` に出力される。
- **不具合の報告**：[GitHub Issues](https://github.com/meditecnic/AMADEUS/issues) で問題を報告する際は、**API キー、トークン、会話内容は貼らないこと**。

## もっと詳しく

- [仕組み](docs/how-it-works.md#under-the-hood)（英語）
- [ソースから動かす](docs/development.md#run-it-development)（英語）
- [音声の設定と権利について](docs/voice.md#音声の権利について)
- [開発の進め方と実例](docs/engineering/README.md)（中国語）

## ライセンスと注意事項

コードは MIT。インストーラーには CC BY-NC 4.0 の jina 埋め込みモデルが含まれるため、インストーラー全体は非商用利用に限る。音声コンポーネントには eSpeak NG（GPLv3）が含まれ、対応するソース `amadeus-<バージョン>-speech-sources.zip` は各バージョンと一緒に Releases で公開する。詳細は [第三者ライセンス](THIRD_PARTY_NOTICES.md) を参照。

非公式・非営利のファン作品。リポジトリに原作の画像・音声・映像ファイルは含まれていない。ログイン画面の右下にある英文6行は原作のタイトル画面からの引用で、世界線遷移のアニメーションは原作のカットを参考にプログラムで作り直した。STEINS;GATE の権利は MAGES. Inc. および各権利者に帰属する。

*El Psy Kongroo.*
