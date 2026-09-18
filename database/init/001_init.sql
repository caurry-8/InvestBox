-- ============================================================
-- InvestBox 数据库初始化脚本（Phase 0）
-- ------------------------------------------------------------
-- 本阶段仅建立最小基础设施，不创建任何股票 / 行情 / 财务表。
-- 股票数据模型将在后续阶段以增量迁移脚本的形式加入。
-- ============================================================

-- 应用元信息表：用于记录当前 schema 版本，便于后续做迁移
CREATE TABLE IF NOT EXISTS app_meta (
    key         TEXT PRIMARY KEY,
    value       TEXT        NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO app_meta (key, value)
VALUES ('schema_version', '0')
ON CONFLICT (key) DO NOTHING;

INSERT INTO app_meta (key, value)
VALUES ('initialized_at', now()::text)
ON CONFLICT (key) DO NOTHING;
