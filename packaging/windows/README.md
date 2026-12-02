# Windows 冻结后端与安装包

构建目标为 Windows x64、官方 CPython 3.14.10、PyInstaller onedir。默认生成
`desktop/src-tauri/resources/backend/amadeus-backend.exe`，供 Tauri resources 使用。
所有命令从仓库根执行。构建目录应放在空间充足的磁盘上，产物不提交。

## 构建

先准备 `jinaai/jina-embeddings-v5-text-nano-retrieval` 的本地 snapshot（必须含 `onnx/model.onnx`），固定 revision 为
`ac5d898c8d382b17167c33e5c8af644a3519b47d`。来源目录只读，脚本按白名单复制文件，
`EMBEDDING_FILES` 只复制以下四个文件，复制前核对来源，复制后再次核对产物：

| 文件 | SHA-256 |
|---|---|
| `onnx/model.onnx` | `ad8244eea593ae8488cfd821a7d573aa51a350bc817702d6da99f3bccab24f49` |
| `onnx/model.onnx_data` | `7eeca7c5e63a9047991df400cdd57c3cf05fabc0168700a4ecee42d1eba8093d` |
| `tokenizer.json` | `98d4a1d32152d6cedf85b5e88f3b205106dca1fe72aaab34e0ac13c238421069` |
| `README.md`（含 CC BY-NC 4.0 许可声明的模型卡） | `9f2433969e7962fffd5cd2bfef18bb319032dc973090d5449628d9bb4d219381` |

模型由 Jina AI 提供，fp32、768 维；CC BY-NC 4.0（非商业使用）。随包保留模型卡（含许可声明）和署名；
许可全文见 [CC BY-NC 4.0 法律文本](https://creativecommons.org/licenses/by-nc/4.0/legalcode)。固定 commit 没有单独的许可文件，不下载或随包附带 CC 法律文本。

任一哈希不符即停止；不下载模型，不复制其他模型或用户缓存。
哈希已经一致的暂存模型文件直接复用，并继续核对来源及产物。
复用旧构建目录也安全：暂存时会清掉别的模型、旧 snapshot 和非白名单内容，冻结后再次核对目录、文件和哈希。

在开发环境用 Hugging Face CLI 取固定快照（命令输出的 snapshot 路径作为 `--embedding-source`）：

```powershell
hf download jinaai/jina-embeddings-v5-text-nano-retrieval onnx/model.onnx onnx/model.onnx_data tokenizer.json README.md --revision ac5d898c8d382b17167c33e5c8af644a3519b47d
```

PowerShell 构建示例（将路径替换为本机路径）：

```powershell
$buildPython = 'X:/Python314/python.exe'
$buildWork = 'X:/build-artifacts/backend-build'
$embeddingSnapshot = 'X:/models/models--jinaai--jina-embeddings-v5-text-nano-retrieval/snapshots/ac5d898c8d382b17167c33e5c8af644a3519b47d'
$vcRedist = 'X:/BuildTools/VC/Redist/MSVC/14.51.36231/x64'
& $buildPython packaging/windows/build_backend.py --python $buildPython --work-dir $buildWork --embedding-source $embeddingSnapshot --vc-redist $vcRedist
```

`--python` 只用于建立专用 venv，默认是调用脚本的 Python。
`--venv` 默认为 `WORK_DIR/venv-3.14.10`，必须位于工作目录内；不使用系统 site-packages。
`--output` 可覆盖默认输出目录，目标必须不存在，且不能与工作目录互相包含。
`--prepare-only` 只准备依赖，便于提前下载。`--clean` 清除 PyInstaller 分析缓存。
venv、pip 缓存、临时目录、
PyInstaller 缓存、日志和中间产物都写入 `--work-dir`。
构建子进程的 PATH 只包含构建 venv 的 Scripts、基础 Python 安装目录、
Windows System32 和 Windows 目录；实际 PATH 写入 `build-config.json`。
每个 BINARY/EXTENSION 的来源必须位于构建 venv、基础 Python 的 `sys.base_prefix`
或 Windows 目录内，否则在收集产物前报错，列出包内路径和来源。

依赖来源：

- `backend/requirements.txt` 定义后端运行时需求。
- `backend/requirements-dev.lock` 提供版本、平台条件和哈希。构建器生成
  `WORK_DIR/requirements-runtime.lock`，保留这些信息，排除 `pytest`、
  `pytest-asyncio`、`pytest-timeout`、`ruff`、`iniconfig`、`pluggy`、`pygments`。
  升级仓库依赖时应复核此排除表。
- `requirements-build.txt` 固定构建工具和 Windows wheel 的 SHA-256。

安装全部使用 `--only-binary=:all: --require-hashes`，并运行 `pip check`。
sherpa-onnx 和 sherpa-onnx-core 均使用仓库锁定的官方 1.13.8 wheel。
不从 sdist 编译，也不装测试工具。ONNX Runtime、tokenizers 和 NumPy 使用仓库锁。

`backend.spec` 和 `bundle_support.py` 收集原生库、包数据和延迟导入模块。
应用数据白名单在 `build_backend.py:APP_FILES`：两份角色 JSON、persona bible、
模型能力清单、发音词典和 few-shot JSON；不整棵复制 backend 或前端资源。
jina 使用包内 Hugging Face hub 缓存布局及 `refs/main`，入口强制离线，
不复制到用户目录。tokenizer 和模型文件的白名单在 `EMBEDDING_FILES`。

重复 DLL 仅处理根目录副本与明确的包内库目录副本：逐对核对 SHA-256，
相同才移除根目录副本；不同则都保留。清单在 `dll-deduplication.json`。
最终目录中的同名 DLL 另行逐份计算哈希，写入 `duplicate-dll-audit.json`。
各 DLL 副本的文件版本与 SHA-256 记录在库存中。
`--vc-redist` 必填，指定 Build Tools 的 `Redist/MSVC/<版本>/x64`。
其下必须恰好有一个 `Microsoft.VC14*.CRT` 和一个 `Microsoft.VC14*.OpenMP`，
实际目录名及文件版本写入清单。当前锁定 wheel 需要至少 14.51 的运行库；
VS 2026 使用的目录名为 `Microsoft.VC145.*`。
冻结后把根目录和包内私有 VC 运行库全部替换为所选 Redist 文件；私有副本的路径及
文件名保持，包括 delvewheel 的哈希后缀，匹配来源时去掉该后缀。库存记录替换前
版本、哈希及替换后哈希。门禁认可导入方目录、`_internal/` 根目录，以及导入方所属包
的 `<package>.libs`、`<package>/.libs` 加载目录；其他包的同名 DLL 不满足该导入。
这些位置均缺少时，从 Redist 补到根目录。NumPy 已有私有副本时不再额外补根目录别名。
`additions` 列出补入文件及导入方。保留构建 PATH 顺序以供 PyInstaller 查找基础 Python
依赖，最终全部 VC 副本由显式替换和 SHA-256 校验确定。
所有 PE 文件都核对普通和延迟导入表；导入 VC 运行库的组件，其链接器版本不得高于
所选 Redist 的主、次版本。每个导入必须能在上述加载目录找到，并核对同名
私有预加载候选副本的版本；组件链接器版本不得高于任何候选副本。缺文件、版本
超出或副本不匹配 Redist 时停止，详情见 `vc-runtime-audit.json`。`audit_bundle` 是
只读门禁，便于对已生成的冻结包及故意改坏的副本进行核对。
`MSVCP140_ATOMIC_WAIT.dll` 是旧版自检模块快照中观察到的运行时加载项，未出现在 PE
导入表中；因此独立要求根目录必须包含它，冻结时缺少就从 Redist 补齐，门禁缺少
就报错。库存单列 `required_runtime_loads` 和 `missing_runtime_loads`，不推断加载者。
此前更换 E5 运行库后尚待 Windows 动态加载复核，暂时保留该项和 OpenMP 要求；
新 wheel 的普通/延迟导入表没有这两项，仍不足以排除运行时动态加载。
后端不使用 pythonwin GUI/MFC 接口，冻结时排除 `pythonwin`、`win32ui`、`win32uiole`，
避免分发依赖未入包 MFC 的未使用扩展；其余 pywin32 功能仍按分析结果收集。
排除 sherpa 的 `include/` 和 `.lib`。锁定的 sherpa 1.13.8 排除
`sherpa-onnx-c-api.dll`、`sherpa-onnx-cxx-api.dll`：包内其他 PE 不导入它们，
Python 源码也不在运行时加载它们；`_info.py` 仅为命令行输出编译参数。
两个 DLL 之间的导入不计为外部引用。这样少分发一份静态编入的 eSpeak NG；
`_sherpa_onnx.pyd` 中的 eSpeak NG 仍分发 GPLv3 原文及源码说明。
每次构建重新核对普通/延迟导入及 Python 加载调用，记录排除前后的文件数、总字节
和源码哈希到 `sherpa-imports.json`；存在外部引用或加载调用时保留两个 DLL。
同样核对并排除未被引用的 `onnxruntime/capi/onnxruntime.dll`，证据写入
`onnxruntime-imports.json` 和库存。锁定 Windows wheel 的三个 Python 文件中已有的
MSVC、NVIDIA 和 Linux 扩展加载调用按逐文件 SHA-256 复核；源码变化、新增加载调用
或出现该 DLL 的名称引用时保留，不靠版本号猜测。
dist-info 下的许可树及 ONNX Runtime 包内的 `LICENSE`、`ThirdPartyNotices.txt`
存入经过字节校验的 ZIP，避免深路径。tokenizers 沿用固定版本的上游许可补充。

## 验收

关窗后马上再开，可能弹「Amadeus 已经在运行。」，因为上一个实例还没退完。这是正常的，等一两秒再开就行。

先运行自检（使用新的临时数据目录，凭据后端设为 memory，禁用 dotenv）：
自检的令牌只要求非空，随便填，不要填真实令牌。

```powershell
$env:AMADEUS_DATA_DIR = 'X:/build-artifacts/check-data'
$env:AMADEUS_CREDENTIAL_BACKEND = 'memory'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:AMADEUS_LOCAL_API_TOKEN = 'self-check-only'
& desktop/src-tauri/resources/backend/amadeus-backend.exe --self-check
```

自检输出 Python 和 OpenSSL 版本以及进程实际加载的 DLL 路径。它要求 OpenSSL 3.5.x，
并确认 libssl 与 libcrypto 均来自冻结包。发布流水线把这些记录写进运行摘要。
自检导入 app，先导入 sherpa 原生扩展，再用 ONNX Runtime 和 tokenizers 离线加载 jina 并编码中文句子，
检查 768 维、有限数值和单位范数，还会实际加载 sqlite_vec 扩展。失败返回非零退出码。
两套运行库的双向导入测试在 `backend/tests/test_onnx_runtime_import_order.py`，不需要模型。
不下载或运行 ASR 模型。

完整冻结验收使用构建 venv 里的 websockets；后端子进程只继承 Windows 系统
变量及脚本生成的隔离变量，其 PATH 只有 Windows 和 System32，工作目录位于
新建的临时目录，清除 Python、HF 缓存、真实凭据和 sidecar 配置的继承影响。

```powershell
& "$buildWork/venv-3.14.10/Scripts/python.exe" packaging/windows/smoke_frozen.py --exe desktop/src-tauri/resources/backend/amadeus-backend.exe --work-dir 'X:/build-artifacts/backend-smoke'
```

验收自带 loopback 假 OpenAI 兼容服务，禁用 TTS，从后端 READY 行读取系统分配的端口；
使用 Windows `GetExtendedTcpTable` 同时核对后端 PID 的 IPv4/IPv6 TCP 监听，
要求只有 `127.0.0.1`。
检查 `/health`、WebSocket 的 auth → session.ready → chat.send → turn.completed、
用户及助手历史落库。分别杀掉假父进程和关闭 stdin，要求后端 10 秒内正常退出，
检查进程残留、SQLite 排他事务以及数据库文件重命名。
另一个用例独占一个端口并通过 `BACKEND_PORT` 指定它，要求后端非零退出、有 FAILED、无 READY，且没有残留进程。
结果、事件、后端日志和数据库保留在打印的 `SMOKE_ROOT` 下。

后端启动会探测固定的 9880 端口。因此验收先独占该端口并返回空响应；若已有服务
占用则验收报错退出，应在该端口空闲的环境中重跑。脚本不调用
`/health/dependencies`，不连接真实模型服务或 TTS，不读写 Windows 凭据管理器。

入口只监听 `127.0.0.1`；`BACKEND_PORT` 不设或为 `0` 时由系统分配端口，
设为 1–65535 时只绑定指定端口（被占用就失败，不换端口），其他值报错退出。
开发和隔离运行的前端端口用 `AMADEUS_FRONTEND_PORT` 设置，默认 1420，只接受 1–65535 的纯数字；
后端只允许该端口的 `http://127.0.0.1:<端口>` 和 `http://localhost:<端口>` Origin。
打包后只认 `http://tauri.localhost`，不再接受开发端口的 Origin。
就绪时 stdout 输出一行 `AMADEUS_BACKEND_READY {"version": 1, "port": <实际端口>, "pid": <后端进程 PID>}`，不带令牌。
`AMADEUS_PARENT_PID` 设置后看护对应进程，stdin EOF 也会请求 uvicorn 正常关闭。
桌面宿主需要在后端存活期间保持 stdin 管道打开。stdout/stderr 使用 UTF-8。
安装版的数据默认放在 `%LOCALAPPDATA%\com.amadeus.desktop\data`，可设置用户环境变量
`AMADEUS_DATA_DIR` 后重启应用以更换位置。NSIS 卸载默认保留数据；勾选删除应用数据时会删除
默认标识对应的数据目录。源码运行和后端可执行文件单独运行都必须显式设置非空的
`AMADEUS_DATA_DIR`；服务和 `--self-check` 缺少它时只向 stderr 输出一行说明并非零退出，
不创建数据目录。上面的自检命令和 `smoke_frozen.py` 已设置隔离目录。

入口清除测试兼容变量 `AMADEUS_DB_PATH`，使数据库继续受 `AMADEUS_DATA_DIR` 管理；
语音、素材相关用户配置（`SOVITS_SIDECAR_COMMAND`、`AMADEUS_ASSET_PACK_DIR`、
`SENSEVOICE_*`、`AMADEUS_VAD_MODEL`、`AMADEUS_REF_*`）继续继承。
uvicorn 最多等待活动请求 3 秒，为桌面宿主的 5 秒退出期限留出清理时间。
stdin 不是管道时，stderr 会记录等待 EOF 和请求退出的原因。

## 构建证据和许可

`WORK_DIR/logs/` 保存 venv、pip、PyInstaller、清单生成日志。
`build-config.json` 保存依赖输入哈希和模型文件哈希；`analysis.json` 保存 PyInstaller
TOC 的来源路径；`bundle-inventory.json` 保存版本、体积、最大文件/目录、去重和许可统计；
`build-result.json` 保存构建耗时。路径字段含本机构建位置，保持为本地产物。
`bundle-inventory.json` 的 `allowed_roots` 记录二进制来源范围；`non_venv_binaries`
逐项记录基础 Python、Windows 和所选 Redist 来源二进制的包内路径、来源、文件版本及 SHA-256。
没有 PE 文件版本资源时，`file_version` 为 null。此清单用于运行库来源及许可核对。

`THIRD_PARTY_LICENSES/manifest.json` 通过 TOC 来源文件和各发行包的 RECORD 对应，
只列实际收集到的发行包，不扫描后直接宣称整个 venv 都被分发。每条记录包含名称、
版本、License / License-Expression / License-File 字段、许可文件路径和 SHA-256；
许可文件按发行包放入 ZIP。`without_license_files` 显式列出没有 dist-info 许可文件的包。
模型卡随模型保存，`embedding-model.json` 记录模型来源、revision 和文件哈希。

## NSIS 安装包

先安装 VS 2026 Build Tools 的「使用 C++ 的桌面开发」工作负载。构建器通过
`vswhere` 要求唯一的完整 VS 2026 实例，选择其最高版本的 Redist，核对文件版本
至少为 14.51。`--vc-redist` 必须指向这个 x64 目录。Node、Rust 和 官方 CPython 3.14.10 x64
需已可用；工具版本随产物保存。

```powershell
py -3.14 packaging/windows/build_installer.py --work-dir 'X:/build-artifacts/installer' --embedding-source $embeddingSnapshot --vc-redist $vcRedist --config packaging/windows/p3-test.conf.json
```

一条命令依次冻结后端、生成统一许可目录、执行完整 `npm ci`、运行 `tauri build`。
生成许可目录时先在工作目录内安装非 dev npm 依赖，供许可收集使用；随后在
`desktop/` 执行完整依赖安装供前端构建使用。所有 npm 缓存、venv、临时文件、
`CARGO_TARGET_DIR`、前端产物和安装包均位于 `--work-dir` 下；`desktop/node_modules`
是工作区内的构建依赖。

每次构建创建独立的 `WORK_DIR/runs/<UTC时间>/`，保存后端、统一许可目录、前端产物、
实际传给 Tauri 的 JSON 配置、各阶段日志、冻结证据及安装包。
`WORK_DIR/installer-result.json` 指向最新成功结果，记录各阶段耗时、工具及链接器路径、
主程序导入表和链接器版本、安装包大小与 SHA-256。缓存和 Cargo 输出可在同一工作目录复用。
构建器显式选择该 VS 2026 的 `link.exe`，由 Tauri 配置的 `build.windows.staticVCRuntime`
启用静态 VC 运行库链接，并检查主程序的 PE 导入表是否含有动态 VC 运行库。
实际编译阶段透传 `-- --locked`。

两个构建脚本共用 `bundle_support.sanitized_build_environment`，只继承白名单中的
Windows 系统/用户目录、PATH/PATHEXT、Cargo/Rustup 目录与工具链选择、标准代理和
CA 信任路径；具体名字见 `BUILD_ENV_NAMES`。未知变量一律删除，包括任意命名的
API 密钥、访问令牌和应用配置；只打印被删除的变量名。安装构建器保留 PATH，供
npm、node、cargo 查找工具；HTTP_PROXY、HTTPS_PROXY、ALL_PROXY、NO_PROXY 等代理
变量及其大小写形式保留，供 npm、cargo 和源码下载联网。代理 URL 如果含用户名和
口令，也会随这个允许的代理设置传给构建子进程。后端冻结继续使用只含专用 Python
与 Windows 目录的 PATH；这些处理只作用于子进程，不修改用户的持久环境变量。

Tauri CLI 2.11.3 在 Rust interface 初始化时调用 `rewrite_manifest` 同步 tauri 和
tauri-build 的 features，并重新序列化 Cargo.toml；CRLF 可能变为 LF。副本对照实验中，
是否传 version 覆盖都会发生相同行尾变化。允许修改范围内没有简单的 CLI 开关避开
这一步；构建结束打印 `CARGO_MANIFEST_NOTE`，记录字节变化及规范化后内容是否相同。
脚本不恢复清单、不运行 git checkout；内容若发生实质变化则报错。

`p3-test.conf.json` 使用 `com.amadeus.desktop.p3test`、`Amadeus P3 Test`，版本跟随正式配置，
仅通过 `tauri build --config` 覆盖测试标识，不改正式配置。测试数据默认位于
`%LOCALAPPDATA%/com.amadeus.desktop.p3test/data/`。不传 `--config` 时使用正式标识；
安装验收应始终传测试配置。安装模式为 `currentUser`，WebView2 保持在线
`embedBootstrapper`。卸载的「删除应用数据」默认不勾，静默卸载保留用户数据。

`licenses/manifest.json` 统一记录 Python、CPython/native、VC、Windows 目标的 Rust
运行时依赖、非 dev npm 包、字体、jina 和 GPL/LGPL 材料。Rust 图不遍历 build/dev
依赖和 proc-macro 依赖链；许可原文来自本机 crate 缓存。Python 许可 ZIP 沿用冻结清单，
缺许可 wheel、crate 和 npm 包的上游原文由 `upstream_materials.json` 固定 URL、ref
和 SHA-256。crate 提交与 `.cargo_vcs_info.json` 核对；npm 提交按 registry gitHead
确认。selectors 按源码头声明附官方 MPL-2.0，机器字段 `text_source=generic`、
`version_correspondence=null`，并列入 coverage_gaps；这份通用文本未宣称来自对应
提交。react-remove-scroll-bar 2.3.8 的对应
提交及 tag 无法取得，使用固定的其他提交原文，并在清单明确记录版本对应例外。
libquadmath 未在二进制中找到符号或字符串，LGPL 原文作为预防保留。
没有许可文件、版本差异、CPython 主许可未覆盖的段落及未确认的源码信息均单列。
许可 ZIP 成员时间戳固定为 1980-01-01，避免原始文件 mtime 影响容器哈希。安装后的
核对命令检查所有许可文件、ZIP 成员哈希及组件安装路径，并反查目录文件集合，
缺失或多余文件均拒绝；直接核对构建许可目录可调用 `verify(root, license_dir)`：

```powershell
& 'X:/build-artifacts/installer/backend-build/venv-3.14.10/Scripts/python.exe' packaging/windows/license_bundle.py --verify 'X:/安装 测试'
```

eSpeak NG、piper-phonemize 的归档地址和预期 SHA-256 从 sherpa v1.13.8 的固定 CMake
文件读取。源码包保留这些归档、sherpa v1.13.8 源码及许可说明，不解包或执行下载的代码。
Sherpa v1.13.8 归档固定 SHA-256 为
`b63b7613812346f2d1396a3a7f94accd47539e3dadc3ea385ba6474c70ab9897`。
下载必须提供预期哈希；源码归档上限 64 MiB，许可材料上限 2 MiB，同时检查响应
长度与实际读取量。先写临时文件，核对通过后改名；失败清理临时文件，损坏缓存
会被删除并报错，下次调用可重新下载。
可独立运行以下命令生成源码包；发布者将它与对应版本的安装包一起发布：

```powershell
py -3.14 packaging/windows/source_materials.py --work-dir 'X:/build-artifacts/installer/materials'
```

统一许可目录和源码包均为生成物，不提交。源码目录默认资源占位为
`desktop/src-tauri/resources/licenses/`；构建器通过 JSON Merge Patch 将后端和许可
资源映射到工作目录中的实际生成物。

## 发版前演练

本版更新说明写在 `.github/release-notes/<版本>.md`（见该目录 README）。它进入
`latest.json` 的 `notes` 和 Release 页面；标签构建缺这个文件或文件为空时，
`release_artifacts.py check` 在构建前失败。

正式版发布后，把该次标签构建的 `amadeus-installed-files-<版本>` 产物（安装目录里的完整文件
清单）提交为 `packaging/windows/installed-files/v<版本>.txt`。之后各版本的安装和卸载按这些
清单删除旧版装过、新版不再装的文件（`stale_files.py`、`desktop/src-tauri/windows/stale-cleanup.nsh`）。
最新正式版的清单不在仓里时，下一个标签构建在 `release.yml` 里失败，其他构建只给警告。

候选安装包出自一次 Windows release 运行后，在 Actions 手动运行
「Windows release rehearsal」（`.github/workflows/release-rehearsal.yml`），输入该运行 ID。
该运行须是本仓库构建的成功 `release.yml` 运行（标签、手动、本仓分支的 PR 均可；fork 的 PR
构建会被 `release_candidate.py` 拒绝，候选安装包要在 runner 上以管理员权限安装）。
两个 job 各用一台干净的 GitHub Windows runner：

- `rc-checklist`：`rc_checklist.py` 安装候选包，按 RC 清单 11 项走一遍，外网由防火墙挡住，
  模型服务是本机假服务。
- `upgrade`：`upgrade_rehearsal.py` 安装 GitHub Releases 上最新正式版（核对 SHA-256），
  登录、聊天、生成记忆、搬数据目录，再由旧版「关于 → 检查更新」走真实的应用内更新升到
  候选版。runner 的 hosts 把更新地址的主机指向本机，并临时信任一张一小时有效的根证书，
  本机原样提供候选运行的 `latest.json` 和安装包；结束后恢复 hosts、删除根证书。候选必须带
  更新签名（标签或手动运行），版本须高于旧版，更新说明不能为空，且「关于」显示的说明须与
  `latest.json` 一致。升级后检查数据、目录指针、SQLite 完整性和旧进程退出。

Python 版本取自 `release.yml`，不另写。

## 交付边界

- 冻结验收须覆盖本机产物、离线 jina、sherpa 导入、假服务聊天和退出。安装包需要另外完成
  安装、覆盖安装、卸载及数据保留验收；ASR/VAD 推理、真实 Provider、TTS、素材包、
  无开发环境的 Windows VM、从旧版本升级和正式标识安装不在本机测试范围内。
- 构建器不安装系统软件。VC 运行库以 app-local 文件分发，安全更新依赖重新构建发版；
  干净环境中的 VC / WebView2 验收和 CI 出包由后续发布验收完成。
- 本地令牌和跨前后端的动态端口发现属于 P4；本入口的端口环境变量不代替该协议。
- 未签名。最终发布应以待发布产品版本重新构建并重新验收。
