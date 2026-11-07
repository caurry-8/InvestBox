import { coverageView } from "./update-coverage.js";
export type UpdatePhase = "checking" | "disabled" | "updating" | "switching" | "success" | "partial" | "current" | "failed" | "rollback_failed";
export interface UpdateStatus {
  phase: UpdatePhase;
  simulation: boolean;
  live?: boolean;
  latestDate: string | null;
  completed: number;
  total: number;
  message: string;
  busy: boolean;
}
export interface WorkerResult {
  database_path?: string;
  latest_trade_date?: string | null;
  state?: string;
  ticket?: string;
  remaining_dates?: number;
  coverage?: unknown;
}
export interface UpdateIO {
  simulation: boolean;
  live?: boolean;
  offline?: boolean;
  inspect(signal: AbortSignal): Promise<WorkerResult>;
  worker(operation: string, ticket: string | undefined, signal: AbortSignal, progress?: (value: { completed: number; total: number; state?: string; trade_date?: string; found_date?: string }) => void): Promise<WorkerResult>;
  pauseQueries(): Promise<() => Promise<void>>;
  stopAnalysis(): Promise<void>;
  startAnalysis(path: string): Promise<void>;
  changed(status: UpdateStatus): void;
}

const errors: Record<string, string> = {
  INVALID_PLAN: "更新进度清单缺失或校验失败，原数据已保留；请保留日志后联系维护者。",
  HISTORY_RESOURCE_INVALID: "历史数据资源缺失或校验失败，原数据已保留。",
  HISTORY_VALIDATION_FAILED: "历史数据合并验证未通过，原数据已保留。",
  TOKEN_NOT_CONFIGURED: "请先配置 Tushare Token（仅保存在当前 Windows 用户安全存储）。当前数据仍可使用。",
  CONFIG_NOT_FOUND: "请先配置行情凭据。当前数据仍可使用。",
  DPAPI_DECRYPT_FAILED: "无法读取当前用户的安全凭据，请重新配置。当前数据仍可使用。",
  CREDENTIAL_FORMAT_INVALID: "安全凭据格式不正确，请重新配置。当前数据仍可使用。",
  CREDENTIAL_READ_FAILED: "暂时无法访问安全凭据，请稍后重试。当前数据仍可使用。",
  AUTH_FAILED: "Tushare Token 无效，未切换数据库；请重新配置。",
  TLS_ERROR: "HTTPS 证书验证失败，已停止发送凭据和更新。",
  HTTPS_REDIRECT_BLOCKED: "数据源发生 HTTPS 重定向，已阻止更新。",
  SOURCE_UNAVAILABLE: "Tushare 服务暂不可用，未确认行情已更新。",
  INVALID_SOURCE_DATA: "行情字段或数值异常，未切换数据库。",
  INVALID_SOURCE_DATE: "行情日期不一致，未切换数据库。",
  DUPLICATE_SOURCE_KEYS: "行情存在重复主键，未切换数据库。",
  POSSIBLE_TRUNCATION: "行情达到接口单次行数上限，可能截断；未切换数据库。",
  INSUFFICIENT_BASELINE: "导入库缺少足够的股票池或历史覆盖基准，未执行更新。",
  INDICATOR_VALIDATION_FAILED: "候选库的 MA/MACD 验证未通过，原数据已保留。",
  WORKER_TIMEOUT: "更新程序超时，原数据库已保留；请重试。",
  NO_PERMISSION: "数据接口权限不足，未切换数据库。",
  RATE_LIMITED: "接口限频，请稍后重试；未确认数据已更新。",
  NETWORK_TIMEOUT: "网络不可用或请求超时，可继续使用原有数据；数据可能过期。",
  NOT_PUBLISHED: "数据源尚未发布完整行情，未确认已是最新。",
  INCOMPLETE_COVERAGE: "股票覆盖或必要字段不完整，未切换数据库。",
  INCOMPLETE_UNIVERSE: "股票列表不完整，无法确认更新覆盖范围。",
  INCOMPLETE_CALENDAR: "交易日历不完整，无法确认最新应有交易日。",
  DISK_FULL: "磁盘剩余空间不足，原数据库已保留。",
  UPDATE_BUSY: "另一次更新或切换尚未完成，请关闭并重新打开后恢复。",
  VERSION_CHANGED: "数据库版本校验失败，已停止切换。",
  CORRUPT_DATABASE: "SQLite 完整性检查失败，未切换数据库；请保留文件并检查独立备份。",
  DATABASE_NOT_READY: "数据库 schema 或回填状态不符合要求，未执行迁移或更新。",
  DATABASE_BUSY: "数据库被占用，无法完成安全检查；原版本仍保留。",
  FILE_PERMISSION: "文件权限或 Windows 文件占用阻止更新，原版本仍保留。",
  QUERIES_BUSY: "仍有筛选请求未结束，本轮取消切换，请稍后重试。",
  WINDOW_TOO_LARGE: "增量窗口超过本轮安全上限，未切换数据库。",
};

export class UpdateController {
  status: UpdateStatus;
  private pending?: Promise<void>;
  private abort = new AbortController();
  private closed = false;
  constructor(private io: UpdateIO) {
    this.status = { phase: "checking", simulation: io.simulation, live: io.live, latestDate: null,
      completed: 0, total: 0, message: "正在检查本地数据…", busy: false };
  }
  private publish(value: Partial<UpdateStatus>): void {
    this.status = { ...this.status, ...value };
    this.io.changed(this.status);
  }
  check(): Promise<void> {
    return this.begin("prepare");
  }
  upgradeHistory(): Promise<void> {
    return this.begin("prepare-history");
  }
  private begin(operation: "prepare" | "prepare-history"): Promise<void> {
    if (this.closed || this.status.phase === "rollback_failed") return Promise.resolve();
    if (this.pending) return this.pending;
    this.pending = this.run(operation).finally(() => { this.pending = undefined; });
    return this.pending;
  }
  private async run(operation: "prepare" | "prepare-history"): Promise<void> {
    const history = operation === "prepare-history";
    this.publish({ phase: "checking", busy: true, completed: 0, total: 0, message: "正在检查本地数据…" });
    let ticket: string | undefined;
    let previous: WorkerResult | undefined;
    let resume: (() => Promise<void>) | undefined;
    let healthy = true;
    let stopped = false;
    try {
      previous = await this.io.inspect(this.abort.signal);
      this.publish({ latestDate: previous.latest_trade_date ?? null });
      if (this.io.offline && !history) {
        this.publish({ phase: "disabled", message: "离线测试版：仅使用本地历史行情，不读取 Token、不连接 Tushare、不执行行情更新。" });
        return;
      }
      if (!this.io.simulation && !this.io.live) {
        this.publish({ phase: "disabled", message: "当前复用外部开发服务，仅可读取已有数据，无法确认是否最新；自动更新需要由桌面程序独立管理 Analysis。" });
        return;
      }
      const prepared = await this.io.worker(operation, undefined, this.abort.signal, (value) => {
        if (history) {
          this.publish({ phase: "updating", completed: value.completed, total: value.total,
            message: value.state === "history_merging" ? "正在准备历史行情，当前查询仍使用旧数据…" : "正在验证历史行情，已有数据不会被覆盖…" });
          return;
        }
        const message = value.state === "validating" ? "正在验证数据完整性及 MA/MACD…" : value.found_date ? `发现 ${value.found_date} 行情，已写入候选库，尚未切换。` : `正在检查 ${value.trade_date || "新日期"}，当前查询仍使用旧库。`;
        this.publish({ phase: "updating", completed: value.completed, total: value.total, message: this.io.live ? message : "仅模拟：正在更新独立候选库，当前查询仍使用旧库。" });
      });
      if (prepared.state === "current" || prepared.state === "no_new_data") {
        if (history) {
          this.publish({ phase: "current", message: "历史行情升级已完成，无需重复合并；已有覆盖告警仍保留。" });
          return;
        }
        this.publish({ phase: prepared.remaining_dates ? "partial" : "current", message: this.io.live ? (prepared.state === "current" ? "已校验日期的日线更新已应用；本地数据可用。" : `暂无新的交易日行情，当前数据截至 ${previous.latest_trade_date}。可能为非交易日或行情尚未发布。`) + (prepared.remaining_dates ? ` 仍有 ${prepared.remaining_dates} 个日期待核实，可再次检查继续；不代表全市场已更新。` : "") + " 股票池沿用导入库；估值等其他数据不在此次更新范围。" : "仅模拟：日线及每日指标覆盖校验通过，无需增量更新；不代表真实接口验收。" });
        return;
      }
      if (prepared.state !== "prepared" || !prepared.ticket || !prepared.database_path || !previous.database_path) throw new Error("INVALID_WORKER_RESPONSE");
      const coverage = coverageView(prepared.coverage);
      const partial = !!prepared.remaining_dates || (!!this.io.live && !coverage.complete);
      ticket = prepared.ticket;
      if (this.closed) throw new Error("CANCELLED");
      this.publish({ phase: "switching", message: `${this.io.live ? "" : "仅模拟："}正在等待筛选结束并切换已验证数据库…` });
      resume = await this.io.pauseQueries();
      healthy = false;
      await this.io.stopAnalysis();
      stopped = true;
      const activated = await this.io.worker("activate", ticket, this.abort.signal);
      if (activated.database_path !== prepared.database_path || this.closed) throw new Error("INVALID_WORKER_RESPONSE");
      await this.io.startAnalysis(prepared.database_path);
      await this.io.worker("commit", ticket, this.abort.signal);
      healthy = true;
      await resume(); resume = undefined;
      this.publish({ phase: !history && partial ? "partial" : "success", latestDate: prepared.latest_trade_date ?? null,
        message: history ? "历史行情合并、原有记录一致性验证及服务检查通过。已有覆盖告警仍保留，不代表历史数据完整无缺。" : partial ? `请求成功；数据通过结构和安全校验，已写入并应用。${coverage.text} 仍有 ${prepared.remaining_dates ?? "未知数量的"} 个日期、市场覆盖或记录差异待核实，不能确认全部更新成功。` : this.io.live ? `请求成功；数据已写入并应用。${coverage.text} 股票池、估值等其他数据沿用导入库。` : "仅模拟：增量更新、覆盖校验、切换和 Analysis 健康检查通过。真实更新仍禁用；估值、财务和缓存指标刷新未在本阶段验收。" });
    } catch (error) {
      if (ticket && !this.closed) {
        try {
          if (stopped) {
            if (healthy && resume) resume = await this.io.pauseQueries();
            await this.io.stopAnalysis();
          }
          const rolledBack = await this.io.worker("rollback", ticket, this.abort.signal);
          if (!previous?.database_path || rolledBack.database_path !== previous.database_path) throw new Error("INVALID_ROLLBACK");
          if (stopped) {
            await this.io.startAnalysis(previous.database_path);
            resume ??= await this.io.pauseQueries();
          }
          healthy = true;
          if (resume) { await resume(); resume = undefined; }
        } catch {
          healthy = false;
          this.publish({ phase: "rollback_failed", message: "自动回退未能完成。旧数据库仍保留，请关闭并重新打开；恢复确认前暂停筛选。" });
          return;
        }
      }
      const code = error instanceof Error ? error.message : "UPDATE_FAILED";
      this.publish({ phase: "failed", message: (errors[code] ?? "更新未完成，原数据库已保留；请重试或查看日志。") + (ticket ? " 已回退到原数据版本。" : "") });
    } finally {
      if (healthy && resume) {
        try { await resume(); }
        catch { this.publish({ phase: "rollback_failed", message: "查询恢复未通过，请关闭并重新打开；旧数据版本仍保留。" }); }
      }
      this.publish({ busy: false });
    }
  }
  async close(): Promise<void> {
    this.closed = true;
    this.abort.abort();
    await this.pending;
  }
}
