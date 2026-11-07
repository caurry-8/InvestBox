# 内部凭据预检

显式 `--credential-preflight` 参数在主进程正常定位 `userDir` 后分流，
不进入 `start()`、bootstrap、服务启动或更新。普通启动不会执行预检；
私人离线版和更新模拟模式拒绝该操作。没有新增 renderer IPC 或凭据回显。

调用链：`CredentialVault.readForWorker()` 在主进程使用原 `safeStorage`
解密 → `runUpdateWorker` / Windows Job 的匿名 stdin → 独立
`credential_preflight.py` → 固定状态 → 主进程退出。

worker 只校验 stdin 是否为空以及是否为16～256位ASCII字母数字。
解密只能由主进程完成，worker不持有DPAPI密钥；`CREDENTIAL_OK`仅代表本地
存储/格式/传输检查成功，不代表Token在Tushare有效或拥有接口权限。
worker不导入更新器、HTTP客户端、应用配置或SQLite，不接受数据库路径参数。

预检日志仅写入新建的系统临时 `InvestBox-credential-preflight-*` 目录，
只保存固定状态；不记录路径、原始异常或凭据。worker等待上限10秒，
异常退出/超时/协议异常返回 `CREDENTIAL_WORKER_FAILED`。

开发源码入口可在编译后使用 `electron apps/desktop --credential-preflight`，
它使用正常开发profile；正式家庭版在未来明确构建并授权后才会使用正式profile。
现有 `--user-data-dir` 同时控制Electron配置和vault根，不允许另传凭据根目录。
不要把正常用户密文配到隔离profile，不复制Local State或密钥。
旧发行包不包含新入口，不要对旧EXE误称已具备该能力。

真实凭据预检必须单独获得用户确认后执行。本轮仅在全新合成profile测试，
不调用任何真实存储。该入口会让Electron使用所选profile的正常运行上下文；
本地应用配置的底层维护行为不能解释为纯文件级只读，因此不得擅自对真实profile运行。
