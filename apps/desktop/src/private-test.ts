import { existsSync, lstatSync, readFileSync } from "node:fs";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";

// Diagnostic wait budget only; does not claim the full-history performance target is met.
export function desktopScreeningTimeout(privateBuild: boolean): string {
  return privateBuild ? "120000" : "15000";
}

function inside(parent: string, child: string): boolean {
  const rel = relative(resolve(parent), resolve(child));
  return rel === "" || (!rel.startsWith("..") && !isAbsolute(rel));
}

function noLinks(path: string): void {
  for (let current = resolve(path); ; current = dirname(current)) {
    if (existsSync(current) && lstatSync(current).isSymbolicLink()) throw new Error("测试目录不能使用链接或目录联接。");
    if (current === dirname(current)) break;
  }
}

export function privateTestDirectory(executable: string, buildId: string, normalUserDir: string): string {
  if (!/^[a-zA-Z0-9-]{1,80}$/.test(buildId)) throw new Error("测试构建标识不合法。");
  const directory = resolve(dirname(executable), "..", `InvestBox-TestData-${buildId}`);
  if (inside(normalUserDir, directory) || inside(directory, normalUserDir)) throw new Error("请将测试程序解压到日常 InvestBox 数据目录之外。");
  noLinks(directory);
  return directory;
}

export function assertPrivateDatabase(user: string, database: string): void {
  if (!inside(user, database) || resolve(user) === resolve(database)) throw new Error("离线测试版只允许使用独立测试目录内的数据。");
  noLinks(database);
}

export function checkPrivateSettings(user: string): void {
  noLinks(user);
  const file = join(user, "settings.json");
  noLinks(file);
  if (!existsSync(file)) return;
  const value = JSON.parse(readFileSync(file, "utf8"));
  if (typeof value.databasePath !== "string") throw new Error("测试数据设置异常，未读取外部数据库。");
  assertPrivateDatabase(user, value.databasePath);
}
