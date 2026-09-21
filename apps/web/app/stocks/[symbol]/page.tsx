import type { Metadata } from "next";
import Link from "next/link";

import { PHASE } from "@investbox/shared";

import { StockResearch } from "@/components/stock-research";

import styles from "../../page.module.css";

export const metadata: Metadata = {
  title: "单股研究 · InvestBox",
  description: "查看单只股票已有的行情、技术指标、财务与估值数据",
};

/**
 * 单股研究页。
 *
 * ```text
 * 股票搜索 → 点击某只股票 → /stocks/{symbol}
 * ```
 *
 * 只呈现**已经有**的数据：不评分、不排名、不预测、不给买卖建议。
 * 某个数据域拿不到数据时，页面会明确标注「数据不可用」，
 * 对应的数值显示为「暂无数据」—— 不会用 0 顶替，也不会整页打不开。
 */
export default async function StockResearchPage({
  params,
}: {
  params: Promise<{ symbol: string }>;
}) {
  const { symbol } = await params;

  return (
    <div className={styles.page}>
      <main className={styles.main}>
        <header className={styles.header}>
          <span className={styles.badge}>{PHASE}</span>
          <h1 className={styles.title}>单股研究</h1>
          <p className={styles.subtitle}>
            这只股票当前已有的行情、技术指标、财务与估值数据。
          </p>
        </header>

        <StockResearch symbol={symbol} />

        <footer className={styles.footer}>
          <Link className={styles.link} href="/">
            ← 返回股票搜索
          </Link>
        </footer>
      </main>
    </div>
  );
}
