# 家庭版数据更新框架（模拟模式说明）

本文保留显式合成模式的验收协议。真实 daily-only 更新现已另行实现，见 [DAILY-UPDATES.md](DAILY-UPDATES.md)。
模拟模式仍仅使用标记的合成库，不读取真实 Token 或访问数据源，不可代替真实验收。

## 离线验收

在项目根目录执行：

```powershell
npm run smoke:updates --workspace @investbox/desktop
```

测试只使用新建的 `InvestBox-update-acceptance-*` 临时目录、两只合成股票和随机端口上的自有 Analysis。
它操作真实 Electron 状态窗口，验证自动更新、手动权限错误提示、Windows DPAPI 加密、启动失败回滚、
旧库只读筛选 HTTP 200 和进程回收。不会打开已有数据库或访问数据源网站。
合成 Token 验证后移除，其余验收文件保留以便检查；不自动清理历史目录。

如需开发者手动操作整个模拟桌面，可先创建新的隔离合成环境，再传入显式参数：

```powershell
$env:PYTHONPATH = "$PWD/services/analysis;$PWD/apps/desktop/python"
$sandbox = Join-Path $env:TEMP ("InvestBox-update-manual-" + [guid]::NewGuid())
.venv-py313/Scripts/python.exe -B apps/desktop/python/test_update_worker.py $sandbox
npm run start --workspace @investbox/desktop -- --update-simulation=$sandbox
```

手动入口必须具有 `sandbox.json` 标记、合成 fixture 和带专用标记的 seed.db；用户目录固定为隔离目录内的 `user/`。
所有 3000/4000/8000 端口必须空闲，不复用或停止已存在的服务。模拟验收不可用于真实数据更新或家庭用户交付。

## 数据库安全协议

1. 仅通过 SQLite `mode=ro` + backup API 读取合成源库，包含已提交 WAL；不会直接复制正在使用的 `.db` 文件。
2. 每次增量基于当前版本创建唯一候选文件。候选写连接与只读 Analysis 分离，不调用通用 initialize、迁移或回填。
   复用现有增量日期规划、行情/每日指标规范化、分类重试和 Repository UPSERT，不修改指标算法与 DSL。
3. 显式日历必须覆盖最近本地交易日至模拟当前日期。股票列表及停牌豁免必须声明完整；检查必要字段、日期、重复行、
   行情与每日指标收盘价一致性，并读取落盘数据复核覆盖。最新本地日期也检查，部分写入不能被视为已完成。
   一轮上限 45 个待同步交易日，超出则停止；不自动变成全量历史下载。
4. 完成 WAL checkpoint、转为独立 DELETE journal 文件、integrity_check、schema 预检、文件落盘及 SHA-256 后，才记录 prepared。
5. Analysis 的桌面包装层拒绝新数据请求，等待已接收请求全部退出；超时则保留原服务和版本。控制端点仅回环可达，
   需本次随机能力凭证，且不会改变原 API 路由、筛选响应或运算语义。
6. 只停止桌面拥有的 Analysis，原子替换用户目录 active.json，按候选库重启只读 Analysis，启动时保持查询暂停。
   核对健康状态及数据库路径后提交确认、恢复查询，再显示模拟成功。Web/API 不重启。
7. 任一步失败则切回旧指针并重新启动旧 Analysis。prepared/activating 阶段中断，下一次 bootstrap 自动恢复旧指针。
   回退或查询恢复失败时明确提示重新打开，保持查询暂停。数据库版本不覆盖、不自动删除；磁盘不足则停止。
8. 工作进程也由 Windows Job 持有，关闭桌面或父进程崩溃后回收。操作锁由操作系统持有，中断后自动释放。

失败候选、版本和诊断清单保留在隔离用户目录 `update-data/`；本阶段不实现自动空间回收。
模拟成功仅代表日线与每日指标范围，不代表财务、估值和技术缓存均已刷新。已有历史段不作全量重新认证。
已覆盖进程中断与 Windows 文件共享冲突模拟，未将其宣称为物理断电或所有磁盘故障的实机验收。

## 凭据

Token 输入为密码框，提交后清空；渲染进程没有读取 Token 的 API。仅当 Windows `safeStorage` 可用时保存，
由 Electron 使用当前 Windows 用户的 DPAPI 加密，存入用户目录 `credentials/tushare.dpapi`。
模拟模式不读取或发送真实 Token。真实模式由主进程解密，通过匿名 stdin 管道交给 daily 更新器；
不进入命令行、环境变量、日志或打包内容，无明文存储回退。详见 DAILY-UPDATES.md。

## 真实接入的当前边界

真实模式只依赖 daily，已另行验证 HTTPS、独立用户库导入及候选切换。
不再要求高级接口，但无法仅凭 daily 确认少量漏取的具体原因，也不刷新股票列表、估值等数据。
首次空库初始化、旧版本自动清理、实体断电及全新 Windows 异机验收仍未完成。
新版便携包是否生成及验收结果，以本轮报告为准；旧版包不会自动获得更新能力。
