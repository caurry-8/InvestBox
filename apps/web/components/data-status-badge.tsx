"use client";

/**
 * 数据底座状态徽标（Phase Real Data V1）。
 *
 * 显示在首页 / /screening 顶部：
 *
 * - 筛选范围：沪深 A 股（SSE + SZSE）XXXX 只
 * - 库内标的：YYYYY 只（含北交所 ZZZ 只，不计入筛选）
 * - 数据日期：YYYY-MM-DD（最新交易日）
 * - 最近成功同步：YYYY-MM-DD HH:MM（**已按用户本地时区换算**）
 * - 状态：已更新 / 已更新（部分数据源异常）/ 数据底座未就绪 / 等待数据源
 *
 * 两条口径上的硬约束：
 *
 * 1. **股票池只数不能用 `/data/status` 的 `stock_count`**。那是数据库里的
 *    标的**总数**（5568 只，含 346 只北交所），而当前筛选范围是沪深两市的
 *    5222 只。展示口径见 `lib/screening-scope.ts`。
 * 2. **状态由真实 data status 判定**，见 `lib/data-status.ts` 的
 *    `pickDataStatusLabel` —— 已就绪时不会因为一条历史 `failed` 记录就报异常，
 *    也不会因为**当前能力不依赖**的数据源（`financial`）失败把整块行情标成异常。
 *
 * 关于「同步时间」：显示的是 `last_successful_sync_at`（**真正成功**的那次），
 * 不是 `last_synced_at`（失败也写）—— 后者会让一次失败的尝试看起来像刚同步过。
 * 库里的时间戳是 UTC，展示前必须按本地时区换算（见 `formatUtcToLocal`）。
 *
 * 设计原则：
 * - **不阻塞渲染**。首屏即使还在请求中也直接展示骨架卡片，
 *   避免把"还在拿数据"误显示成"还没有数据"。
 * - **失败可读**。后端返回 5xx 时给出明确提示，
 *   而不是吃掉错误假装「一切正常」。
 * - **不引入新的请求库**。直接用全局 `fetch`，与现有组件保持一致。
 */

import type { DataStatusReport } from "@investbox/shared";
import { useEffect, useState } from "react";

import {
  describeScope,
  formatLastSuccessfulSync,
  pickDataStatusLabel,
  type DataStatusTone,
} from "@/lib/data-status";

import styles from "./data-status-badge.module.css";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:4000";

type LoadState =
  | { kind: "loading" }
  | { kind: "ready"; report: DataStatusReport }
  | { kind: "error"; message: string };

const TONE_CLASSES: Record<DataStatusTone, string> = {
  ready: styles.badgeReady!,
  pending: styles.badgePending!,
  error: styles.badgeError!,
};

/** inventoryOnly 用于可选板块的筛选页，避免把默认沪深范围误写成实际执行范围。 */
export function DataStatusBadge({ inventoryOnly = false }: { inventoryOnly?: boolean }) {
  const [state, setState] = useState<LoadState>({ kind: "loading" });

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    async function load() {
      try {
        const response = await fetch(`${API_BASE_URL}/data/status`, {
          signal: controller.signal,
        });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        const report = (await response.json()) as DataStatusReport;
        if (!cancelled) {
          setState({ kind: "ready", report });
        }
      } catch (error) {
        if (cancelled) return;
        if (error instanceof DOMException && error.name === "AbortError") return;
        const message =
          error instanceof Error ? error.message : "无法获取数据底座状态";
        setState({ kind: "error", message });
      }
    }

    void load();
    const refresh = setInterval(() => { void load(); }, 30000);
    return () => {
      clearInterval(refresh);
      cancelled = true;
      controller.abort();
    };
  }, []);

  if (state.kind === "loading") {
    return (
      <div className={styles.badge} data-testid="data-status-loading">
        <span className={styles.label}>数据底座</span>
        <span className={styles.value}>加载中…</span>
      </div>
    );
  }

  if (state.kind === "error") {
    return (
      <div
        className={`${styles.badge} ${styles.badgeError}`}
        data-testid="data-status-error"
      >
        <span className={styles.label}>数据底座</span>
        <span className={styles.value}>状态获取失败：{state.message}</span>
      </div>
    );
  }

  const { report } = state;
  const status = pickDataStatusLabel(report);
  const scope = describeScope(report);

  return (
    <div
      className={`${styles.badge} ${TONE_CLASSES[status.tone]}`}
      data-testid="data-status"
    >
      <span className={styles.label}>数据底座</span>
      <span className={styles.row} data-testid="data-status-scope">
        {inventoryOnly ? "本地数据：" : "筛选范围："}
        <span className={styles.value}>
          {inventoryOnly ? "沪深及北交所" : `${scope.label}（${scope.exchanges}）`}
        </span>
        <span className={styles.value}>{inventoryOnly ? report.stock_count.toLocaleString() : scope.stockCount}</span> 只
      </span>
      <span className={styles.row}>
        数据日期：
        <span className={styles.value}>{report.latest_trade_date ?? "尚未同步"}</span>
      </span>
      <span className={styles.row}>
        最近成功日线更新：
        <span className={styles.value} data-testid="data-status-last-successful">
          {formatLastSuccessfulSync(report, { dataType: "daily_quote" })}
        </span>
      </span>
      <span className={styles.row}>
        状态：
        <span className={styles.value} data-testid="data-status-label">
          {status.text}
        </span>
      </span>
      {!inventoryOnly && scope.excludedCount ? (
        <span className={styles.row}>
          库内标的：
          <span className={styles.value}>{report.stock_count.toLocaleString()}</span> 只（含北交所{" "}
          {scope.excludedCount} 只，不计入筛选）
        </span>
      ) : null}
      {status.issues.length > 0 ? (
        <span className={styles.row} data-testid="data-status-issues">
          说明：
          <span className={styles.value}>{status.issues.join("；")}</span>
        </span>
      ) : null}
    </div>
  );
}
