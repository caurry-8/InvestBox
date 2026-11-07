import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { join } from "node:path";
import { createInterface } from "node:readline";
import type { OwnedProcess } from "./service-manager.js";

export interface LaunchSpec {
  executable: string;
  args: string[];
  cwd: string;
  log: string;
  env?: Record<string, string>;
  cleanEnv?: boolean;
  /** Memory-only child stdin; never put credentials in args, env, files or diagnostic messages. */
  stdinData?: string;
}

export function startWindowsJob(desktopRoot: string, spec: LaunchSpec): Promise<OwnedProcess> {
  if (process.platform !== "win32") throw new Error("本原型仅支持 Windows 10/11。");
  const supervisor = spawn("powershell.exe", ["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", join(desktopRoot, "native", "supervisor.ps1")], {
    windowsHide: true, stdio: "pipe", env: { ...(spec.cleanEnv ? {} : process.env), ...spec.env },
  });
  // Close stdin on owner exit. Only the supervisor owns the non-inheritable Job handle.
  supervisor.stdin.on("error", () => undefined);
  return supervise(supervisor, spec);
}

function supervise(child: ChildProcessWithoutNullStreams, spec: LaunchSpec): Promise<OwnedProcess> {
  let alive = true;
  let closed = false;
  const exited = new Promise<void>((resolve) => child.once("close", () => { alive = false; closed = true; resolve(); }));
  return new Promise((resolve, reject) => {
    let started = false;
    const timer = setTimeout(() => { child.stdin.end(); child.kill(); reject(new Error("Windows 进程管理器启动超时。")); }, 15000);
    const lines = createInterface({ input: child.stdout });
    child.stderr.resume(); // Never echo subprocess errors/env values into the UI.
    const fail = () => { clearTimeout(timer); if (!started) reject(new Error(`无法启动服务进程，请检查本次日志：${spec.log}`)); };
    child.once("error", fail);
    child.once("exit", () => { alive = false; fail(); });
    lines.on("line", (line) => {
      if (line !== "STARTED") return;
      started = true;
      clearTimeout(timer);
      resolve({
        isAlive: () => alive,
        stop: async () => {
          if (closed) return;
          child.stdin.end();
          const timeout = setTimeout(() => child.kill(), 5000);
          await exited;
          clearTimeout(timeout);
        },
      });
    });
    child.stdin.write(`${JSON.stringify(spec)}\n`);
  });
}
