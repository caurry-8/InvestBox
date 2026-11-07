import { cpSync, existsSync, mkdirSync, readFileSync, writeFileSync, renameSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { isAbsolute, join, relative, resolve } from "node:path";
import type { BrowserWindow } from "electron";

export function inside(parent: string, child: string): boolean {
  const rel = relative(resolve(parent), resolve(child));
  return rel === "" || (!rel.startsWith("..") && !isAbsolute(rel));
}

export function productionEnvironment(userDir: string, extra: Record<string, string> = {}): Record<string, string> {
  const env: Record<string, string> = {};
  for (const key of ["SystemRoot", "WINDIR", "ComSpec", "USERPROFILE", "USERNAME", "APPDATA", "LOCALAPPDATA", "ProgramData", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"]) {
    if (process.env[key]) env[key] = process.env[key]!;
  }
  const windows = env.SystemRoot || "C:\\Windows";
  env.PATH = `${windows}\\System32;${windows};${windows}\\System32\\WindowsPowerShell\\v1.0`;
  env.TEMP = env.TMP = join(userDir, "temp");
  env.NODE_ENV = "production";
  env.NEXT_TELEMETRY_DISABLED = "1";
  env.PYTHONDONTWRITEBYTECODE = "1";
  return { ...env, ...extra };
}

export async function selectDatabase(userDir: string, resources: string, owner: BrowserWindow): Promise<string | null> {
  const { dialog } = await import("electron");
  const file = join(userDir, "settings.json");
  if (existsSync(file)) {
    try {
      const data = JSON.parse(readFileSync(file, "utf8"));
      if (typeof data.databasePath === "string" && existsSync(data.databasePath) && !inside(join(resources, ".."), data.databasePath)) return data.databasePath;
    } catch { /* Invalid/missing settings must lead to explicit selection, never demo data. */ }
  }
  const answer = await dialog.showMessageBox(owner, {
    type: "info", title: "InvestBox · 选择数据文件", buttons: ["选择已有 SQLite 数据库", "退出"], cancelId: 1, defaultId: 0,
    message: "首次使用需要选择已有的 InvestBox SQLite 数据库。",
    detail: "原文件只读导入为独立用户副本，不迁移。配置 Token 后仅更新副本日线。需要已有股票池与历史行情；发行目录不含真实数据或 Token。",
  });
  if (answer.response !== 0) return null;
  const picked = await dialog.showOpenDialog(owner, { title: "导入 InvestBox 数据库备份（原文件只读，创建独立用户副本）", properties: ["openFile"], filters: [{ name: "SQLite", extensions: ["db", "sqlite", "sqlite3"] }] });
  const path = picked.filePaths[0];
  if (picked.canceled || !path) return null;
  if (inside(join(resources, ".."), path)) throw new Error("数据库必须保存在程序目录之外。");
  // Store the selected path only after the caller has validated the file.
  return path;
}

export function saveDatabaseSelection(userDir: string, path: string): void {
  const file = join(userDir, "settings.json");
  const previous = existsSync(file) ? JSON.parse(readFileSync(file, "utf8")) : {};
  if (!previous || typeof previous !== "object" || Array.isArray(previous)) throw new Error("用户配置格式异常，未覆盖。");
  if (previous.databasePath === path) return;
  const temporary = join(userDir, `settings-${randomUUID()}.tmp`);
  writeFileSync(temporary, JSON.stringify({ ...previous, databasePath: path }, null, 2), { flag: "wx" });
  renameSync(temporary, file);
}

export function prepareWeb(resources: string, userDir: string): string {
  const manifest = JSON.parse(readFileSync(join(resources, "runtime/build-info.json"), "utf8"));
  if (!/^[a-zA-Z0-9-]+$/.test(manifest.buildId)) throw new Error("发行版构建信息不合法。");
  const dest = join(userDir, "runtime", manifest.buildId, "web");
  if (!existsSync(join(dest, ".copy-complete"))) {
    if (existsSync(dest)) throw new Error("上次运行组件复制未完成；请保留日志并更换用户运行目录后重试。");
    mkdirSync(dest, { recursive: true });
    cpSync(join(resources, "runtime/web"), dest, { recursive: true, dereference: true, errorOnExist: true, force: false });
    writeFileSync(join(dest, ".copy-complete"), manifest.buildId);
  }
  return join(dest, "apps/web/server.js");
}
