# 离线历史数据升级

本功能复用 `update-data/versions`、`active.json`、`switch.json` 和现有更新锁，
不新增数据库 schema 或第二套切换协议。本轮不包含扩展历史发行资源，也不授权数据分发。

## 资源与触发

未来确认使用及分发权限后，可单独准备 `resources/history-upgrade/`：

- `history.db`：经过核验的独立历史数据文件，不能是用户正在使用的数据库。
- `manifest.json`：显式指定不可变升级 ID、SHA-256、行数、起止日期及已知覆盖告警。

清单格式（以下仅为结构说明，不是真实资源或哈希）：

```json
{
  "kind": "investbox-history-upgrade-v1",
  "id": "approved-history-version",
  "sha256": "<history.db SHA-256>",
  "quotes": 123,
  "first_trade_date": "YYYY-MM-DD",
  "latest_trade_date": "YYYY-MM-DD",
  "warnings": ["逐项记录仍未解决的覆盖告警及未知原因"]
}
```

现有打包脚本不会自动加入该目录，也不会查找开发机数据库作为替代来源。
没有资源目录时，原启动、seed 初始化和日线增量更新流程保持不变。
有资源时，仅由桌面程序自有 Analysis 的家庭版启动流程执行；不接管外部服务。
离线 worker 的 `prepare-history --history-directory ...` 不接收 Token，不访问数据源。

## 合并与恢复

1. 校验资源哈希、schema v3、完整性、主键、数量、日期及必要行情字段。
2. 在现有更新锁下通过 SQLite backup 创建全新候选版本，旧库继续提供查询。
3. 显式按列名执行 `INSERT ... ON CONFLICT(ts_code,trade_date) DO NOTHING`。
   绝不更新已有键的任何字段，包括 NULL、更新时间和较新的行情。
4. 核对全部已有行情字段、其他表、schema、重复键、总数和日期范围，再 seal 候选库。
5. 升级 ID 和源哈希写入候选版本的 `history_upgrades`；告警随版本及切换日志保留。
6. 复用暂停并排空查询、自有 Analysis 停止、原子指针切换、重启健康检查、commit、恢复查询。
   标记与数据指针一起生效；回退时标记也回退。后续日线更新会继承已完成标记。
7. 准备中中断只留下未激活候选；prepared/activating 阶段异常退出由原 bootstrap 恢复旧指针。
   验证或健康检查失败保留旧版本。关闭取消继续复用现有 worker Job 和退出清理。

重复启动检测到同 ID、同哈希已完成时返回新增 0；同 ID 换内容会拒绝。
最新日期始终取合并库真实 `MAX(trade_date)`，不采用资源清单日期覆盖用户最新日期。
配置、DPAPI Token、日志及其他用户文件不参与合并或版本标记。

## 必须保留的现有数据告警

- 2025-04-29、2025-04-30、2026-04-29、2026-04-30 存在股票覆盖告警。
- 758 只股票存在历史缺口，其中 26 只需要关注近期计算影响。
- 000407 在 2025 年缺少 10 个市场行情日期，原因未知，不能认定为停牌。
- 原有 `pct_chg` NULL 保持原样，不回填、不覆盖。

本轮仅合成库定向验证。真实规模升级耗时、重打包后的隔离启动和异机验收尚未执行；
现有 worker 超时会安全取消，正式发行前仍需验证约 270 万行规模下的升级预算。
