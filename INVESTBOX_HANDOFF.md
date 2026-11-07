# InvestBox 开发交接

InvestBox 是 A 股研究和条件筛选工具。Next.js Web 提供筛选界面，Express API 转发分析请求，Python Analysis 负责 SQLite 查询、指标和确定性筛选。Electron 桌面端复用 Web 界面，管理本机服务及行情更新。自然语言是辅助入口。

## 恢复开发

1. 给新 GitHub 账号授予私有仓库 `caurry-8/InvestBox` 的访问权限。备份验收通过后运行 `git clone --branch backup/investbox-2026-11-07 https://github.com/caurry-8/InvestBox.git`。用 `git rev-parse HEAD` 对照本机备份报告中的已验证 SHA；提交本身不写入其自身哈希。
2. 安装 Node.js（桌面要求至少 22.12）和 CPython 3.13 x64。在根目录运行 `npm ci`，用 `py -3.13 -m venv .venv-py313` 创建环境。从根目录运行 `.venv-py313\Scripts\python.exe -m pip install -r services/analysis/requirements-dev.txt`。
3. 按 README 和 `.env.example` 在本机配置服务。数据库、真实 `.env` 和凭据不在 Git 备份中，须用授权的独立副本或本机安全存储单独恢复。
4. Web 与 API 分别运行 `npm run dev:web`、`npm run dev:api`；进入 `services/analysis` 后用项目虚拟环境运行 `python -m uvicorn app.main:app --port 8000`。Windows 桌面也可在根目录运行 `npm run desktop`。端口及数据库路径详见桌面 README。

## 测试与构建

- 根目录：`npm test`、`npm run lint`、`npm run typecheck`；桌面测试：`npm test --workspace @investbox/desktop`。
- 在 `services/analysis` 使用项目环境运行 `python -m pytest`。更新验证应使用合成输入及独立数据库，不运行真实行情验收脚本作为日常测试。
- Web/API 生产构建：`npm run build`。Windows 便携构建依照 `apps/desktop/PORTABLE-README.md`，安装声明的冻结构建依赖，指定已批准的本地独立 seed (`INVESTBOX_SEED_SOURCE`)，再运行 `npm run desktop:portable`。家庭候选另需明确启用候选模式并提供已核验历史资源。不要将生产数据库作为输入。

## 当前状态和后续工作

- 已有条件筛选、均线及指标交叉窗口、连续状态条件、结果代码复制，以及桌面候选库、覆盖提示与回滚。稳定历史基点：`master` 的 `ab005a291e7692c03f1611abcb3fa1a973a2e0c9`；开发成果备份目标为 `backup/investbox-2026-11-07`。
- 家庭候选 `20261020133411966-family-candidate` 既有记录：60 项展示测试、32 项桌面回归及 27 项 Python 定向测试通过。该候选未完成窗口实机与正常自动更新端到端验收。一次历史独立请求中，池内覆盖 5555/5568，13 只缺失原因待核实，另有 9 个池外代码；候选已回滚，不能据此认定生产数据更新完成。
- 先做隔离窗口验收和多日期恢复验证，再评估发行。历史数据许可及原始证据应在本机单独保存。备份不替代发行包、数据库和受保护验收现场的本地归档。
