import type { Metadata } from "next";
import Link from "next/link";

import { DataStatusBadge } from "@/components/data-status-badge";
import { ScreeningBuilder } from "@/components/screening-builder";

import styles from "../page.module.css";

export const metadata: Metadata = {
  title: "智能选股 · InvestBox",
  description: "用一句话描述你想找什么样的股票：AI 只负责理解，你确认后由确定性引擎执行筛选",
};

/**
 * 智能选股页 —— InvestBox 的核心产品页。
 *
 * ```text
 * 自然语言 → 解析 → 展示 AI 理解的条件 → 用户确认 → 确定性筛选 → 结果 → 改条件再筛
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
          <h1 className={styles.title}>智能选股</h1>
          <p className={styles.subtitle}>
            用一句话描述你想找什么样的股票。AI 只负责把话翻译成明确的筛选条件，
            你确认之后才开始计算 —— 哪只股票入选由固定规则算出，不是模型说了算。
          </p>
        </header>

        <DataStatusBadge />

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
