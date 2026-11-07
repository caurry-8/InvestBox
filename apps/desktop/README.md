# InvestBox Windows 桌面开发与便携测试版

Electron 独立窗口加载现有 `/screening`，不重写 React 页面、筛选协议或分析算法。
`npm run desktop` 仍是依赖开发环境的原型；`npm run desktop:portable` 生成自带运行组件的便携目录与 ZIP。
便携版不是安装器，仍标记为**待全新 Windows 异机验收**。
第三阶段在原模拟框架上接入 HTTPS daily-only 更新；详见 [DAILY-UPDATES.md](DAILY-UPDATES.md)。
窗口菜单「行情数据」提供自动/手动检查、进度、重试及 Windows 用户级加密 Token 配置。
便携版随包携带经过清理和验证的公共股票池及日线 seed，首次自动初始化用户版本并显示简洁设置向导。
已有用户版本优先恢复，损坏时停止并保留文件；外部开发 Analysis 被复用时不启用更新。

## 本机启动

前提：Windows 10/11（家庭版可用，无需管理员）、Node.js >=22.12、项目 Node 依赖、
仓库根目录 `.venv-py313/Scripts/python.exe` 及声明的开发/构建依赖均已安装。旧环境保留但不再作为默认入口。
Electron 版本锁定在模块 package.json；首次安装需要网络下载官方运行组件，之后可离线打开本地窗口。

在项目根目录的 PowerShell 执行：

```powershell
npm run desktop
```

首次取得本分支时先执行项目既有的 `npm install`，以安装新增 Electron 依赖。
主命令先构建共享包、桌面主进程，再打开一个带标题栏、无浏览器地址栏的窗口。
关闭窗口即关闭本次拥有的服务；原先运行的开发服务保持运行。

配置沿用各服务现有 `.env` 与进程环境变量，不复制、不生成、不修改 `.env`：

| 连接 | 原型约定 |
| --- | --- |
| Web | `http://localhost:3000/screening` |
| Web → API | `NEXT_PUBLIC_API_BASE_URL`，本机 4000 |
| API → Analysis | `ANALYSIS_BASE_URL`，本机 8000 |
| API CORS | 包含 `http://localhost:3000` |
| 数据源 | `STOCK_PROVIDER=sqlite`，不接受样本或网络降级 |
| 数据库 | 沿用 `SQLITE_PATH` → `INVESTBOX_DB_PATH` → Analysis 现有默认路径解析 |

注意：现有 `default_database_path()` 的 `parents[5]` 实际指向仓库上级目录，
当前本机因此使用上级 `database/investbox.db`，与旧注释描述不同。本原型保持该行为；没有移动或创建数据库。
如需要指定已有数据库，可只在当前终端设置 `INVESTBOX_DB_PATH` 后运行主命令；更高优先级的 `SQLITE_PATH` 仍优先。
本阶段端口固定；发现非本机地址、错误服务或配置不一致会报错，不自动换端口或修复配置。

## 模块文件

```text
apps/desktop/
  package.json / tsconfig.json / eslint.config.mjs
  README.md / startup.html
  native/
    supervisor.ps1 / WindowsJob.cs
  python/
    preflight.py / test_preflight.py / portable_entry.py
    requirements-build.txt / constraints-portable.txt
  scripts/
    build-portable.mjs / verify-portable.mjs
  runtime/
    api-entry.mjs
  src/
    main.ts / config.ts
    service-manager.ts / service-manager.test.ts
    windows-process.ts / windows-process.test.ts
    smoke.ts / reuse-smoke.ts
    portable.ts / portable.test.ts
```

生产构建需显式设置 `INVESTBOX_SEED_SOURCE` 为独立数据库副本。构建器重建仅含公共股票信息和日线的全新 schema v3 文件，
只允许 `resources/seed/investbox-seed.db` 进入发行包，不会复制原始备份、历史日志、配置或空闲页。
首次启动的 bootstrap 继续复用版本库备份、封存和恢复协议，不改 schema 或指标算法。

模块之外修改根启动脚本和依赖锁；Web 配置仅在便携构建时启用 standalone，
Analysis 连接增加默认关闭的只读选项及回归测试。技术指标、DSL、数据库 schema 未变。

## 服务生命周期与安全边界

- 按 Analysis → API → Web 顺序检查健康状态；开发模式复用已有就绪服务，不纳入桌面进程清理。
  便携模式遇到已有监听则停止且保留原进程，避免复用不能证明只读权限或版本一致的旧服务。
- 开发模式缺失服务使用项目 Python 入口、Node + tsx API 入口及 Next.js dev；便携版使用随包运行组件。
  不使用 npm/watch 外层守护进程，保持业务入口和各自工作目录一致。
- 启动前用 `mode=ro` 查询 SQLite 当前 WAL 可见快照，核对 schema、表/列/索引、触发器及待回填。
  不用 immutable 快照代替当前事实；失败、缺库、待迁移或待回填均停止，不运行同步或修复。
- 桌面启动的 Analysis 强制 `SQLITE_READ_ONLY=true`；便携入口也固定只读。
  `mode=ro` + `query_only` 拒绝 SQL 写入，初始化仅检查 schema 版本，跳过 DDL、UPSERT、迁移和回填，
  不设置 journal_mode。正常开发/同步的默认连接行为不变。请勿在打开期间手工替换数据库文件。
- 服务单次探测约 2.5 秒；Analysis/API/Web 就绪等待分别为 45/30/90 秒，监督进程启动上限 15 秒。
  失败时回收已启动的自有服务并提示原因及日志；不无限等待、不终止未知端口占用者。
- Windows Job Object 在进程创建时原子关联，所有子孙进程继承同一个 Job；只继承标准日志/NUL 句柄。
  正常关闭、启动失败或 Electron 意外退出时，由监督进程关闭 Job 回收整棵自有进程树。
  不按进程名、端口或外部 PID 批量杀进程。模拟更新仅写独立候选库；即使被 Job 终止，已启用版本仍保留，未确认切换由下次启动恢复。
- 单实例锁避免重复桌面实例；渲染器关闭 Node 集成，开启 context isolation/sandbox/webSecurity，
  拒绝额外权限、新窗口和跨来源导航。开发服务器和系统权限保持原样，生产包仍需单独收紧。
- 日志在 `%APPDATA%/InvestBox-Desktop-Prototype/logs/<本次时间>/`，不输出 `.env`、Token 或完整筛选结果。
  Chromium 用户配置也独立放在 `InvestBox-Desktop-Prototype`，不复用历史测试浏览器目录。
- 便携版的配置、日志、临时文件与 Web 运行副本在 `%LOCALAPPDATA%/InvestBox/`。
  首次向导从公共 seed 建立用户版本，不显示文件选择框；已有数据优先恢复，不覆盖损坏文件。
  API/Analysis/Web 均仅监听回环地址。生产子进程不继承开发环境凭据、Node/Python 搜索路径。
- SQLite 筛选和手动条件不依赖联网；自然语言 LLM 功能仍遵循原项目配置和网络要求。原型不主动同步数据。

## 定向验证

```powershell
npm run test --workspace @investbox/desktop
npm run lint --workspace @investbox/desktop
npm run typecheck --workspace @investbox/desktop
npm run build --workspace @investbox/desktop

Push-Location services/analysis
$env:PYTHONPATH = (Get-Location).Path
..\..\.venv-py313\Scripts\python.exe -B -m pytest ../../apps/desktop/python/test_preflight.py -q -p no:cacheprovider
..\..\.venv-py313\Scripts\python.exe -B ../../apps/desktop/python/preflight.py
Pop-Location
```

Node 定向测试覆盖外部服务复用、端口冲突、超时、启动失败、关闭竞态，
并用合成 HTTP 进程实测 Windows Job 正常及异常退出回收。Python 测试只创建临时合成库，检查拒绝迁移/回填、WAL 可见性和字节不变。

可选真实窗口检查（会启动缺失服务并在完成后关闭）：

```powershell
npm run build:shared
npm run smoke --workspace @investbox/desktop
```

检查窗口页面、手动编辑器交互、跨域 API 健康/字段/规则校验，不自动执行真实全市场筛选、LLM 或同步。
窗口截图保存在系统临时目录 `investbox-desktop-smoke.png`。
`npm run smoke:reuse --workspace @investbox/desktop` 要求三个端口初始空闲：
先启动测试拥有的真实 API，再验证桌面复用它、关闭后它仍健康，最后由测试自身回收该 API。
这两个命令仅供明确运行环境验收时使用，不属于默认单元测试。

明确授权真实全市场只读筛选时，可执行 `npm run smoke --workspace @investbox/desktop -- --screening`，
通过窗口操作手动编辑器执行一次 `MA20 > 5`，记录汇总/耗时/行情日期；普通 smoke 默认不执行筛选。

## 便携构建与隔离验收

构建机仍需 Node、项目依赖、Windows PowerShell，以及隔离的 Python 构建环境：

```powershell
<已确认的 CPython 3.13 x64 路径> -m venv .venv-py313
.\.venv-py313\Scripts\python.exe -m pip install -r services/analysis/requirements-dev.txt -r apps/desktop/python/requirements-build.txt pip==26.1.2
npm run desktop:portable
```

Python 依赖由 constraints-portable.txt 约束；开发和冻结构建均使用根目录 `.venv-py313`，不修改或删除原有虚拟环境。
每次生成新的 `apps/desktop/release/<构建号>/InvestBox-win32-x64/` 和 ZIP；不覆盖、删除旧产物。
构建缓存放在忽略的 `.tmp-desktop-build/`。`release/latest.json` 指向最新成功构建。

运行组件：Electron 自带 Node（通过明确的 `ELECTRON_RUN_AS_NODE=1` 启动生产 JS）；
Next.js standalone 与静态资源；esbuild 打包的 Express；PyInstaller onedir 的 Python/FastAPI 及第三方库；
预编译 Windows Job DLL 与系统 PowerShell 监督进程。无需用户预装 Node/Python/开发工具。
Web 在用户目录运行副本中写缓存，安装资源保持不变。运行进程均有明确的关闭归属。

构建器只复制允许的资源，排除 `.env`、真实库、源码/测试等；检查已知敏感配置值和开发机路径，
生成逐文件 SHA-256 清单及实际 Python 包版本，附带运行时许可证。构建时联网安装依赖，成品启动不调用 npm/pip。

仅在授权真实筛选验收时运行：

```powershell
npm run portable:verify --workspace @investbox/desktop
```

验收工具不分发给用户：解压 ZIP 到项目外临时目录，不预设数据库路径和用户配置，限制 PATH 并污染开发解析路径。
通过本次窗口临时开放的本机调试端口操作首次向导、Token 保存、真实更新与筛选；验证再次启动不覆盖用户版本，
并注入 seed 缺失/损坏、用户数据损坏、更新锁占用及切换中断。仅修改隔离副本，不连接生产数据库。
正常双击启动不开放调试端口。该验证仍不能替代全新 Windows 家庭版、物理断网和 Defender/SmartScreen 验收。
首次使用步骤见 [PORTABLE-README.md](PORTABLE-README.md)，随发行目录复制为 START-HERE.md。

## 后续交付工作（本阶段不实施）

1. **安装器与签名**：便携运行组件已实现；安装器、代码签名、原生图标/版本发布流程和异机兼容矩阵另行实施。
2. **用户数据维护**：首次 seed 初始化和候选版本恢复已实现；数据集更换、自动清理旧版本和跨 schema 迁移另行设计。
3. **敏感配置**：不得把当前 `.env`、真实数据库、Token 打进包；通过用户设置或 Windows 凭据机制保存，
   日志脱敏。固定的前端公开 API 地址须与生产本地服务端口规划一致。
4. **独立每日同步**：在后续阶段实现独立本机任务及用户可控的凭据/限频/状态管理；同步写入和升级/关闭协调，
   不依赖窗口常开。此次不注册或改动任何计划任务。
5. **Windows 交付验收**：签名与 SmartScreen/Defender 验证、安装/卸载权限、实际体积与启动时间测量、
   全新 Windows 家庭版测试、离线冷启动和无网络报错、端口安全及崩溃/升级恢复。
   不要求用户关闭杀毒软件；自动更新另行授权实施。

实现参考：[Electron 安全设置](https://www.electronjs.org/docs/latest/tutorial/security/)、
[Windows Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)、
[创建进程时设置 Job/句柄列表](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute)。
