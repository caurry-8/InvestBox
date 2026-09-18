import pg from "pg";

import type { HealthCheck } from "@investbox/shared";

import { config } from "./config.js";
import { describeError } from "./utils/errors.js";

const { Pool } = pg;

/**
 * PostgreSQL 连接池。
 * Phase 0 只用于验证连接配置，不承载任何业务查询。
 */
export const pool = new Pool({
  host: config.database.host,
  port: config.database.port,
  database: config.database.name,
  user: config.database.user,
  password: config.database.password,
  max: 5,
  connectionTimeoutMillis: 3000,
  idleTimeoutMillis: 10000,
});

// 连接池内的错误必须自行捕获，否则会以 unhandled error 形式终止进程。
pool.on("error", (error) => {
  console.error("[api] PostgreSQL 连接池发生错误：", error.message);
});

/**
 * 探测数据库连通性。
 * 数据库不可用时返回 degraded，而不是抛出异常，
 * 保证 API 本身在数据库未就绪时依然可以启动并对外提供存活检查。
 */
export async function checkDatabase(): Promise<HealthCheck> {
  try {
    await pool.query("SELECT 1");
    return { state: "ok", message: "PostgreSQL 连接正常" };
  } catch (error) {
    return { state: "degraded", message: `PostgreSQL 不可用：${describeError(error)}` };
  }
}

export async function closeDatabase(): Promise<void> {
  await pool.end();
}
