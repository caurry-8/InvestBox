# database

InvestBox 的 PostgreSQL 相关配置与初始化脚本。

## 当前状态（自 Phase 0 起未变化）

- 只提供**连接配置**与**最小初始化脚本**。
- **尚未承载任何业务数据**：股票列表在内存中（Phase 1），筛选指标用的是模拟数据（Phase 2A），
  都没有落库。
- 本机当前未安装 PostgreSQL 服务端与 `psql` 客户端，因此未做真实连接验证。

## 目录说明

| 路径 | 说明 |
| --- | --- |
| `init/001_init.sql` | 初始化脚本，仅创建 `app_meta` 元信息表 |
| `../docker-compose.yml` | 本地开发用的 PostgreSQL 容器（本机无 Docker 时暂不可用） |

## 启动数据库（需要 Docker）

```bash
cp .env.example .env      # 按需修改 POSTGRES_* 变量
docker compose up -d postgres
docker compose ps         # 确认 healthy
```

`init/` 目录已挂载到容器的 `/docker-entrypoint-initdb.d`，容器**首次**创建数据卷时会自动执行其中的 SQL。
如果数据卷已存在，需要手动执行：

```bash
docker compose exec -T postgres psql -U investbox -d investbox < database/init/001_init.sql
```

## 连接信息

| 变量 | 默认值 |
| --- | --- |
| `POSTGRES_HOST` | `localhost` |
| `POSTGRES_PORT` | `5432` |
| `POSTGRES_DB` | `investbox` |
| `POSTGRES_USER` | `investbox` |
| `POSTGRES_PASSWORD` | `change_me`（占位值，请自行修改） |

## 后续扩展约定

1. 新增表结构时，按 `init/00N_xxx.sql` 递增编号追加，不要修改历史脚本。
2. 股票 / 行情 / 财务 / 指标等数据模型属于后续阶段，本阶段禁止提前创建。
3. 迁移工具（如 Prisma Migrate、Flyway）在真正需要写入数据时再引入，避免过早复杂化。
