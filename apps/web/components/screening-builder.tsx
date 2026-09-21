"use client";

import type {
  ScreeningDataSourceInfo,
  ScreeningFieldDefinition,
  ScreeningFieldsResponse,
  ScreeningRunResult,
} from "@investbox/shared";
import { useCallback, useEffect, useMemo, useReducer, useState } from "react";

import {
  buildRule,
  createIdFactory,
  draftsFromRule,
  NO_VALUE_OPERATORS,
  type DraftCondition,
} from "@/lib/screening-rule";
import {
  canRun,
  confirmAndRun,
  DEFAULT_UNIVERSE,
  describeRule,
  flowStatusLabel,
  formatActual,
  initialFlowState,
  isBusy,
  needsConfirmation,
  PARSE_MISS_MESSAGE,
  requestParse,
  resultSummaryLines,
  runRule,
  screeningFlowReducer,
  UNIVERSE_LABELS,
  type RunOutcome,
} from "@/lib/screening-flow";

import styles from "./screening-builder.module.css";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:4000";

const nextId = createIdFactory();

/** 注入点：把全局 fetch 收成一个符合 `FetchLike` 的引用。 */
const fetchImpl = (input: string, init?: RequestInit): Promise<Response> => fetch(input, init);

export function ScreeningBuilder() {
  const [meta, setMeta] = useState<ScreeningFieldsResponse | null>(null);
  const [metaError, setMetaError] = useState<string | null>(null);

  /** AI 流程：解析 → 确认 → 执行 */
  const [flow, dispatch] = useReducer(screeningFlowReducer, initialFlowState);
  /** 执行时使用的股票池；「确认并执行」与手动筛选共用 */
  const [universe, setUniverse] = useState(DEFAULT_UNIVERSE);

  /** 手动条件编辑器的状态（与 AI 流程互相独立，但共用下面的结果区） */
  const [drafts, setDrafts] = useState<DraftCondition[]>([]);
  const [editorNotice, setEditorNotice] = useState<string | null>(null);

  const busy = isBusy(flow);
  const fields = useMemo(() => meta?.fields ?? [], [meta]);

  const fieldByName = useMemo(() => {
    const map = new Map<string, ScreeningFieldDefinition>();
    for (const field of fields) map.set(field.name, field);
    return map;
  }, [fields]);

  // 载入字段注册表
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const response = await fetch(`${API_BASE_URL}/screening/fields`);
        if (!response.ok) {
          if (!cancelled) setMetaError(`请求失败（HTTP ${response.status}）`);
          return;
        }
        const payload = (await response.json()) as ScreeningFieldsResponse;
        if (cancelled) return;
        setMeta(payload);

        const first = payload.fields.find((field) => field.executable) ?? payload.fields[0];
        if (first) {
          setDrafts([
            {
              id: nextId(),
              field: first.name,
              operator: first.operators[0] ?? ">=",
              value: "15",
              value2: "",
            },
          ]);
        }
      } catch {
        if (!cancelled) {
          setMetaError(`无法连接后端 API（${API_BASE_URL}），请确认服务已启动。`);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  /* ------------------------------------------------------------ 执行 */

  /** 把一次执行的结果落到状态里。两条执行路径（确认执行 / 手动筛选）共用。 */
  const applyRunOutcome = useCallback((outcome: RunOutcome) => {
    if (outcome.kind === "ok") {
      dispatch({ type: "run_succeeded", result: outcome.result });
      return;
    }
    if (outcome.kind === "blocked") {
      dispatch({
        type: "run_failed",
        title: outcome.title,
        detail: "",
        code: null,
        issues: [],
      });
      return;
    }
    dispatch({
      type: "run_failed",
      title: outcome.title,
      detail: outcome.detail,
      code: outcome.code,
      issues: outcome.issues,
    });
  }, []);

  /* ------------------------------------------------------------ 解析 */

  const handleParse = useCallback(async () => {
    const text = flow.text.trim();

    if (!text) {
      dispatch({
        type: "parse_failed",
        text: flow.text,
        title: "请先描述你的筛选条件。",
        detail: "例如：ROE 大于 15，PE 低于 30，同时 MA20 高于 MA60。",
        code: null,
      });
      return;
    }

    dispatch({ type: "parse_started" });

    // 用 mock 词表还是真实 LLM 完全由服务端的 SCREENING_PARSER 决定，
    // 前端只认这一个接口，不需要知道当前用的是哪个模型。
    const outcome = await requestParse(fetchImpl, text, { baseUrl: API_BASE_URL });

    if (outcome.kind === "ok") {
      dispatch({ type: "parse_succeeded", text: outcome.text, result: outcome.result });
      return;
    }

    dispatch({
      type: "parse_failed",
      text: outcome.text,
      title: outcome.title,
      detail: outcome.detail,
      code: outcome.code,
    });
  }, [flow.text]);

  /**
   * 「确认并执行」—— 唯一一条从 AI 解析结果走到执行的通路。
   *
   * 直接复用解析出来的那份 `rule`，**不会**再调一次解析：
   * 同一句话重复过模型可能得到不同规则，「我确认的到底是哪条」必须唯一。
   */
  const handleConfirmRun = useCallback(async () => {
    dispatch({ type: "run_started" });
    applyRunOutcome(await confirmAndRun(fetchImpl, flow, { baseUrl: API_BASE_URL, universe }));
  }, [applyRunOutcome, flow, universe]);

  /** 把解析结果填进下面的条件编辑器，方便用户在此基础上微调。 */
  const handleFillEditor = useCallback(() => {
    const next = draftsFromRule(flow.parseResult?.rule ?? null, nextId);
    if (!next) {
      setEditorNotice(
        "解析结果里有嵌套逻辑（或 / 非），编辑器只能表达扁平且关系，无法无损填入。可以直接点「确认并执行」执行原规则。",
      );
      return;
    }
    setEditorNotice(null);
    setDrafts(next);
  }, [flow.parseResult]);

  /* ------------------------------------------------------------ 手动编辑 */

  const addDraft = useCallback(() => {
    const first = fields.find((field) => field.executable) ?? fields[0];
    if (!first) return;
    setDrafts((current) => [
      ...current,
      {
        id: nextId(),
        field: first.name,
        operator: first.operators[0] ?? ">=",
        value: "",
        value2: "",
      },
    ]);
  }, [fields]);

  const updateDraft = useCallback((id: string, patch: Partial<DraftCondition>) => {
    setDrafts((current) =>
      current.map((draft) => (draft.id === id ? { ...draft, ...patch } : draft)),
    );
  }, []);

  const removeDraft = useCallback((id: string) => {
    setDrafts((current) => current.filter((draft) => draft.id !== id));
  }, []);

  const changeField = useCallback(
    (id: string, fieldName: string) => {
      const definition = fieldByName.get(fieldName);
      updateDraft(id, {
        field: fieldName,
        operator: definition?.operators[0] ?? ">=",
        value: "",
        value2: "",
      });
    },
    [fieldByName, updateDraft],
  );

  const handleRunDrafts = useCallback(async () => {
    if (drafts.length === 0) {
      dispatch({
        type: "run_failed",
        title: "请至少添加一个筛选条件。",
        detail: "",
        code: null,
        issues: [],
      });
      return;
    }

    setEditorNotice(null);
    dispatch({ type: "run_started" });
    applyRunOutcome(
      await runRule(fetchImpl, buildRule(drafts), { baseUrl: API_BASE_URL, universe }),
    );
  }, [applyRunOutcome, drafts, universe]);

  /* ------------------------------------------------------------ 派生展示 */

  const parsed = flow.parseResult;
  const description = useMemo(
    () => describeRule(parsed?.rule ?? null, fields),
    [parsed, fields],
  );

  const dataSource: ScreeningDataSourceInfo | null =
    flow.result?.data_source ?? meta?.data_source ?? null;

  const result: ScreeningRunResult | null = flow.result;

  return (
    <div className={styles.container}>
      {/* ============================================ 1. 输入区 */}
      <section className={styles.block}>
        <div className={styles.blockHeader}>
          <h2 className={styles.blockTitle}>用自然语言描述你的筛选条件</h2>
          <span className={styles.statusBadge} data-testid="screening-flow-status">
            {flowStatusLabel(flow)}
          </span>
        </div>

        <textarea
          className={`${styles.input} ${styles.textarea}`}
          value={flow.text}
          onChange={(event) => dispatch({ type: "text_changed", text: event.target.value })}
          aria-label="自然语言筛选描述"
          rows={2}
          placeholder="例如：ROE 大于 15，PE 低于 30，同时 MA20 高于 MA60"
        />

        <div className={styles.actions}>
          <button
            type="button"
            className={`${styles.button} ${styles.primary}`}
            onClick={() => void handleParse()}
            disabled={flow.status === "parsing"}
            data-testid="screening-parse-submit"
          >
            <span>{flow.status === "parsing" ? "解析中…" : "解析筛选条件"}</span>
          </button>

          <label className={styles.inlineField}>
            <span className={styles.inlineLabel}>股票池</span>
            <select
              className={`${styles.select} ${styles.universeSelect}`}
              value={universe}
              onChange={(event) => setUniverse(event.target.value)}
              aria-label="股票池"
            >
              {Object.entries(UNIVERSE_LABELS).map(([name, label]) => (
                <option key={name} value={name}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        </div>

        {flow.error ? (
          <div className={styles.error} role="alert" data-testid="screening-flow-error">
            <p className={styles.errorTitle}>{flow.error}</p>
            {flow.errorDetail ? <p className={styles.errorDetail}>{flow.errorDetail}</p> : null}
            {flow.issues.length > 0 ? (
              <ul className={styles.errorList}>
                {flow.issues.map((issue) => (
                  <li key={`${issue.path}-${issue.code}`}>
                    {issue.path ? `[${issue.path}] ` : ""}
                    {issue.message}
                  </li>
                ))}
              </ul>
            ) : null}
            <button
              type="button"
              className={styles.linkButton}
              onClick={() => dispatch({ type: "dismiss_error" })}
            >
              知道了
            </button>
          </div>
        ) : null}
      </section>

      {/* ============================================ 2. AI 理解区 */}
      {parsed ? (
        <section className={styles.block} data-testid="screening-ai-conditions">
          <div className={styles.blockHeader}>
            <h2 className={styles.blockTitle}>AI 理解的筛选条件</h2>
            <span className={styles.parserBadge}>解析器：{parsed.parser}</span>
          </div>

          {description ? (
            <>
              <table className={styles.conditionTable}>
                <thead>
                  <tr>
                    <th>指标</th>
                    <th>条件</th>
                    <th>数值</th>
                  </tr>
                </thead>
                <tbody>
                  {description.rows.map((row, index) => (
                    <tr
                      key={`${row.label}-${row.operator}-${row.value}-${index}`}
                      className={row.isGroup ? styles.groupRow : undefined}
                    >
                      <td style={{ paddingLeft: `${12 + row.depth * 18}px` }}>
                        {row.connector ? (
                          <span className={styles.connector}>{row.connector}</span>
                        ) : null}
                        {row.label}
                      </td>
                      <td>{row.operator}</td>
                      <td>{row.value}</td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <p className={styles.logicLine}>
                逻辑关系：<strong>{description.logic}</strong>
              </p>
            </>
          ) : (
            <div className={styles.notice} data-testid="screening-parse-miss">
              {PARSE_MISS_MESSAGE}
              {parsed.warnings.length > 0 ? (
                <ul className={styles.errorList}>
                  {parsed.warnings.map((warning) => (
                    <li key={warning}>{warning}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          )}

          {parsed.interpretations.length > 0 ? (
            <ul className={styles.interpretations}>
              {parsed.interpretations.map((item) => (
                <li key={`${item.phrase}-${item.applied_as}`} className={styles.interpretation}>
                  <div className={styles.interpretationHead}>
                    <span>「{item.phrase}」</span>
                    <span>→ {item.applied_as}</span>
                    <span
                      className={
                        item.requires_confirmation ? styles.badgeConfirm : styles.badgeLiteral
                      }
                    >
                      {item.requires_confirmation ? "默认假设 · 需确认" : "字面理解"}
                    </span>
                  </div>
                  {item.note ? <div className={styles.interpretationNote}>{item.note}</div> : null}
                </li>
              ))}
            </ul>
          ) : null}

          {description
            ? parsed.warnings.map((warning) => (
                <p key={warning} className={styles.note}>
                  {warning}
                </p>
              ))
            : null}

          {description ? (
            <>
              {needsConfirmation(flow) ? (
                <p className={styles.confirmHint}>
                  以上是 AI 的理解结果，<strong>还没有执行任何筛选</strong>。
                  确认无误后再点击「确认并执行」。
                </p>
              ) : null}

              <div className={styles.actions}>
                <button
                  type="button"
                  className={`${styles.button} ${styles.primary}`}
                  onClick={() => void handleConfirmRun()}
                  disabled={!canRun(flow) || busy}
                  data-testid="screening-confirm-run"
                >
                  <span>{flow.status === "running" ? "筛选中…" : "确认并执行"}</span>
                </button>
                <button type="button" className={styles.button} onClick={handleFillEditor}>
                  填入下方条件（可微调）
                </button>
              </div>
            </>
          ) : null}
        </section>
      ) : null}

      {/* ============================================ 3. 手动编辑 */}
      <section className={styles.block}>
        <h2 className={styles.blockTitle}>手动调整条件（可选）</h2>

        {dataSource ? (
          <p className={styles.notice} data-testid="screening-data-source">
            筛选数据来源：{dataSource.provider}（{dataSource.kind}，is_live=
            {String(dataSource.is_live)}）—— {dataSource.message}
          </p>
        ) : null}

        {metaError ? (
          <p className={styles.error} role="alert">
            {metaError}
          </p>
        ) : null}

        {editorNotice ? <p className={styles.note}>{editorNotice}</p> : null}

        <div className={styles.rows}>
          {drafts.map((draft, index) => {
            const definition = fieldByName.get(draft.field);
            const allowedOperators = definition?.operators ?? [];
            const isRange = draft.operator === "between";
            const needsValue = !NO_VALUE_OPERATORS.has(draft.operator);

            return (
              <div key={draft.id} className={styles.row}>
                <span className={styles.rowIndex}>{index + 1}</span>

                <select
                  className={`${styles.select} ${styles.fieldSelect}`}
                  value={draft.field}
                  onChange={(event) => changeField(draft.id, event.target.value)}
                  aria-label={`条件 ${index + 1} 字段`}
                >
                  {fields.map((field) => (
                    <option key={field.name} value={field.name}>
                      {field.label}
                      {field.executable ? "" : "（当前不可执行）"}
                    </option>
                  ))}
                </select>

                <select
                  className={`${styles.select} ${styles.opSelect}`}
                  value={draft.operator}
                  onChange={(event) => updateDraft(draft.id, { operator: event.target.value })}
                  aria-label={`条件 ${index + 1} 比较符`}
                >
                  {allowedOperators.map((operator) => (
                    <option key={operator} value={operator}>
                      {operator}
                    </option>
                  ))}
                </select>

                {needsValue ? (
                  <input
                    className={`${styles.input} ${styles.valueInput}`}
                    value={draft.value}
                    onChange={(event) => updateDraft(draft.id, { value: event.target.value })}
                    aria-label={`条件 ${index + 1} 数值`}
                    placeholder="数值"
                  />
                ) : null}

                {isRange ? (
                  <>
                    <span className={styles.rangeSep}>至</span>
                    <input
                      className={`${styles.input} ${styles.valueInput}`}
                      value={draft.value2}
                      onChange={(event) => updateDraft(draft.id, { value2: event.target.value })}
                      aria-label={`条件 ${index + 1} 上界`}
                      placeholder="上限"
                    />
                  </>
                ) : null}

                {definition && !definition.executable ? (
                  <span className={styles.hint}>当前阶段不可执行</span>
                ) : null}

                <button
                  type="button"
                  className={styles.iconButton}
                  onClick={() => removeDraft(draft.id)}
                  aria-label={`删除条件 ${index + 1}`}
                >
                  ×
                </button>
              </div>
            );
          })}
        </div>

        <div className={styles.actions}>
          <button type="button" className={styles.button} onClick={addDraft}>
            + 添加条件
          </button>
          <button
            type="button"
            className={styles.button}
            onClick={() => void handleRunDrafts()}
            disabled={busy}
          >
            {flow.status === "running" ? "筛选中…" : "开始筛选"}
          </button>
        </div>
      </section>

      {/* ============================================ 4. 结果区 */}
      {result ? (
        <section className={styles.block} data-testid="screening-result">
          <h2 className={styles.blockTitle}>筛选结果</h2>

          <dl className={styles.summaryGrid}>
            {resultSummaryLines(result).map((line) => (
              <div key={line.label} className={styles.summaryItem}>
                <dt>{line.label}</dt>
                <dd>{line.value}</dd>
              </div>
            ))}
          </dl>

          <p className={styles.summary}>
            {result.matched_count === 0
              ? "没有股票满足全部条件。可以放宽阈值或减少条件。"
              : `在 ${result.universe_size} 只股票中，找到 ${result.matched_count} 只符合条件的股票`}
            {result.truncated ? `（本次只展示前 ${result.returned_count} 只）` : ""}
          </p>

          {result.matched_stocks.length > 0 ? (
            <ul className={styles.stockList}>
              {result.matched_stocks.map((stock) => (
                <li key={stock.ts_code} className={styles.stockItem}>
                  <div className={styles.stockHeader}>
                    <span className={styles.stockName}>{stock.name}</span>
                    <span className={styles.stockCode}>{stock.ts_code}</span>
                    {stock.data_status !== "evaluated" ? (
                      <span className={styles.stockStatus}>数据不足</span>
                    ) : null}
                  </div>
                  <ul className={styles.ruleList}>
                    {stock.conditions.map((outcome) => (
                      <li
                        key={outcome.path}
                        className={outcome.passed ? styles.rulePass : styles.ruleFail}
                      >
                        <span className={styles.mark}>{outcome.passed ? "✓" : "✗"}</span>
                        {outcome.label}
                        <span className={styles.statCounts}>
                          {` （实际 ${formatActual(outcome.actual)}）`}
                        </span>
                      </li>
                    ))}
                  </ul>
                </li>
              ))}
            </ul>
          ) : null}

          {result.rule_statistics.length > 0 ? (
            <>
              <h3 className={styles.blockTitle}>每条条件的通过情况</h3>
              <ul className={styles.statistics}>
                {result.rule_statistics.map((stat) => (
                  <li key={stat.path} className={styles.statRow}>
                    <span>{stat.label}</span>
                    <span className={styles.statCounts}>
                      通过 {stat.passed_count} / 不通过 {stat.failed_count}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}

          <p className={styles.note}>
            筛选只回答「是否满足你明确给出的条件」，当前阶段不做任何综合评分、排序权重或投资建议。
          </p>
        </section>
      ) : null}
    </div>
  );
}
