import type { Market } from "@investbox/shared";
import { APP_NAME, ENABLED_MARKETS, MARKET_LABELS, PHASE } from "@investbox/shared";
import Link from "next/link";

import { StockSearch } from "@/components/stock-search";

import styles from "./page.module.css";

const ALL_MARKETS: readonly Market[] = ["CN", "HK", "US"];

const SERVICES = [
  {
    name: "Web 前端",
    stack: "Next.js",
    health: null,
  },
  {
    name: "API 服务",
    stack: "Node.js + Express",
    health: "http://localhost:4000/health",
  },
  {
    name: "分析服务",
    stack: "Python + FastAPI",
    health: "http://localhost:8000/health",
  },
] as const;

/**
 * 首页。
 *
 * 核心入口是**智能选股**：打开 InvestBox 第一眼就应该知道
 * 「我可以直接告诉它，我想找什么样的股票」。
 * 股票搜索与单股研究是并列的补充入口（Phase 4.1 起已冻结，不再开发）。
 */
export default function Home() {
  return (
    <div className={styles.page}>
      <main className={styles.main}>
        <header className={styles.header}>
          <span className={styles.badge}>{PHASE}</span>
          <h1 className={styles.title}>{APP_NAME}</h1>
          <p className={styles.subtitle}>
            AI 智能选股平台 · 用一句话描述你想找什么样的股票
          </p>
        </header>

        <nav className={styles.hero}>
          <h2 className={styles.heroTitle}>你想找什么样的股票？</h2>
          <p className={styles.heroLead}>
            例如「ROE 大于 15，PE 低于 30，同时 MA20 高于 MA60」。
            AI 只负责把这句翻译成明确的筛选条件，你确认之后才由确定性引擎计算 ——
            模型不参与判断哪只股票入选。
          </p>
          <Link className={styles.heroCta} href="/screening">
            开始智能选股 →
          </Link>
        </nav>

        <section className={styles.section}>
          <h2 className={styles.sectionTitle}>股票搜索</h2>
          <StockSearch />
        </section>

        <section className={styles.section}>
          <h2 className={styles.sectionTitle}>市场支持</h2>
          <ul className={styles.markets}>
            {ALL_MARKETS.map((market) => {
              const enabled = ENABLED_MARKETS.includes(market);

              return (
                <li
                  key={market}
                  className={enabled ? styles.marketEnabled : styles.marketDisabled}
                >
                  {MARKET_LABELS[market]}
                  <span className={styles.marketState}>{enabled ? "已启用" : "预留"}</span>
                </li>
              );
            })}
          </ul>
        </section>

        <section className={styles.section}>
          <h2 className={styles.sectionTitle}>服务</h2>
          <ul className={styles.list}>
            {SERVICES.map((service) => (
              <li key={service.name} className={styles.listItem}>
                <span className={styles.itemName}>{service.name}</span>
                <span className={styles.itemMeta}>{service.stack}</span>
                {service.health ? (
                  <a
                    className={styles.link}
                    href={service.health}
                    target="_blank"
                    rel="noreferrer"
                  >
                    健康检查
                  </a>
                ) : (
                  <span className={styles.itemMeta}>当前页</span>
                )}
              </li>
            ))}
          </ul>
        </section>

        <footer className={styles.footer}>
          筛选只回答「是否满足你明确给出的条件」，不做评分、排名、预测或买卖建议。
        </footer>
      </main>
    </div>
  );
}
