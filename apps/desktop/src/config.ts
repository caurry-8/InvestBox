import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { parse } from "dotenv";

export const WEB_URL = "http://localhost:3000";
export const API_URL = "http://localhost:4000";
export const ANALYSIS_URL = "http://localhost:8000";

// Read only connection settings; never copy .env contents to logs or the renderer.
export function setting(root: string, files: string[], key: string, fallback: string): string {
  if (process.env[key]?.trim()) return process.env[key]!.trim();
  for (const file of files) {
    const path = join(root, file);
    if (!existsSync(path)) continue;
    const value = parse(readFileSync(path))[key];
    if (value !== undefined) return value.trim() || fallback;
  }
  return fallback;
}

export function sameLocalEndpoint(value: string, port: number): boolean {
  try {
    const url = new URL(value);
    return url.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)
      && url.port === String(port) && url.pathname === "/" && !url.search && !url.hash
      && !url.username && !url.password;
  } catch { return false; }
}

export function checkConnections(root: string): void {
  const webFiles = ["apps/web/.env.development.local", "apps/web/.env.local", "apps/web/.env.development", "apps/web/.env"];
  const apiFiles = ["apps/api/.env"];
  if (!sameLocalEndpoint(setting(root, webFiles, "NEXT_PUBLIC_API_BASE_URL", API_URL), 4000)
    || !sameLocalEndpoint(setting(root, apiFiles, "ANALYSIS_BASE_URL", ANALYSIS_URL), 8000)
    || setting(root, apiFiles, "API_PORT", "4000") !== "4000") {
    throw new Error("桌面原型要求现有本机 Web/API/Analysis 使用 3000/4000/8000 端口；连接配置不一致，已停止。");
  }
  const origins = setting(root, apiFiles, "API_CORS_ORIGIN", `${WEB_URL},http://127.0.0.1:3000`).split(",").map((s) => s.trim());
  if (!origins.includes(WEB_URL)) throw new Error("API 跨域配置未允许 http://localhost:3000，已停止。");
}

export function allowNavigation(value: string): boolean {
  try { return new URL(value).origin === WEB_URL; } catch { return false; }
}

/** 仅授权筛选主窗口写入代码；不授权读取剪贴板、子框架或其他页面。 */
export function allowClipboardWrite(permission: string, ownWindow: boolean, mainFrame: boolean, value: string): boolean {
  if (permission !== "clipboard-sanitized-write" || !ownWindow || !mainFrame) return false;
  try {
    const url = new URL(value);
    return url.origin === WEB_URL && url.pathname === "/screening" && !url.username && !url.password;
  } catch { return false; }
}
