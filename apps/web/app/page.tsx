import { APP_NAME } from "@investbox/shared";
import Link from "next/link";

import { DataStatusBadge } from "@/components/data-status-badge";
import { StockSearch } from "@/components/stock-search";
import { SCREENING_SCOPE_LABEL } from "@/lib/screening-scope";

import styles from "./page.module.css";

/**
 * 首页。
 *
 * 核心入口是**智能选股**：打开 InvestBox 第一眼就应该知道
 * 「我可以直接告诉它，我想找什么样的股票」。
 * 股票搜索与单股研究是并列的补充入口。
 *
 * V1 收尾时删掉了两块**面向开发者的内容**：一是阶段徽标，二是
 * 「服务」列表 —— 后者把 `http://localhost:4000/health` 这类内网地址
 * 直接摆在了用户面前。用户需要知道的是「这个工具能干什么」和
 * 「现在这份数据是什么」，不是这套系统由几个进程组成。
 *
 * 范围口径统一走 `SCREENING_SCOPE_LABEL`（当前是沪深两市，不含北交所），
 * 不在页面里另写一遍，避免以后再漂移。
 */
export default function Home() {
  return (
    <div className={styles.page}>
      <main className={styles.main}>
        <header className={styles.header}>
          <h1 className={styles.title}>{APP_NAME}</h1>
          <p className={styles.subtitle}>
            {SCREENING_SCOPE_LABEL} 智能选股工具 · 用一句话描述你想找什么样的股票
          </p>
        </header>

        <DataStatusBadge />

        <nav className={styles.hero}>
          <h2 className={styles.heroTitle}>你想找什么样的股票？</h2>
          <p className={styles.heroLead}>
            例如「涨幅大于 3%，且 MA20 高于 MA60」。AI 只负责把这句翻译成明确的筛选条件，
            你确认之后才由确定性引擎逐一计算 —— 模型不参与判断哪只股票入选。
          </p>
          <Link className={styles.heroCta} href="/screening">
            开始智能选股 →
          </Link>
        </nav>

        <section className={styles.section}>
          <h2 className={styles.sectionTitle}>股票搜索</h2>
          <StockSearch />
        </section>

        <footer className={styles.footer}>
          <p>筛选只回答「是否满足你明确给出的条件」，不做评分、排名、预测或买卖建议。</p>
          <p data-testid="home-data-scope">
            当前筛选范围是{SCREENING_SCOPE_LABEL}，<strong>不含北交所</strong>。
            未连接真实数据源时使用随项目附带的本地样本数据（仅少量标的），
            <strong>只用于体验功能，不能作为投资依据</strong>。
          </p>
        </footer>
      </main>
    </div>
  );
}
