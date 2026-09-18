import type { Market } from "@investbox/shared";
import { APP_NAME, ENABLED_MARKETS, MARKET_LABELS, PHASE } from "@investbox/shared";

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
 * Phase 0 占位首页。
 * 仅用于确认前端可正常启动，不含任何股票数据或业务功能。
 */
export default function Home() {
  return (
    <div className={styles.page}>
      <main className={styles.main}>
        <header className={styles.header}>
          <span className={styles.badge}>{PHASE}</span>
          <h1 className={styles.title}>{APP_NAME}</h1>
          <p className={styles.subtitle}>AI 股票研究与智能选股平台 · 当前阶段仅搭建项目骨架</p>
        </header>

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

        <footer className={styles.footer}>
          智能选股、财务分析、技术分析、估值与风险识别等能力将在后续阶段逐步接入。
        </footer>
      </main>
    </div>
  );
}
