import { existsSync, readFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";
import { startWindowsJob, type LaunchSpec } from "./windows-process.js";
import type { WorkerResult } from "./update-controller.js";

export async function runUpdateWorker(nativeRoot: string, spec: LaunchSpec, signal: AbortSignal, progress?: (value: { completed: number; total: number }) => void): Promise<WorkerResult> {
  if (signal.aborted) throw new Error("CANCELLED");
  const process = await startWindowsJob(nativeRoot, spec);
  const cancel = () => { void process.stop(); };
  signal.addEventListener("abort", cancel, { once: true });
  let seen = 0;
  let result: WorkerResult | undefined;
  let failure: string | undefined;
  const deadline = Date.now() + 180000;
  const read = () => {
    if (!existsSync(spec.log)) return;
    const buffer = readFileSync(spec.log);
    if (buffer.length > 1024 * 1024) throw new Error("INVALID_WORKER_RESPONSE");
    const lines = buffer.toString("utf8").split("\n");
    // Ignore an incomplete trailing line while the writer is alive.
    for (; seen < lines.length - 1; seen++) {
      try {
        const value = JSON.parse(lines[seen].replace(/^\uFEFF/, ""));
        if (typeof value.error === "string") failure = value.error;
        if (value.result && typeof value.result === "object") result = value.result;
        if (Number.isInteger(value.completed) && Number.isInteger(value.total)) progress?.(value);
      } catch { /* Non-JSON library warnings are never sent to the renderer. */ }
    }
  };
  try {
    while (process.isAlive() && !signal.aborted && Date.now() < deadline) {
      read();
      await delay(100);
    }
    read();
    if (signal.aborted) throw new Error("CANCELLED");
    if (process.isAlive()) throw new Error("WORKER_TIMEOUT");
    if (failure) throw new Error(failure);
    if (!result) throw new Error("INVALID_WORKER_RESPONSE");
    return result;
  } finally {
    signal.removeEventListener("abort", cancel);
    await process.stop();
  }
}
