import type { Metadata } from "next";
import Link from "next/link";

import { DataStatusBadge } from "@/components/data-status-badge";
import { ScreeningBuilder } from "@/components/screening-builder";

import styles from "../page.module.css";

export const metadata: Metadata = {
  title: "条件选股 · InvestBox",
  description: "手动选择技术指标和条件，一键筛选股票；AI 自然语言理解作为辅助入口",
};

/**
 * 条件选股页 —— InvestBox 的核心产品页。
 *
 * ```text
 * 手动选择条件 → 确定性筛选 → 结果；自然语言解析为辅助入口。
 * ```
 *
 * 「解析」与「执行」仍是两个明确分开的步骤：解析成功不会自动跑筛选，
 * 必须由用户点击「确认并筛选」。
 *
 * 页面只做「条件 → 候选股票」这一件事：不含综合评分、排名、预测、买卖建议。
 */
export default function ScreeningPage() {
  return (
    <div className={styles.page}>
      <main className={styles.main}>
        <header className={styles.header}>
          <h1 className={styles.title}>条件选股</h1>
          <p className={styles.subtitle}>
            选择指标、设置条件，一键筛选股票。也可以用自然语言辅助填写条件，
            筛选结果始终由明确的规则计算。
          </p>
        </header>

        <DataStatusBadge inventoryOnly />

        <ScreeningBuilder />

        <footer className={styles.footer}>
          <Link className={styles.link} href="/">
            ← 返回首页
          </Link>
        </footer>
      </main>
    </div>
  );
}
