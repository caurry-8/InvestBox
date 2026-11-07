import { BrowserWindow, ipcMain } from "electron";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { CredentialVault } from "./credential-vault.js";
import { UpdateController } from "./update-controller.js";
import { familyUpdateMessage } from "./setup-flow.js";

export class UpdateWindow {
  readonly window: BrowserWindow;
  constructor(desktopRoot: string, owner: BrowserWindow, private controller: UpdateController, private vault: CredentialVault, private testToken?: () => Promise<boolean>, private offline = false) {
    const url = pathToFileURL(join(desktopRoot, "updates.html")).href;
    this.window = new BrowserWindow({ width: 520, height: 730, minWidth: 440, minHeight: 600, show: false,
      title: "InvestBox · 数据更新", parent: owner, autoHideMenuBar: true,
      webPreferences: { preload: join(desktopRoot, "dist/update-preload.cjs"), nodeIntegration: false,
        contextIsolation: true, sandbox: true, webSecurity: true, spellcheck: false } });
    this.window.removeMenu();
    owner.once("closed", () => { if (!this.window.isDestroyed()) this.window.destroy(); });
    this.window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    this.window.webContents.on("will-navigate", (event, target) => { if (target !== url) event.preventDefault(); });
    this.window.webContents.on("will-redirect", (event) => event.preventDefault());
    this.window.on("close", (event) => { if (!owner.isDestroyed()) { event.preventDefault(); this.window.hide(); } });
    const handle = (channel: string, callback: (value: unknown) => unknown) => {
      ipcMain.handle(channel, (event, value) => {
        if (event.sender !== this.window.webContents || event.senderFrame !== this.window.webContents.mainFrame
          || event.senderFrame.url !== url) throw new Error("Untrusted update request");
        return callback(value);
      });
    };
    handle("investbox:update-status", () => this.snapshot());
    handle("investbox:update-check", () => { void controller.check(); return { accepted: true }; });
    handle("investbox:token-save", (token) => {
      if (offline) return { message: "离线测试版不保存 Token，也不连接行情服务。" };
      try { vault.save(token); if (controller.status.live) void controller.check(); return { message: "已保存到本 Windows 用户的安全存储，不回显 Token。" }; }
      catch { return { message: "未能安全保存，请检查 Token 格式与 Windows 用户级加密是否可用。" }; }
    });
    handle("investbox:token-clear", () => {
      if (offline) return { message: "离线测试版不操作 Token。" };
      try { vault.clear(); return { message: "已移除已保存的 Token。" }; }
      catch { return { message: "移除失败，请关闭其他实例后重试。" }; }
    });
    handle("investbox:token-test", async () => {
      if (offline) return { message: "离线测试版不连接行情服务。" };
      const ok = await this.testToken?.().catch(() => false);
      return { message: ok ? "Token 可用。" : "Token 无效或当前无法访问行情服务。" };
    });
    this.window.on("closed", () => {
      for (const name of ["update-status", "update-check", "token-save", "token-clear", "token-test"]) ipcMain.removeHandler(`investbox:${name}`);
    });
    void this.window.loadURL(url);
  }
  snapshot() {
    let configured = false;
    try { if (!this.offline) configured = this.vault.configured(); } catch { /* Status never exposes encrypted bytes. */ }
    return { status: this.controller.status, displayMessage: this.offline ? this.controller.status.message : familyUpdateMessage(this.controller.status), tokenConfigured: configured, offline: this.offline };
  }
  publish(): void {
    if (!this.window.isDestroyed()) this.window.webContents.send("investbox:update-status", this.snapshot());
  }
  show(): void { if (!this.window.isDestroyed()) { this.window.show(); this.window.focus(); } }
}
