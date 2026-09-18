"use client";

import type {
  ApiErrorBody,
  StockDetail,
  StockSearchHit,
  StockSearchResult,
} from "@investbox/shared";
import { EXCHANGE_LABELS, LIST_STATUS_LABELS } from "@investbox/shared";
import { useCallback, useEffect, useRef, useState } from "react";

import styles from "./stock-search.module.css";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:4000";
const DEBOUNCE_MS = 300;
const SEARCH_LIMIT = 20;

type SearchState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ready"; result: StockSearchResult }
  | { kind: "error"; message: string };

/** 从统一错误结构里取出可展示的信息。 */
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

export function StockSearch() {
  const [query, setQuery] = useState("");
  const [state, setState] = useState<SearchState>({ kind: "idle" });
  const [selected, setSelected] = useState<StockDetail | null>(null);
  const [selectError, setSelectError] = useState<string | null>(null);

  // 只接受最后一次请求的结果，避免快速输入时旧响应覆盖新结果
  const requestId = useRef(0);

  const search = useCallback(async (keyword: string) => {
    const trimmed = keyword.trim();
    if (!trimmed) {
      requestId.current += 1;
      setState({ kind: "idle" });
      return;
    }

    const current = requestId.current + 1;
    requestId.current = current;
    setState({ kind: "loading" });

    try {
      const params = new URLSearchParams({ q: trimmed, limit: String(SEARCH_LIMIT) });
      const response = await fetch(`${API_BASE_URL}/stocks/search?${params.toString()}`);

      if (!response.ok) {
        if (requestId.current !== current) return;
        setState({ kind: "error", message: await readErrorMessage(response) });
        return;
      }

      const result = (await response.json()) as StockSearchResult;
      if (requestId.current !== current) return;
      setState({ kind: "ready", result });
    } catch {
      if (requestId.current !== current) return;
      setState({
        kind: "error",
        message: `无法连接后端 API（${API_BASE_URL}），请确认服务已启动。`,
      });
    }
  }, []);

  // 输入变化后延迟搜索，回车则立即搜索
  useEffect(() => {
    const timer = setTimeout(() => {
      void search(query);
    }, DEBOUNCE_MS);

    return () => clearTimeout(timer);
  }, [query, search]);

  const selectStock = useCallback(async (hit: StockSearchHit) => {
    setSelectError(null);
    setSelected(null);

    try {
      const response = await fetch(`${API_BASE_URL}/stocks/${hit.symbol}`);
      if (!response.ok) {
        setSelectError(await readErrorMessage(response));
        return;
      }

      const body = (await response.json()) as { item: StockDetail };
      setSelected(body.item);
    } catch {
      setSelectError("获取股票详情失败，请稍后重试。");
    }
  }, []);

  const dataSource = state.kind === "ready" ? state.result.data_source : null;

  return (
    <section className={styles.container}>
      <div className={styles.searchRow}>
        <input
          className={styles.input}
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="输入股票名称或代码，例如 茅台 / 600519 / gzmt"
          aria-label="股票搜索"
          autoComplete="off"
        />
      </div>

      {dataSource && !dataSource.is_live ? (
        <p className={styles.notice} data-testid="data-source-notice">
          {dataSource.message}
        </p>
      ) : null}

      {state.kind === "loading" ? <p className={styles.hint}>搜索中…</p> : null}

      {state.kind === "error" ? (
        <p className={styles.error} role="alert">
          {state.message}
        </p>
      ) : null}

      {state.kind === "ready" && state.result.count === 0 ? (
        <p className={styles.hint}>没有匹配「{state.result.query}」的股票。</p>
      ) : null}

      {state.kind === "ready" && state.result.count > 0 ? (
        <ul className={styles.results}>
          {state.result.items.map((hit) => (
            <li key={`${hit.market}-${hit.symbol}`}>
              <button
                type="button"
                className={styles.resultItem}
                onClick={() => void selectStock(hit)}
              >
                <span className={styles.resultMain}>
                  <span className={styles.resultName}>{hit.name}</span>
                  <span className={styles.resultCode}>{hit.ts_code}</span>
                </span>
                <span className={styles.resultMeta}>
                  <span>{EXCHANGE_LABELS[hit.exchange] ?? hit.exchange}</span>
                  <span className={styles.matchType}>{hit.match_type}</span>
                </span>
                {hit.full_name ? (
                  <span className={styles.resultFullName}>{hit.full_name}</span>
                ) : null}
              </button>
            </li>
          ))}
        </ul>
      ) : null}

      {selectError ? (
        <p className={styles.error} role="alert">
          {selectError}
        </p>
      ) : null}

      {selected ? (
        <div className={styles.selected} data-testid="selected-stock">
          <h3 className={styles.selectedTitle}>
            {selected.name}
            <span className={styles.selectedCode}>{selected.ts_code}</span>
          </h3>
          <dl className={styles.detailList}>
            <div>
              <dt>公司全称</dt>
              <dd>{selected.full_name ?? "—"}</dd>
            </div>
            <div>
              <dt>交易所</dt>
              <dd>{EXCHANGE_LABELS[selected.exchange] ?? selected.exchange}</dd>
            </div>
            <div>
              <dt>市场</dt>
              <dd>{selected.market}</dd>
            </div>
            <div>
              <dt>货币</dt>
              <dd>{selected.currency}</dd>
            </div>
            <div>
              <dt>上市状态</dt>
              <dd>{LIST_STATUS_LABELS[selected.status] ?? selected.status}</dd>
            </div>
            <div>
              <dt>拼音</dt>
              <dd>{selected.pinyin ?? "—"}</dd>
            </div>
            <div>
              <dt>拼音首字母</dt>
              <dd>{selected.pinyin_initials ?? "—"}</dd>
            </div>
            <div>
              <dt>常用简称</dt>
              <dd>{selected.aliases.length > 0 ? selected.aliases.join("、") : "—"}</dd>
            </div>
          </dl>
          <p className={styles.selectedHint}>已选择该股票。行情、财务与指标属于后续阶段。</p>
        </div>
      ) : null}

      {state.kind === "ready" && state.result.count > 0 ? (
        <p className={styles.footnote}>共 {state.result.count} 条结果，已按匹配程度排序。</p>
      ) : null}
    </section>
  );
}
