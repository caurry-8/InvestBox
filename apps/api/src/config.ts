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

/** 解析逗号分隔的 origin 列表。 */
function readOrigins(name: string, fallback: string): readonly string[] {
  const raw = process.env[name];
  const source = raw === undefined || raw.trim() === "" ? fallback : raw;
  return source
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

/**
 * 服务运行配置。
 * 所有配置项均有安全的默认值，缺少外部依赖时不写死任何密钥也能启动。
 */
export const config = {
  env: readString("NODE_ENV", "development"),
  port: readPort("API_PORT", 4000),
  /**
   * 允许跨域的前端地址（逗号分隔）。
   *
   * 默认同时允许 localhost 与 127.0.0.1：它们是**不同的 origin**，
   * 而两者都能打开本地开发服务器。只允许其一会让另一种写法下的
   * 所有接口调用被浏览器静默拦截，非常难排查。
   */
  corsOrigins: readOrigins(
    "API_CORS_ORIGIN",
    "http://localhost:3000,http://127.0.0.1:3000",
  ),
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
    /** 全市场筛选独立超时，不影响其他接口。 */
    runTimeoutMs: readPositiveInt("ANALYSIS_RUN_TIMEOUT_MS", 15000),
    /**
     * `/screening/parse` 单独使用的超时（毫秒）。
     *
     * 为什么必须比 `timeoutMs` 长：llm 模式下这个接口要等一次真实模型调用，
     * 而 `LLM_TIMEOUT` 默认就是 30 秒。用统一的 5 秒会让所有 LLM 解析
     * 都在代理层被掐断，前端只能看到一个笼统的「服务不可用」——
     * 明明后端还没超时，却像是挂了。
     *
     * 默认 45 秒 = LLM_TIMEOUT(30s) + 余量，可通过环境变量调整。
     */
    parseTimeoutMs: readPositiveInt("ANALYSIS_PARSE_TIMEOUT_MS", 45000),
  },
} as const;
