import type { Metadata } from "next";
import Link from "next/link";

import { PHASE } from "@investbox/shared";

import { ScreeningBuilder } from "@/components/screening-builder";

import styles from "../page.module.css";

export const metadata: Metadata = {
  title: "智能选股 · InvestBox",
  description: "基于确定性筛选引擎的选股原型（Phase 2A）",
};

/**
 * 筛选器原型页。
 *
 * 只做「条件 → 候选股票」这一件事：不含综合评分、买卖建议、K 线或财务详情页。
 */
export default function ScreeningPage() {
  return (
    <div className={styles.page}>
      <main className={styles.main}>
        <header className={styles.header}>
          <span className={styles.badge}>{PHASE}</span>
          <h1 className={styles.title}>智能选股</h1>
          <p className={styles.subtitle}>
            用结构化条件筛选 A 股：AI 负责理解你的想法，程序负责计算。
          </p>
        </header>

        <ScreeningBuilder />

        <footer className={styles.footer}>
          <Link className={styles.link} href="/">
            ← 返回股票搜索
          </Link>
        </footer>
      </main>
    </div>
  );
}
