"use client";

/**
 * 数据底座状态徽标（Phase Real Data V1）。
 *
 * 显示在首页 / /screening 顶部：
 *
 * - A 股股票池：XXXX 只
 * - 数据日期：YYYY-MM-DD（最新交易日）
 * - 同步时间：YYYY-MM-DD HH:mm
 * - 状态：已更新 / 数据源异常 / 尚未同步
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

import styles from "./data-status-badge.module.css";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:4000";

type LoadState =
  | { kind: "loading" }
  | { kind: "ready"; report: DataStatusReport }
  | { kind: "error"; message: string };

export function DataStatusBadge() {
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
    return () => {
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
  const statusLabel = pickStatusLabel(report);

  return (
    <div
      className={`${styles.badge} ${statusLabel.toneClass}`}
      data-testid="data-status"
    >
      <span className={styles.label}>数据底座</span>
      <span className={styles.row}>
        A 股股票池：
        <span className={styles.value}>{report.stock_count.toLocaleString()}</span> 只
      </span>
      <span className={styles.row}>
        数据日期：
        <span className={styles.value}>{report.latest_trade_date ?? "尚未同步"}</span>
      </span>
      <span className={styles.row}>
        同步时间：
        <span className={styles.value}>{formatLastSynced(report)}</span>
      </span>
      <span className={styles.row}>
        状态：
        <span className={styles.value}>{statusLabel.text}</span>
      </span>
    </div>
  );
}

interface StatusBadge {
  text: string;
  toneClass: string;
}

/**
 * 把后端的多类同步状态聚合成一个对用户友好的整体状态。
 *
 * 优先级（从最差到最好）：
 *   1. 任何一类 failed  → 「数据源异常」
 *   2. 还没有任何 sync_state 行（数据库全新） → 「等待数据源」
 *   3. 全部 pending → 「等待数据源」
 *   4. 否则 → 「已更新」
 */
function pickStatusLabel(report: DataStatusReport): StatusBadge {
  if (report.sync_states.some((s) => s.sync_status === "failed")) {
    return { text: "数据源异常", toneClass: styles.badgeError! };
  }
  if (
    report.sync_states.length === 0 ||
    report.sync_states.every((s) => s.sync_status === "pending")
  ) {
    return { text: "等待数据源", toneClass: styles.badgePending! };
  }
  return { text: "已更新", toneClass: styles.badgeReady! };
}

function formatLastSynced(report: DataStatusReport): string {
  const latest = report.sync_states
    .map((s) => s.last_synced_at)
    .filter((t): t is string => !!t)
    .sort()
    .at(-1);
  if (!latest) return "尚未同步";
  // 把 "YYYY-MM-DDTHH:MM:SS" 截成 "YYYY-MM-DD HH:MM"
  const datePart = latest.slice(0, 10);
  const timePart = latest.slice(11, 16);
  return `${datePart} ${timePart}`;
}