import { createConnection } from "node:net";
import { setTimeout as delay } from "node:timers/promises";

export type Probe = "ready" | "absent" | "conflict";
export interface Service {
  name: string;
  port: number;
  url: string;
  identity: "analysis" | "api" | "web";
  timeoutMs: number;
}
export interface OwnedProcess {
  isAlive(): boolean;
  stop(): Promise<void>;
}
export interface ManagerIO {
  probe(service: Service): Promise<Probe>;
  start(service: Service): Promise<OwnedProcess>;
  now(): number;
  sleep(ms: number): Promise<void>;
  report(message: string): void;
}

export function validateHealth(service: Service, status: number, body: string): boolean {
  if (status !== 200) return false;
  if (service.identity === "web") return body.includes("InvestBox") && body.includes("<html");
  try {
    const health = JSON.parse(body);
    return health.status === "ok" && health.service === service.identity && health.version === "0.1.0";
  } catch { return false; }
}

async function portOpen(port: number, host: string): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = createConnection({ port, host });
    const finish = (open: boolean) => { socket.destroy(); resolve(open); };
    socket.once("connect", () => finish(true));
    socket.once("error", (error: NodeJS.ErrnoException) => finish(error.code !== "ECONNREFUSED"));
    socket.setTimeout(800, () => finish(true)); // Unknown occupancy must never be treated as free.
  });
}

export type HealthReason = "healthy" | "timeout" | "unreachable" | "http_error" | "identity_mismatch";
export interface HealthProbe {
  state: Probe | "unresponsive";
  reason: HealthReason;
  elapsedMs: number;
  status?: number;
}

export async function probeServiceHealth(service: Service): Promise<HealthProbe> {
  const start = Date.now();
  const result = (state: HealthProbe["state"], reason: HealthReason, status?: number): HealthProbe =>
    ({ state, reason, elapsedMs: Date.now() - start, ...(status === undefined ? {} : { status }) });
  try {
    const response = await fetch(service.url, { signal: AbortSignal.timeout(2500), redirect: "error" });
    const body = await response.text();
    if (response.status !== 200) return result("unresponsive", "http_error", response.status);
    return validateHealth(service, response.status, body)
      ? result("ready", "healthy", response.status) : result("conflict", "identity_mismatch", response.status);
  } catch (error) {
    const occupied = await Promise.all([portOpen(service.port, "127.0.0.1"), portOpen(service.port, "::1")]);
    const reason = error instanceof Error && error.name === "TimeoutError" ? "timeout" : "unreachable";
    return result(occupied.some(Boolean) ? "unresponsive" : "absent", reason);
  }
}

// Startup remains strict: an occupied but unresponsive port is never considered free or reusable.
export async function probeService(service: Service): Promise<Probe> {
  const result = await probeServiceHealth(service);
  return result.state === "unresponsive" ? "conflict" : result.state;
}

export interface RuntimeHealthIO {
  probe(service: Service): Promise<HealthProbe>;
  alive(identity: string): boolean | undefined; // undefined means an external service, never owned.
  now(): number;
  report(message: string): void;
}

export class RuntimeHealthMonitor {
  private failures = new Map<string, { firstAt: number; count: number }>();
  // Independent of screening budgets: tolerate one long request, but never wait indefinitely.
  constructor(private services: Service[], private io: RuntimeHealthIO,
    private recoveryMs = 150000, private maxFailures = 12) {}

  reset(): void { this.failures.clear(); }

  async check(): Promise<boolean> {
    const fatal = await Promise.all(this.services.map(async (service) => {
      const aliveBefore = this.io.alive(service.identity);
      const probe = aliveBefore === false ? undefined : await this.io.probe(service);
      const alive = this.io.alive(service.identity);
      const exited = aliveBefore === false || alive === false;
      const previous = this.failures.get(service.identity);
      if (!exited && probe?.state === "ready") {
        if (previous) this.io.report(JSON.stringify({ event: "health_recovered", service: service.identity,
          failures: previous.count, recoveryMs: this.io.now() - previous.firstAt, probeMs: probe.elapsedMs }));
        this.failures.delete(service.identity);
        return false;
      }
      const failure = { firstAt: previous?.firstAt ?? this.io.now(), count: (previous?.count ?? 0) + 1 };
      this.failures.set(service.identity, failure);
      const elapsedMs = this.io.now() - failure.firstAt;
      const reason = exited ? "process_exited" : probe?.reason;
      const permanent = exited || probe?.state === "conflict" || elapsedMs >= this.recoveryMs || failure.count >= this.maxFailures;
      this.io.report(JSON.stringify({ event: permanent ? "health_fatal" : "health_retry", service: service.identity,
        reason, state: probe?.state, alive, probeMs: probe?.elapsedMs, status: probe?.status,
        failures: failure.count, elapsedMs, recoveryMs: this.recoveryMs, maxFailures: this.maxFailures }));
      return permanent;
    }));
    return fatal.some(Boolean);
  }
}

export class ServiceManager {
  private owned = new Map<string, OwnedProcess>();
  private managed = new Set<string>();
  private maintenance?: Promise<void>;
  private stopping = false;
  private starting?: Promise<void>;
  constructor(private services: Service[], private io: ManagerIO) {}

  start(): Promise<void> {
    this.starting ??= this.startAll();
    return this.starting;
  }

  private async startAll(): Promise<void> {
    try {
      for (const service of this.services) {
        if (this.stopping) throw new Error("启动已取消");
        const initial = await this.io.probe(service);
        if (initial === "conflict") throw new Error(`${service.name} 端口 ${service.port} 已占用或健康状态异常；不会停止该进程。`);
        if (initial === "ready") {
          this.io.report(`${service.name}：复用已有服务（关闭桌面时保留）`);
          continue;
        }
        if (this.stopping) throw new Error("启动已取消");
        this.io.report(`正在启动 ${service.name}…`);
        const child = await this.io.start(service);
        this.owned.set(service.identity, child);
        this.managed.add(service.identity);
        const deadline = this.io.now() + service.timeoutMs;
        let ready = false;
        while (!this.stopping && this.io.now() < deadline) {
          if (!child.isAlive()) throw new Error(`${service.name} 启动进程已退出，请查看本次日志。`);
          if (await this.io.probe(service) === "ready") { ready = true; break; }
          await this.io.sleep(300);
        }
        if (this.stopping) throw new Error("启动已取消");
        if (!ready) throw new Error(`${service.name} 启动超时（${service.timeoutMs / 1000} 秒），请查看本次日志。`);
        this.io.report(`${service.name}：已就绪（由桌面管理）`);
      }
    } catch (error) {
      await this.stopOwned();
      throw error;
    }
  }

  private async stopOwned(): Promise<void> {
    const children = [...this.owned.values()].reverse();
    this.owned.clear();
    await Promise.all(children.map((child) => child.stop()));
  }

  async stop(): Promise<void> {
    this.stopping = true;
    await this.starting?.catch(() => undefined);
    await this.maintenance?.catch(() => undefined);
    await this.stopOwned();
  }

  owns(identity: string): boolean { return this.managed.has(identity); }

  processAlive(identity: string): boolean | undefined { return this.owned.get(identity)?.isAlive(); }

  stopService(identity: string): Promise<void> {
    if (!this.managed.has(identity)) return Promise.reject(new Error("不能停止外部服务。"));
    const action = async () => {
      const child = this.owned.get(identity);
      if (child) { await child.stop(); this.owned.delete(identity); }
    };
    this.maintenance = (this.maintenance ?? Promise.resolve()).catch(() => undefined).then(action);
    return this.maintenance;
  }

  startService(identity: string): Promise<void> {
    if (!this.managed.has(identity)) return Promise.reject(new Error("不能替换外部服务。"));
    const action = async () => {
      const service = this.services.find((item) => item.identity === identity);
      if (!service || this.stopping || this.owned.has(identity)) throw new Error("服务状态不允许启动。");
      if (await this.io.probe(service) !== "absent") throw new Error("端口已被占用；未停止占用者。");
      const child = await this.io.start(service);
      this.owned.set(identity, child);
      const deadline = this.io.now() + service.timeoutMs;
      while (!this.stopping && this.io.now() < deadline) {
        if (!child.isAlive()) break;
        if (await this.io.probe(service) === "ready") return;
        await this.io.sleep(300);
      }
      await child.stop(); this.owned.delete(identity);
      throw new Error("Analysis 重新启动失败。");
    };
    this.maintenance = (this.maintenance ?? Promise.resolve()).catch(() => undefined).then(action);
    return this.maintenance;
  }
}

export const systemTiming = { now: Date.now, sleep: (ms: number) => delay(ms) };
