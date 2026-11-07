import { BrowserWindow, ipcMain } from "electron";
import { existsSync, writeFileSync, renameSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { randomUUID } from "node:crypto";
import { CredentialVault } from "./credential-vault.js";
import type { UpdateStatus } from "./update-controller.js";

export type SetupStep = "welcome" | "preparing" | "token" | "checking" | "ready" | "error";
export interface SetupState { step: SetupStep; message: string; latest: string | null; completed: number; total: number; failed: boolean; tokenConfigured: boolean }

export function needsWelcome(user: string): boolean {
  return !existsSync(join(user, "settings.json")) && !existsSync(join(user, "update-data"));
}

export function familyUpdateMessage(status: UpdateStatus): string {
  if (status.simulation) return status.message;
  if (status.message.startsWith("历史行情")) return status.message;
  switch (status.phase) {
    case "checking": return "正在检查行情…";
    case "updating": return status.message.includes("正在验证") ? "正在验证行情…" : "正在更新行情…";
    case "switching": return "正在应用新行情…";
    case "success": return status.message;
    case "current": return status.message.includes("暂无") ? "暂无新的交易日行情。" : "本轮检查完成，本地数据可用。";
    case "partial": return status.message;
    case "rollback_failed": return "数据恢复未完成，请关闭后重试。已有数据已保留。";
    case "disabled": return "当前使用本地已有数据。";
    default:
      if (/请先配置/.test(status.message)) return "尚未配置行情 Token，将使用本地已有数据。";
      if (/Token|权限/.test(status.message)) return "Token 无效或当前无法访问行情服务。";
      if (/限频/.test(status.message)) return "行情服务请求较多，请稍后重试。";
      return "当前无法更新行情，将使用本地已有数据。";
  }
}

export class SetupFlow {
  state: SetupState;
  private pending?: { kind: "start" | "token" | "finish"; resolve(value: string): void };
  private testToken?: () => Promise<boolean>;
  private channels = ["status", "start", "save", "test", "offline", "finish", "retry"];
  constructor(private owner: BrowserWindow, root: string, private vault: CredentialVault, offline = false) {
    const url = pathToFileURL(join(root, "setup.html")).href;
    this.state = { step: "preparing", message: "正在准备…", latest: null, completed: 0, total: 0, failed: false, tokenConfigured: offline ? false : vault.configured() };
    const handle = (name: string, callback: (value: unknown) => unknown) => {
      ipcMain.handle(`investbox:setup-${name}`, (event, value) => {
        if (event.sender !== owner.webContents || event.senderFrame !== owner.webContents.mainFrame || event.senderFrame.url !== url) throw new Error("Untrusted setup request");
        return callback(value);
      });
    };
    handle("status", () => this.state);
    handle("start", () => { this.resolve("start", "start"); return true; });
    handle("save", (value) => {
      if (offline) return { ok: false, message: "离线测试版不保存 Token。" };
      if (this.state.step !== "token") return { ok: false, message: "请等待准备完成。" };
      try { if (value !== "" || !vault.configured()) vault.save(value); this.update({ tokenConfigured: true }); this.resolve("token", "saved"); return { ok: true, message: "Token 已保存。" }; }
      catch { return { ok: false, message: "Token 未保存，请检查输入后重试。" }; }
    });
    handle("offline", () => {
      if (this.state.step !== "token" || this.vault.configured()) return false;
      this.resolve("token", "offline");
      return true;
    });
    handle("test", async (value) => {
      if (offline) return { ok: false, message: "离线测试版不连接行情服务。" };
      if (this.state.step !== "token" || !this.testToken) return { ok: false, message: "请等待准备完成。" };
      try {
        if (typeof value === "string" && value) vault.save(value);
        const ok = await this.testToken(); this.update({ tokenConfigured: vault.configured() });
        return { ok, message: ok ? "Token 可用。" : "Token 无效或当前无法访问行情服务。" };
      } catch { return { ok: false, message: "Token 无效或当前无法访问行情服务。" }; }
    });
    handle("finish", () => { this.resolve("finish", "finish"); return true; });
    handle("retry", (value) => { this.resolve("finish", value === "change" ? "change" : "retry"); return true; });
    owner.once("closed", () => this.dispose());
  }
  private resolve(kind: string, value: string): void {
    if (this.pending?.kind === kind) { const pending = this.pending; this.pending = undefined; pending.resolve(value); }
  }
  private wait(kind: "start" | "token" | "finish"): Promise<string> {
    return new Promise((resolve) => { this.pending = { kind, resolve }; });
  }
  update(value: Partial<SetupState>): void {
    this.state = { ...this.state, ...value };
    if (!this.owner.isDestroyed()) this.owner.webContents.send("investbox:setup-status", this.state);
  }
  welcome(): Promise<string> {
    const result = this.wait("start"); this.update({ step: "welcome", message: "首次使用需要完成一次设置，之后每天打开软件即可自动检查行情。" }); return result;
  }
  token(test: () => Promise<boolean>): Promise<string> {
    this.testToken = test;
    const result = this.wait("token"); this.update({ step: "token", message: "请输入你的 Tushare Token，用于获取每日 A 股行情。" }); return result;
  }
  progress(status: UpdateStatus): void {
    this.update({ step: "checking", message: familyUpdateMessage(status), latest: status.latestDate, completed: status.completed, total: status.total });
  }
  finish(status: UpdateStatus): Promise<string> {
    const incomplete = status.phase === "failed" || status.phase === "partial";
    const result = this.wait("finish"); this.update({ step: "ready", message: incomplete ? familyUpdateMessage(status) : "InvestBox 已准备好，可以开始选股。", failed: incomplete, latest: status.latestDate }); return result;
  }
  dispose(): void { for (const name of this.channels) ipcMain.removeHandler(`investbox:setup-${name}`); }
}

export function markSetupComplete(user: string): void {
  const file = join(user, "setup-complete.json");
  if (existsSync(file)) return;
  const temporary = join(user, `setup-${randomUUID()}.tmp`);
  writeFileSync(temporary, JSON.stringify({ version: 1, complete: true }), { flag: "wx" });
  renameSync(temporary, file);
}
