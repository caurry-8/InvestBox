"use client";

import type {
  ScreeningConditionNode,
  ScreeningDataSourceInfo,
  ScreeningFieldDefinition,
  ScreeningFieldsResponse,
  ScreeningGroupNode,
  ScreeningIssue,
  ScreeningParseResult,
  ScreeningRunResult,
} from "@investbox/shared";
import { SCREENING_UNIVERSES } from "@investbox/shared";
import { useCallback, useEffect, useMemo, useState } from "react";

import styles from "./screening-builder.module.css";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:4000";

/** 不需要 value 的 operator */
const NO_VALUE_OPERATORS = new Set(["rising", "falling", "stable"]);

interface DraftCondition {
  id: string;
  field: string;
  operator: string;
  value: string;
  /** between 的第二个端点 */
  value2: string;
}

let draftSeq = 0;
function nextId(): string {
  draftSeq += 1;
  return `cond-${draftSeq}`;
}

/** 数值或字符串；空输入返回 null，表示「未填」，交由后端报 MISSING_VALUE。 */
function toValue(raw: string): number | string | null {
  const trimmed = raw.trim();
  if (trimmed === "") return null;
  const numeric = Number(trimmed);
  return Number.isFinite(numeric) ? numeric : trimmed;
}

/** between 的端点必须是数字。 */
function toFractional(raw: string): number | null {
  const value = toValue(raw);
  return typeof value === "number" ? value : null;
}

function toConditionNode(draft: DraftCondition): ScreeningConditionNode {
  const node: ScreeningConditionNode = { field: draft.field, operator: draft.operator };

  // 这类 operator 不需要 value
  if (NO_VALUE_OPERATORS.has(draft.operator)) return node;

  if (draft.operator === "between") {
    const low = toFractional(draft.value);
    const high = toFractional(draft.value2);
    // 端点没填全时不下发 value，让后端给出「between 需要两个数值」的明确错误
    if (low !== null && high !== null) node.value = [low, high];
    return node;
  }

  const value = toValue(draft.value);
  if (value !== null) node.value = value;
  return node;
}

function buildRule(drafts: DraftCondition[]): ScreeningGroupNode {
  return { logic: "and", conditions: drafts.map(toConditionNode) };
}

/** 判断解析出来的规则能否无损地展开成当前原型的「扁平 AND」编辑形态。 */
function flattenableLeaves(rule: ScreeningGroupNode | null): ScreeningConditionNode[] | null {
  if (!rule) return null;
  const logic = rule.logic ?? "and";
  if (logic !== "and") return null;

  const leaves: ScreeningConditionNode[] = [];
  for (const node of rule.conditions) {
    if ("conditions" in node) return null;
    leaves.push(node);
  }
  return leaves.length > 0 ? leaves : null;
}

async function readError(response: Response): Promise<{ message: string; details: unknown }> {
  try {
    const body = (await response.json()) as {
      message?: unknown;
      detail?: unknown;
      details?: unknown;
    };
    const message =
      typeof body.message === "string"
        ? body.message
        : typeof body.detail === "string"
          ? body.detail
          : `请求失败（HTTP ${response.status}）`;
    return { message, details: body.details };
  } catch {
    return { message: `请求失败（HTTP ${response.status}）`, details: null };
  }
}

export function ScreeningBuilder() {
  const [meta, setMeta] = useState<ScreeningFieldsResponse | null>(null);
  const [metaError, setMetaError] = useState<string | null>(null);

  const [drafts, setDrafts] = useState<DraftCondition[]>([]);
  const [result, setResult] = useState<ScreeningRunResult | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const [issueList, setIssueList] = useState<ScreeningIssue[]>([]);
  const [running, setRunning] = useState(false);

  const [parseText, setParseText] = useState("找一些ROE较高、利润增长稳定、估值合理的A股公司");
  const [parsed, setParsed] = useState<ScreeningParseResult | null>(null);
  const [parseError, setParseError] = useState<string | null>(null);
  const [parsing, setParsing] = useState(false);

  // meta 变化时才重建字段列表，避免每次渲染都产生新数组（会让下游 hooks 依赖失效）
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
          const { message } = await readError(response);
          if (!cancelled) setMetaError(message);
          return;
        }
        const payload = (await response.json()) as ScreeningFieldsResponse;
        if (cancelled) return;
        setMeta(payload);

        // 默认给一行条件，方便直接上手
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
      const operator = definition?.operators[0] ?? ">=";
      updateDraft(id, { field: fieldName, operator, value: "", value2: "" });
    },
    [fieldByName, updateDraft],
  );

  const submit = useCallback(
    async (rule: ScreeningGroupNode) => {
      setRunning(true);
      setRunError(null);
      setIssueList([]);
      setResult(null);

      try {
        const response = await fetch(`${API_BASE_URL}/screening/run`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ universe: SCREENING_UNIVERSES[0], ...rule }),
        });

        if (!response.ok) {
          const { message, details } = await readError(response);
          setRunError(message);
          const errors = (details as { errors?: ScreeningIssue[] } | null)?.errors;
          if (Array.isArray(errors)) setIssueList(errors);
          return;
        }

        setResult((await response.json()) as ScreeningRunResult);
      } catch {
        setRunError(`无法连接后端 API（${API_BASE_URL}），请确认服务已启动。`);
      } finally {
        setRunning(false);
      }
    },
    [],
  );

  const runDrafts = useCallback(() => {
    if (drafts.length === 0) {
      setRunError("请至少添加一个筛选条件。");
      return;
    }
    void submit(buildRule(drafts));
  }, [drafts, submit]);

  const doParse = useCallback(async () => {
    setParsing(true);
    setParseError(null);
    setParsed(null);

    try {
      const response = await fetch(`${API_BASE_URL}/screening/parse`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ text: parseText }),
      });

      if (!response.ok) {
        const { message } = await readError(response);
        setParseError(message);
        return;
      }

      setParsed((await response.json()) as ScreeningParseResult);
    } catch {
      setParseError(`无法连接后端 API（${API_BASE_URL}），请确认服务已启动。`);
    } finally {
      setParsing(false);
    }
  }, [parseText]);

  const applyParsed = useCallback(() => {
    const leaves = flattenableLeaves(parsed?.rule ?? null);
    if (!leaves) {
      setParseError(
        "解析结果里含有嵌套逻辑（OR / NOT），当前原型的条件编辑器只支持扁平 AND，无法无损填入。可以直接点击「直接执行该规则」。",
      );
      return;
    }

    setParseError(null);
    setDrafts(
      leaves.map((leaf) => {
        const isRange = Array.isArray(leaf.value);
        const range = isRange ? (leaf.value as unknown[]) : [];
        return {
          id: nextId(),
          field: leaf.field,
          operator: leaf.operator,
          value: isRange ? String(range[0] ?? "") : leaf.value === undefined ? "" : String(leaf.value),
          value2: isRange ? String(range[1] ?? "") : "",
        };
      }),
    );
  }, [parsed]);

  const runParsed = useCallback(() => {
    if (!parsed?.rule) return;
    void submit(parsed.rule);
  }, [parsed, submit]);

  const dataSource: ScreeningDataSourceInfo | null = result?.data_source ?? null;

  return (
    <div className={styles.container}>
      {/* ------------------------------------------------ 自然语言输入 */}
      <section className={styles.block}>
        <h2 className={styles.blockTitle}>自然语言输入（Phase 2A 使用 mock parser，不调用真实大模型）</h2>
        <div className={styles.nlRow}>
          <input
            className={`${styles.input} ${styles.nlInput}`}
            value={parseText}
            onChange={(event) => setParseText(event.target.value)}
            aria-label="自然语言筛选描述"
            placeholder="例如：找一些ROE较高、利润增长稳定、估值合理的A股公司"
          />
          <button type="button" className={styles.button} onClick={() => void doParse()} disabled={parsing}>
            {parsing ? "解析中…" : "解析"}
          </button>
        </div>

        {parseError ? (
          <p className={styles.error} role="alert">
            {parseError}
          </p>
        ) : null}

        {parsed ? (
          <>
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
                    <div className={styles.interpretationNote}>{item.note}</div>
                  </li>
                ))}
              </ul>
            ) : null}

            {parsed.warnings.map((warning) => (
              <p key={warning} className={styles.note}>
                {warning}
              </p>
            ))}

            {parsed.recognized ? (
              <div className={styles.actions}>
                <button type="button" className={styles.button} onClick={applyParsed}>
                  填入下方条件
                </button>
                <button type="button" className={styles.button} onClick={runParsed} disabled={running}>
                  直接执行该规则
                </button>
              </div>
            ) : null}
          </>
        ) : null}
      </section>

      {/* ------------------------------------------------ 条件编辑 */}
      <section className={styles.block}>
        <h2 className={styles.blockTitle}>筛选条件</h2>

        {metaError ? (
          <p className={styles.error} role="alert">
            {metaError}
          </p>
        ) : null}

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
            className={`${styles.button} ${styles.primary}`}
            onClick={runDrafts}
            disabled={running}
          >
            <span>{running ? "筛选中…" : "开始筛选"}</span>
          </button>
        </div>
      </section>

      {/* ------------------------------------------------ 结果 */}
      {runError ? (
        <section className={styles.block}>
          <p className={styles.error} role="alert">
            {runError}
            {issueList.length > 0 ? (
              <ul className={styles.errorList}>
                {issueList.map((issue) => (
                  <li key={`${issue.path}-${issue.code}`}>
                    {issue.path ? `[${issue.path}] ` : ""}
                    {issue.message}
                    <span> （{issue.code}）</span>
                  </li>
                ))}
              </ul>
            ) : null}
          </p>
        </section>
      ) : null}

      {result ? (
        <section className={styles.block}>
          <h2 className={styles.blockTitle}>筛选结果</h2>

          <p className={styles.summary}>
            在 {result.universe_size} 只股票中，找到 {result.matched_count} 只符合条件的股票
            {result.truncated ? `（本次只展示前 ${result.returned_count} 只）` : ""}
          </p>

          {dataSource ? (
            <p className={styles.note} data-testid="screening-data-source">
              数据来源：{dataSource.provider}（{dataSource.kind}，is_live={String(dataSource.is_live)}）
              —— {dataSource.message}
            </p>
          ) : null}

          {result.matched_stocks.length === 0 ? (
            <p className={styles.hint}>没有股票满足全部条件。可以放宽阈值或减少条件。</p>
          ) : (
            <ul className={styles.stockList}>
              {result.matched_stocks.map((stock) => (
                <li key={stock.ts_code} className={styles.stockItem}>
                  <div className={styles.stockHeader}>
                    <span className={styles.stockName}>{stock.name}</span>
                    <span className={styles.stockCode}>{stock.ts_code}</span>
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
                          {" "}
                          （实际 {outcome.actual ?? "无数据"}）
                        </span>
                      </li>
                    ))}
                  </ul>
                </li>
              ))}
            </ul>
          )}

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
