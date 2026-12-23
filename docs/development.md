# 本地开发运行

**中文** · [English](#run-it-development)

本地跑有两种模式，都是在浏览器里打开 http://localhost:1420（Linux 上也能跑）：只想看界面就用**本地 mock**，想接模型真聊就起**真实后端**。

```powershell
git clone https://github.com/meditecnic/AMADEUS.git
cd AMADEUS
```

## 1. 只看界面（本地 mock）

只需要 **Node.js 22.13+**，不用装 Python，也不用填 API 密钥、模型和语音。在仓库根目录下跑：

```powershell
cd desktop
npm ci
# 之前设过连真实后端的变量的话，先清掉
Remove-Item Env:AMADEUS_DEV_MOCK -ErrorAction SilentlyContinue
npm run dev -- --port 1420 --strictPort
```

浏览器打开 http://localhost:1420/?scenario=streaming ，等 USER ID 自动打完 `Salieri`，默认没设启动口令，直接按 Enter 就进工作台了。想看启动口令页的话，打开 http://localhost:1420/?scenario=login-passcode ，输公开的本地测试口令 **`Gott würfelt nicht`** 登录就行。（算是原作的一个小彩蛋吧，后续我也会做些调整）进去随便发一句话，会收到三组预设的日语回复和中文字幕。这里的会话和记忆全都是测试数据，改了也只留在开发服务器内存里，一重启就还原。

mock 只在开发服务器里生效，打生产包时会被剔除。登录失败、空状态、离线、记忆档案等其他场景见 [场景说明](../desktop/src/dev-mock/README.md)、[场景文件](../desktop/src/dev-mock/scenarios/) 和 [浏览器走查说明](../desktop/validation/README.md)。

## 2. 接模型真聊（真实后端）

真聊还需要 **Python 3.14** 和一个大模型服务的 API 密钥。开始前先把上面的 mock 开发服务器停掉。

Windows 上先把这两样装好：

1. **Visual C++ 2015–2022 运行库 (x64)**（[`vc_redist.x64.exe`](https://aka.ms/vs/17/release/vc_redist.x64.exe)）。这东西很坑：缺了它，装依赖时可能没报错，等到加载记忆用的 ONNX Runtime 才出问题，特别难查。
2. **Python 3.14**（[3.14.11](https://www.python.org/downloads/release/python-31411/) 的官方 Windows x64 安装包）。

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

启动器会自动生成一个临时本地 API 令牌交给前后端，哪边退出或按 Ctrl+C 两边一起停。后端端口默认自动挑空闲的，想固定端口就设 `BACKEND_PORT`。Linux/macOS 也一样：设好 `AMADEUS_DATA_DIR`、`unset AMADEUS_DB_PATH`，进 `desktop/` 跑 `npm run dev:real`。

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

服务起来后打开 http://localhost:1420 ，默认没有启动口令，等 USER ID 打完直接按 Enter 就能进工作台；如果在「**系统 → 数据**」里设过口令，就输自己设的那个。（没设口令时输 `Gott würfelt nicht` 也能进，算个小彩蛋，不分大小写，`ü` 写成 `u` 或 `ue` 也认。）进去后点右上角「**系统 → 连接**」，填好模型和 API 密钥点保存，连接测试过了就能开聊。列表里默认带的那条 `OpenAI-compatible · http://127.0.0.1:1234/v1 · local-model` 是留给本地模型服务的预设。

第一次写记忆时，会自动下载嵌入模型 `jinaai/jina-embeddings-v5-text-nano-retrieval`（约 866 MB，Jina AI，CC BY-NC 4.0）。想提前把固定版本下好可以跑这句：

```sh
hf download jinaai/jina-embeddings-v5-text-nano-retrieval onnx/model.onnx onnx/model.onnx_data tokenizer.json README.md --revision ac5d898c8d382b17167c33e5c8af644a3519b47d
```

没配语音的话，后端日志里冒出来的 `[WARN] TTS reference audio not found ...` 直接忽略就好。

另外，完整的桌面窗口要靠安装包打包出来（脚本在 `packaging/windows/`），源码里直接跑 `npm run tauri -- dev` 起不来，平时开发用浏览器就行。

## 3. 数据、日志和密钥

- **数据目录与迁移**：安装版的数据存在 `%LOCALAPPDATA%\com.amadeus.desktop\data`。卸载时默认保留数据，只有你在卸载界面主动勾了删除应用数据才会删掉。想挪地方的话，可以直接在「**系统 → 数据**」里挑一个新空目录迁过去，迁完重启就行；照旧设用户环境变量 `AMADEUS_DATA_DIR` 再重启也可以（设了这个变量后，应用内迁移会自动关闭）。
- **换电脑**：新电脑上先装好并打开一次 AMADEUS，关掉，把旧数据目录里的 `backups` 文件夹整个拷进新的数据目录，再打开，到「**系统 → 数据**」恢复其中一份。图片和文件由所有备份共用，放在 `backups/files`，所以别只拷单独一份。密钥不在备份里，要重填。
- **异常保护**：数据目录找不到或无效时，启动会直接停下提示，不会新建空库覆写。已有数据库若未通过启动自检（`PRAGMA quick_check`），同样不会新建空库，而是进入「数据异常」状态、暂停对话并原样保留原库。升级迁移失败时会自动回退到升级前备份。
- **日志**：位置见前面的「[安装与常见问题](../README.md#安装与常见问题)」。
- **密钥**：安装版存在 Windows 凭据管理器中；源码运行默认只放内存，重启后需重填。在 Windows 上跑源码也想持久化保存，可以设 `AMADEUS_CREDENTIAL_BACKEND=windows`（注意这会读写你本机真实的凭据）。


---

# Run it (development)

Both modes run in the browser at http://localhost:1420 (Linux works too): the default local mock for UI work, or a real backend for actual conversations.

```powershell
git clone https://github.com/meditecnic/AMADEUS.git
cd AMADEUS
```

## Local mock (default)

You only need **Node.js 22.13+**. From the repository root:

```powershell
cd desktop
npm ci
# Clear a previous real-backend override, if any.
Remove-Item Env:AMADEUS_DEV_MOCK -ErrorAction SilentlyContinue
npm run dev -- --port 1420 --strictPort
```

Open http://localhost:1420/?scenario=streaming and wait for USER ID to finish typing `Salieri`. No startup passcode is set by default, so press Enter to open the workstation. To see the startup passcode screen, open http://localhost:1420/?scenario=login-passcode and log in with the public local test passphrase **`Gott würfelt nicht`**. Send a message to get three scripted Japanese/Chinese sentence pairs. Histories and memory are synthetic and reset when the dev server restarts. The mock exists only in the dev server and is stripped from production builds. Other scenarios (login failure, empty, offline, memory) are listed in the [scenario guide](../desktop/src/dev-mock/README.md), [scenario files](../desktop/src/dev-mock/scenarios/) and [browser walkthrough](../desktop/validation/README.md).

## Real backend

You also need **Python 3.14** and an API key for a model provider. Stop the mock dev server first. On Windows, install first:

1. **Visual C++ 2015–2022 Redistributable (x64)** ([`vc_redist.x64.exe`](https://aka.ms/vs/17/release/vc_redist.x64.exe)). Without it, dependency installation may succeed and the problem may surface only when memory loads ONNX Runtime.
2. **Python 3.14** (the official [3.14.11 Windows x64 installer](https://www.python.org/downloads/release/python-31411/)).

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
hf download jinaai/jina-embeddings-v5-text-nano-retrieval onnx/model.onnx onnx/model.onnx_data tokenizer.json README.md --revision ac5d898c8d382b17167c33e5c8af644a3519b47d
```

Without a voice setup, `[WARN] TTS reference audio not found ...` in the backend log is expected.

The desktop window comes from the installer build (`packaging/windows/`); `npm run tauri -- dev` does not start from a source checkout, so use the browser for development.

## Data, logs and keys

- **Data.** The installer stores data in `%LOCALAPPDATA%\com.amadeus.desktop\data`. Uninstalling keeps it unless you choose to delete app data in the uninstaller. To move it, pick a new empty folder in **系统 → 数据** (System → Data) and restart once the move is done; setting the user environment variable `AMADEUS_DATA_DIR` and restarting still works too (while it is set, in-app moving is off).
- **A new computer.** Install AMADEUS there, open it once and close it. Copy the whole `backups` folder from the old data directory into the new one, open AMADEUS again and restore one of the backups in **系统 → 数据**. All backups share the images and files in `backups/files`, so do not copy a single backup on its own. Keys are not in the backups; enter them again.
- **When data goes wrong.** If the configured data directory is missing or invalid, startup stops instead of creating an empty database. If existing databases fail the startup check (`PRAGMA quick_check`), the app enters a data-unavailable state: chat and other features pause and the original databases are left untouched. If a migration fails during an upgrade, the app rolls back to the pre-upgrade backup.
- **Logs.** See [Install and troubleshooting](../README.en.md#install-and-troubleshooting).
- **Keys.** Installed builds use the Windows Credential Manager; source runs keep keys in memory, so re-enter them after a restart. On Windows, `AMADEUS_CREDENTIAL_BACKEND=windows` persists keys from a source run (this uses your real Windows credentials).
