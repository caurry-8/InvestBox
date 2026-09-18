import pg from "pg";

import type { HealthCheck } from "@investbox/shared";

import { config } from "./config.js";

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
 * 把未知异常转成可读信息。
 * 当 `localhost` 同时解析出 IPv4 / IPv6 时，Node 抛出的是 message 为空的
 * AggregateError，直接取 message 会得到空字符串，因此需要单独处理。
 */
function describeError(error: unknown): string {
  if (error instanceof AggregateError) {
    const details = error.errors.map(describeError).filter((item) => item.length > 0);
    return details.length > 0 ? details.join("; ") : "连接被拒绝";
  }

  if (error instanceof Error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code) {
      return error.message ? `${code}: ${error.message}` : code;
    }
    return error.message || error.name;
  }

  return String(error);
}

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
