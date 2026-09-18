import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { config as loadEnv } from "dotenv";

/**
 * 本服务的根目录（apps/api）。
 * 开发时 __dirname 为 src/，构建后为 dist/，上一级都是服务根目录。
 */
const serviceRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");

loadEnv({ path: resolve(serviceRoot, ".env") });

/** 服务标识，与 @investbox/shared 中的 ServiceName 保持一致。 */
export const SERVICE_NAME = "api" as const;

/** 服务版本。 */
export const SERVICE_VERSION = "0.1.0";

function readString(name: string, fallback: string): string {
  const raw = process.env[name];
  return raw === undefined || raw.trim() === "" ? fallback : raw.trim();
}

function readPort(name: string, fallback: number): number {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === "") return fallback;

  const parsed = Number(raw);
  if (!Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
    throw new Error(`环境变量 ${name} 必须是 1-65535 之间的整数，当前值：${raw}`);
  }
  return parsed;
}

function readPositiveInt(name: string, fallback: number): number {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === "") return fallback;

  const parsed = Number(raw);
  if (!Number.isInteger(parsed) || parsed <= 0) {
    throw new Error(`环境变量 ${name} 必须是正整数，当前值：${raw}`);
  }
  return parsed;
}

/**
 * 服务运行配置。
 * 所有配置项均有安全的默认值，缺少外部依赖时不写死任何密钥也能启动。
 */
export const config = {
  env: readString("NODE_ENV", "development"),
  port: readPort("API_PORT", 4000),
  corsOrigin: readString("API_CORS_ORIGIN", "http://localhost:3000"),
  database: {
    host: readString("POSTGRES_HOST", "localhost"),
    port: readPort("POSTGRES_PORT", 5432),
    name: readString("POSTGRES_DB", "investbox"),
    user: readString("POSTGRES_USER", "investbox"),
    password: readString("POSTGRES_PASSWORD", "change_me"),
  },
  analysis: {
    //: Python 分析服务地址。股票数据与搜索都由它提供。
    baseUrl: readString("ANALYSIS_BASE_URL", "http://localhost:8000"),
    //: 转发请求超时（毫秒）
    timeoutMs: readPositiveInt("ANALYSIS_TIMEOUT_MS", 5000),
  },
} as const;
