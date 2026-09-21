"use client";

import type { ApiErrorBody, StockResearchResult } from "@investbox/shared";
import { EXCHANGE_LABELS, LIST_STATUS_LABELS, MARKET_LABELS } from "@investbox/shared";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import {
  buildPriceChart,
  chartEmptyMessage,
  domainHasData,
  DOMAIN_STATUS_LABELS,
  domainStatusRows,
  financialGroups,
  financialPeriod,
  formatChange,
  formatNumber,
  INDUSTRY_NOT_AVAILABLE,
  MISSING_TEXT,
  overallStatusLabel,
  resolveLoadView,
  technicalView,
  valuationAsOf,
  valuationRows,
  type DisplayValue,
  type FieldGroup,
  type FieldRow,
} from "@/lib/stock-research";

import styles from "./stock-research.module.css";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:4000";

type LoadState =
  | { kind: "loading" }
  | { kind: "ready"; symbol: string; data: StockResearchResult }
  | { kind: "error"; symbol: string; message: string };

async function readErrorMessage(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as Partial<ApiErrorBody> & { detail?: unknown };
    if (typeof body.message === "string" && body.message) return body.message;
    if (typeof body.detail === "string" && body.detail) return body.detail;
  } catch {
    // 响应体不是 JSON，退回状态码提示
  }
  return `请求失败（HTTP ${response.status}）`;
}

/** 数值单元格：缺失时显示「暂无数据」，并且**不**用 0 顶替。 */
function ValueCell({ value }: { value: DisplayValue }) {
  return (
    <span className={value.missing ? styles.missing : styles.value} data-missing={value.missing}>
      {value.missing ? MISSING_TEXT : value.text}
    </span>
  );
}

function FieldTable({ rows }: { rows: readonly FieldRow[] }) {
  return (
    <dl className={styles.fieldList}>
      {rows.map((row) => (
        <div key={row.key} className={styles.fieldRow}>
          <dt>{row.label}</dt>
          <dd>
            <ValueCell value={row.value} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

function GroupBlock({ group }: { group: FieldGroup }) {
  return (
    <div className={styles.group}>
      <h3 className={styles.groupTitle}>{group.title}</h3>
      <FieldTable rows={group.rows} />
    </div>
  );
}

export function StockResearch({ symbol }: { symbol: string }) {
  const [state, setState] = useState<LoadState>({ kind: "loading" });
  /** 「重试」靠它触发 effect 重跑，避免把取数逻辑再写一遍 */
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    let cancelled = false;

    void (async () => {
      try {
        const response = await fetch(
          `${API_BASE_URL}/stocks/${encodeURIComponent(symbol)}/research`,
        );

        if (cancelled) return;

        if (!response.ok) {
          setState({ kind: "error", symbol, message: await readErrorMessage(response) });
          return;
        }

        setState({
          kind: "ready",
          symbol,
          data: (await response.json()) as StockResearchResult,
        });
      } catch {
        if (cancelled) return;
        setState({
          kind: "error",
          symbol,
          message: `无法连接后端 API（${API_BASE_URL}），请确认服务已启动。`,
        });
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [symbol, reloadToken]);

  const retry = useCallback(() => {
    setState({ kind: "loading" });
    setReloadToken((token) => token + 1);
  }, []);

  // 切换到另一只股票时，旧数据属于上一个 symbol —— 当作加载中，不展示错人
  const current = resolveLoadView(state, symbol) as LoadState;

  if (current.kind === "loading") {
    return (
      <div className={styles.container}>
        <p className={styles.hint}>加载中…</p>
      </div>
    );
  }

  if (current.kind === "error") {
    return (
      <div className={styles.container}>
        <p className={styles.error} role="alert" data-testid="research-error">
          {current.message}
        </p>
        <div className={styles.actions}>
          <button type="button" className={styles.button} onClick={retry}>
            重试
          </button>
          <Link className={styles.link} href="/">
            ← 返回股票搜索
          </Link>
        </div>
      </div>
    );
  }

  const { data } = current;
  const { stock, quote, technical, financial, valuation, data_status: status } = data;

  const chart = buildPriceChart(quote.items);
  const latest = quote.latest;
  const technicalRows = technicalView(technical);
  const hasQuote = domainHasData(status, "quote");

  // 静态映射而不是 `styles[`status_${...}`]`：后者依赖 CSS Module 的索引签名，
  // 换个版本就可能编译不过，而且拼错的类名只会静默失效。
  const statusClass: Record<string, string> = {
    available: styles.statusAvailable,
    partial: styles.statusPartial,
    unavailable: styles.statusUnavailable,
  };

  return (
    <div className={styles.container}>
      {/* ---------------------------------------------- 股票头部 */}
      <section className={styles.header}>
        <div className={styles.headerMain}>
          <h1 className={styles.name} data-testid="research-stock-name">
            {stock.name}
          </h1>
          <span className={styles.code}>{stock.ts_code}</span>
          <span className={styles.badge}>{MARKET_LABELS[stock.market] ?? stock.market}</span>
          <span className={styles.badge}>
            {EXCHANGE_LABELS[stock.exchange] ?? stock.exchange}
          </span>
          <span className={styles.badge}>{LIST_STATUS_LABELS[stock.status] ?? stock.status}</span>
        </div>

        <div className={styles.headerMeta}>
          <div className={styles.priceBlock}>
            {latest ? (
              <>
                <span className={styles.price}>{formatNumber(latest.close, { digits: 2 }).text}</span>
                <span className={styles.priceUnit}>{stock.currency || "元"}</span>
                <span className={styles.priceDate}>{latest.trade_date}</span>
              </>
            ) : (
              <span className={styles.missing}>{MISSING_TEXT}</span>
            )}
          </div>
        </div>

        <dl className={styles.headerFacts}>
          <div>
            <dt>公司全称</dt>
            <dd>{stock.full_name ?? MISSING_TEXT}</dd>
          </div>
          <div>
            {/* 当前数据源确实没有行业字段：明说「暂未收录」，不编一个 */}
            <dt>所属行业</dt>
            <dd className={styles.missing}>{INDUSTRY_NOT_AVAILABLE}</dd>
          </div>
          <div>
            <dt>上市日期</dt>
            <dd>{stock.listed_date ?? MISSING_TEXT}</dd>
          </div>
          <div>
            <dt>最新交易日</dt>
            <dd>{latest?.trade_date ?? MISSING_TEXT}</dd>
          </div>
        </dl>
      </section>

      {/* ---------------------------------------------- 财务概览 */}
      <section className={styles.section} data-testid="research-financial">
        <div className={styles.sectionHeader}>
          <h2 className={styles.sectionTitle}>财务概览</h2>
          <span className={styles.sectionNote}>
            报告期：<ValueCell value={financialPeriod(financial)} />
          </span>
        </div>

        {financial === null ? (
          <p className={styles.empty} data-testid="research-financial-empty">
            该股票暂无财务数据。下方字段统一显示为「{MISSING_TEXT}」，
            <strong>不会用 0 顶替</strong>。
          </p>
        ) : null}

        <div className={styles.groups}>
          {financialGroups(financial).map((group) => (
            <GroupBlock key={group.title} group={group} />
          ))}
        </div>
      </section>

      {/* ---------------------------------------------- 估值 */}
      <section className={styles.section} data-testid="research-valuation">
        <div className={styles.sectionHeader}>
          <h2 className={styles.sectionTitle}>估值</h2>
          <span className={styles.sectionNote}>
            估值时点：<ValueCell value={valuationAsOf(valuation)} />
          </span>
        </div>

        {valuation === null ? (
          <p className={styles.empty}>该股票暂无估值数据。</p>
        ) : null}

        <FieldTable rows={valuationRows(valuation)} />
      </section>

      {/* ---------------------------------------------- 技术状态 */}
      <section className={styles.section} data-testid="research-technical">
        <div className={styles.sectionHeader}>
          <h2 className={styles.sectionTitle}>技术状态</h2>
          <span className={styles.sectionNote}>
            计算依据：<ValueCell value={technicalRows.basis} />
          </span>
        </div>

        {technical === null ? (
          <p className={styles.empty} data-testid="research-technical-empty">
            没有可用的行情数据，因此无法计算技术指标。
          </p>
        ) : null}

        <div className={styles.groups}>
          {technicalRows.groups.map((group) => (
            <GroupBlock key={group.title} group={group} />
          ))}
          <div className={styles.group}>
            <h3 className={styles.groupTitle}>趋势与交叉</h3>
            <FieldTable rows={technicalRows.states} />
          </div>
        </div>

        <p className={styles.footnote}>
          技术指标由确定性算法计算（未复权），只描述当前状态，
          不含任何评分、强弱判断或买卖信号。
        </p>
      </section>

      {/* ---------------------------------------------- 股价走势 */}
      <section className={styles.section} data-testid="research-chart">
        <div className={styles.sectionHeader}>
          <h2 className={styles.sectionTitle}>股价走势</h2>
          <span className={styles.sectionNote}>
            收盘价 · 最近 {quote.count} 个交易日 · 未复权
          </span>
        </div>

        {chart ? (
          <>
            <div className={styles.chartWrap}>
              <svg
                className={styles.chart}
                viewBox={`0 0 ${chart.width} ${chart.height}`}
                preserveAspectRatio="none"
                role="img"
                aria-label={`${stock.name} 收盘价走势，${chart.first.date} 至 ${chart.last.date}`}
              >
                <path
                  d={chart.area}
                  className={chart.direction === "up" ? styles.areaUp : styles.areaDown}
                />
                <polyline
                  points={chart.points}
                  className={
                    chart.direction === "up"
                      ? styles.lineUp
                      : chart.direction === "down"
                        ? styles.lineDown
                        : styles.lineFlat
                  }
                />
              </svg>
            </div>

            <div className={styles.chartFoot}>
              <span>
                {chart.first.date} 收 {formatNumber(chart.first.close, { digits: 2 }).text}
              </span>
              <span className={styles.chartChange}>
                区间{" "}
                <span className={chart.direction === "up" ? styles.up : styles.down}>
                  {formatChange(chart).text}
                </span>
              </span>
              <span>
                {chart.last.date} 收 {formatNumber(chart.last.close, { digits: 2 }).text}
              </span>
            </div>
          </>
        ) : (
          <p className={styles.empty}>{chartEmptyMessage(hasQuote)}</p>
        )}
      </section>

      {/* ---------------------------------------------- 数据状态 */}
      <section className={styles.section} data-testid="research-data-status">
        <div className={styles.sectionHeader}>
          <h2 className={styles.sectionTitle}>数据状态</h2>
          <span className={styles.overall} data-testid="research-overall-status">
            {overallStatusLabel(status)}
          </span>
        </div>

        <p className={styles.source} data-testid="research-data-source">
          数据来源：{data.data_source.provider} ·
          {data.data_source.is_live ? " 真实在线数据" : " 非真实在线数据（样本 / 未连接）"}
          <br />
          {data.data_source.message}
        </p>

        <ul className={styles.statusList}>
          {domainStatusRows(status).map((row) => (
            <li key={row.key} className={styles.statusRow} data-status={row.status}>
              <span className={styles.statusLabel}>{row.label}</span>
              <span className={statusClass[row.status]}>{DOMAIN_STATUS_LABELS[row.status]}</span>
              <span className={styles.statusMessage}>{row.message}</span>
            </li>
          ))}
        </ul>

        <p className={styles.footnote}>
          本页只呈现数据本身，不含评分、排名、预测或任何买入 / 卖出建议。
        </p>
      </section>

      <footer className={styles.actions}>
        <Link className={styles.link} href="/">
          ← 返回股票搜索
        </Link>
        <Link className={styles.link} href="/screening">
          前往智能选股 →
        </Link>
      </footer>
    </div>
  );
}
