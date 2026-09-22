"use client";

import type {
  ScreeningDataSourceInfo,
  ScreeningFieldDefinition,
  ScreeningFieldsResponse,
  ScreeningRunResult,
} from "@investbox/shared";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";

import {
  buildRule,
  createIdFactory,
  draftsFromRule,
  NO_VALUE_OPERATORS,
  partialDraftsFromRule,
  type DraftCondition,
} from "@/lib/screening-rule";
import {
  canRun,
  confirmAndRun,
  DEFAULT_UNIVERSE,
  describeRule,
  displayConditionLabel,
  flowStatusLabel,
  initialFlowState,
  isBusy,
  needsConfirmation,
  operatorLabel,
  PARSE_MISS_MESSAGE,
  requestParse,
  resultSummaryLines,
  runRule,
  screeningFlowReducer,
  UNIVERSE_LABELS,
  UNIVERSE_SHORT_LABELS,
  type RunOutcome,
} from "@/lib/screening-flow";
import {
  conditionGroups,
  DATA_STATUS_LABELS,
  describeResultState,
  EXAMPLE_PROMPTS,
  insufficientStocks,
  logicHint,
  matchedTable,
  NO_DATA_TEXT,
  resultNextStep,
  simplifyRule,
} from "@/lib/screening-view";

import styles from "./screening-builder.module.css";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:4000";

const nextId = createIdFactory();

/** 注入点：把全局 fetch 收成一个符合 `FetchLike` 的引用。 */
const fetchImpl = (input: string, init?: RequestInit): Promise<Response> => fetch(input, init);

/**
 * 选股页（Phase 4.2 起是 InvestBox 的核心产品页）。
 *
 * 一句话概括这个页面在做什么：
 *
 * > **我可以直接告诉它，我想找什么样的股票。**
 *
 * 所以视觉层级是「一句话 → AI 的理解 → 结果」，
 * 而不是把行情终端那套密集表格搬过来。四块内容：
 *
 * 1. 自然语言输入（含示例、股票池、解析）
 * 2. AI 理解的筛选条件（按分类成卡片；含 OR / NOT 时改用缩进表格）
 * 3. 结果（统计口径 + 命中表 + 逐条条件的通过情况）
 * 4. 手动条件编辑器（默认收起，由「修改条件」打开）
 *
 * 安全约束一个字都没动：`canRun` 仍然是「不确认就不执行」的唯一保证，
 * 「确认并筛选」直接复用 `parseResult.rule`，**不会**再问一次模型。
 *
 * Phase 4.3 的验收只动了「说给用户听的那一层」：把实现口径的词
 * （解析器 / 后端 / universe 标识）换成用户话、把三种结果状态在视觉上真正分开、
 * 让「当前结果用的是哪份规则」说得清楚。判定逻辑与请求路径没有变化。
 */
export function ScreeningBuilder() {
  const [meta, setMeta] = useState<ScreeningFieldsResponse | null>(null);
  const [metaError, setMetaError] = useState<string | null>(null);

  /** AI 流程：解析 → 确认 → 执行 */
  const [flow, dispatch] = useReducer(screeningFlowReducer, initialFlowState);
  /** 执行时使用的股票池；「确认并筛选」与手动筛选共用 */
  const [universe, setUniverse] = useState(DEFAULT_UNIVERSE);

  /** 手动条件编辑器（与 AI 流程互相独立，但共用结果区） */
  const [drafts, setDrafts] = useState<DraftCondition[]>([]);
  const [editorNotice, setEditorNotice] = useState<string | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);

  const editorRef = useRef<HTMLElement | null>(null);
  const resultRef = useRef<HTMLElement | null>(null);

  /**
   * 请求在途标记。
   *
   * 按钮已经由 `busy` 禁用了，但那要等 React 把状态更新渲染出来才生效；
   * 在极快的连点下，第二次点击可能在重渲染之前就进了处理器。
   * 这个 ref 是同步的，所以它是「一次确认只执行一次」真正的兜底。
   */
  const inFlight = useRef(false);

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
          setMetaError("暂时连不上筛选服务，条件编辑器需要服务启动后才能用。");
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  /* ------------------------------------------------------------ 执行 */

  /** 把一次执行的结果落到状态里。两条执行路径（确认筛选 / 手动筛选）共用。 */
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
        detail: "例如：ROE 大于 15，PE 低于 30。",
        code: null,
      });
      return;
    }

    // 上一次「修改条件」留下的提示是针对上一份规则的，重新理解之后就不成立了
    setEditorNotice(null);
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
   * 「确认并筛选」—— 唯一一条从 AI 解析结果走到执行的通路。
   *
   * 直接复用解析出来的那份 `rule`，**不会**再调一次解析：
   * 同一句话重复过模型可能得到不同规则，「我确认的到底是哪条」必须唯一。
   */
  const handleConfirmRun = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;

    try {
      // 先进入 running：按钮变「筛选中…」并被 `busy` 禁用
      dispatch({ type: "run_started", source: "parse" });
      applyRunOutcome(await confirmAndRun(fetchImpl, flow, { baseUrl: API_BASE_URL, universe }));
    } finally {
      inFlight.current = false;
    }
  }, [applyRunOutcome, flow, universe]);

  /** 打开条件编辑器并把解析结果填进去，方便在此基础上微调。 */
  const handleEditConditions = useCallback(() => {
    setEditorOpen(true);

    // 先按展示用的形态折叠掉没意义的单层嵌套，再尝试填入
    const rule = simplifyRule(flow.parseResult?.rule ?? null);

    const exact = draftsFromRule(rule, nextId);
    if (exact) {
      setEditorNotice(null);
      setDrafts(exact);
    } else {
      // 含「或」/「非」时无法无损填进扁平 AND 编辑器。
      // 不静默改写语义：能填的那部分照填，缺的部分如实说明。
      const partial = partialDraftsFromRule(rule, nextId);
      if (partial) {
        setDrafts(partial.drafts);
        setEditorNotice(
          `解析结果里有 ${partial.droppedGroups} 个「或 / 非」组合，编辑器只能表达扁平且关系，` +
            `已填入能表达的部分（${partial.drafts.length} 条）。` +
            `用「或 / 非」的那部分需要在这里手工补上，或直接点「确认并筛选」执行原规则。`,
        );
      } else {
        setEditorNotice(
          "解析结果的顶层逻辑不是「且」，编辑器只能表达扁平且关系，无法填入。" +
            "可以直接点「确认并筛选」执行原规则，或在这里手工搭一条新规则。",
        );
      }
    }

    requestAnimationFrame(() => {
      editorRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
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
    setDrafts((current) => current.map((draft) => (draft.id === id ? { ...draft, ...patch } : draft)));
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

  /**
   * 手动（或修改后）筛选。
   *
   * 这条路**完全不经过模型** —— 用户只是把 `ROE ≥ 15` 调成 `ROE ≥ 12` 时，
   * 没必要让 LLM 再理解一遍，多一次调用只会多一次「同样的输入得到不同规则」的机会。
   */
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
    dispatch({ type: "run_started", source: "editor" });
    applyRunOutcome(
      await runRule(fetchImpl, buildRule(drafts), { baseUrl: API_BASE_URL, universe }),
    );
  }, [applyRunOutcome, drafts, universe]);

  /* ------------------------------------------------------------ 派生展示 */

  const parsed = flow.parseResult;
  /**
   * 展示用的规则：把「逻辑相同的单层嵌套」折叠掉（`AND(AND(x))` → `AND(x)`）。
   * 纯粹为了少一层没意义的缩进。**执行时用的始终是 `parsed.rule` 原文**
   * （见 `handleConfirmRun` 走的 `confirmAndRun`），所以不存在「看到的和跑的不一致」。
   */
  const displayRule = useMemo(() => simplifyRule(parsed?.rule ?? null), [parsed]);
  const description = useMemo(() => describeRule(displayRule, fields), [displayRule, fields]);
  const groups = useMemo(() => conditionGroups(description), [description]);

  const result: ScreeningRunResult | null = flow.result;
  const table = useMemo(() => (result ? matchedTable(result) : null), [result]);
  const resultState = useMemo(() => (result ? describeResultState(result) : null), [result]);
  const insufficient = useMemo(() => (result ? insufficientStocks(result) : []), [result]);

  /** 「逻辑关系」那句话的后半句（含子分组时不能只说顶层逻辑） */
  const logicNote = useMemo(() => logicHint(description), [description]);

  /** 0 结果时该突出哪个按钮；有命中时为 null（两个都是次要动作） */
  const nextStep = resultState ? resultNextStep(resultState.kind) : null;

  /**
   * 结果算出来了，但用的不是上面那份 AI 理解 —— 用户在编辑器里改过条件。
   * 此时两处的阈值本来就不一样，必须说出来。
   */
  const editedBeforeRun = flow.runSource === "editor" && parsed !== null && result !== null;

  const dataSource: ScreeningDataSourceInfo | null =
    result?.data_source ?? meta?.data_source ?? null;

  /**
   * 每出来一份**新的**结果就把它滚进视野 —— 结果区是页面主体。
   *
   * 用 effect 而不是在请求回调里 `requestAnimationFrame`：结果区是条件渲染的，
   * 请求回来那一刻它还没挂载，RAF 的时机在 React 里也没有保证。
   * 拿引用比对「是不是新结果」，就不会因为别的原因重渲染而反复滚动。
   */
  const lastScrolled = useRef<ScreeningRunResult | null>(null);
  useEffect(() => {
    if (!result || result === lastScrolled.current) return;
    lastScrolled.current = result;
    resultRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [result]);

  return (
    <div className={styles.container}>
      {/* ============================================ 1. 自然语言输入区 */}
      <section className={styles.hero}>
        <div className={styles.heroHead}>
          <h2 className={styles.heroTitle}>你想找什么样的股票？</h2>
          <span className={styles.statusBadge} data-testid="screening-flow-status">
            {flowStatusLabel(flow)}
          </span>
        </div>

        <textarea
          className={`${styles.input} ${styles.textarea} ${styles.heroInput}`}
          value={flow.text}
          onChange={(event) => dispatch({ type: "text_changed", text: event.target.value })}
          onKeyDown={(event) => {
            // Cmd/Ctrl + Enter 直接解析，长句子输入时不用去够按钮
            if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
              event.preventDefault();
              void handleParse();
            }
          }}
          aria-label="自然语言筛选描述"
          rows={2}
          placeholder="例如：ROE 大于 15，PE 低于 30"
        />

        <div className={styles.examples} data-testid="screening-examples">
          <span className={styles.examplesLabel}>试试：</span>
          {EXAMPLE_PROMPTS.map((prompt) => (
            <button
              key={prompt}
              type="button"
              className={styles.exampleChip}
              onClick={() => dispatch({ type: "text_changed", text: prompt })}
            >
              {prompt}
            </button>
          ))}
        </div>

        <div className={styles.actions}>
          <button
            type="button"
            className={`${styles.button} ${styles.primary}`}
            onClick={() => void handleParse()}
            disabled={flow.status === "parsing"}
            data-testid="screening-parse-submit"
          >
            <span>{flow.status === "parsing" ? "正在理解你的条件…" : "解析筛选条件"}</span>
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
        <section
          className={`${styles.hero} ${styles.aiCard}`}
          data-testid="screening-ai-conditions"
        >
          <div className={styles.heroHead}>
            <h2 className={styles.heroTitle}>AI 理解的筛选条件</h2>
          </div>

          {description ? (
            <>
              {groups ? (
                <div className={styles.groupGrid}>
                  {groups.map((group) => (
                    <div
                      key={group.label}
                      className={styles.groupCard}
                      data-testid="screening-condition-group"
                    >
                      <span className={styles.groupCardTitle}>{group.label}</span>
                      <ul className={styles.groupCardList}>
                        {group.rows.map((row, index) => (
                          <li
                            key={`${row.fieldName}-${row.operator}-${row.value}-${index}`}
                            className={styles.groupCardItem}
                          >
                            <span className={styles.groupCardField}>{row.label}</span>
                            <span className={styles.groupCardOp}>{row.operator}</span>
                            <span className={styles.groupCardValue}>{row.value}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </div>
              ) : (
                /* 含 OR / NOT / 嵌套：只能按层级展示，摊平会改变语义 */
                <table className={`${styles.conditionTable} ${styles.table}`}>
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
                          {row.connector ? <span className={styles.connector}>{row.connector}</span> : null}
                          {row.label}
                        </td>
                        <td>{row.operator}</td>
                        <td>{row.value}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}

              <p className={styles.logicLine}>
                逻辑关系：<strong>{description.logic}</strong>
                <span className={styles.logicHint}>{logicNote}</span>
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
                    <span>你说的是「{item.phrase}」</span>
                    <span>→ {displayConditionLabel(item.applied_as)}</span>
                    <span
                      className={item.requires_confirmation ? styles.badgeConfirm : styles.badgeLiteral}
                    >
                      {item.requires_confirmation ? "默认假设 · 请确认" : "字面理解"}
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
              {editedBeforeRun ? (
                <p className={styles.notice} data-testid="screening-edited-notice">
                  你在下面的条件编辑器里改过条件，这次结果用的是<strong>修改后</strong>的条件
                  （见结果表表头）；上面这份是这句话最初被理解成的样子。
                </p>
              ) : null}

              {needsConfirmation(flow) ? (
                <p className={styles.confirmHint} data-testid="screening-confirm-hint">
                  以上是 AI 对这句话的理解，<strong>还没有执行任何筛选</strong>。
                  如果少了你想说的条件，点「修改条件」手动补上；确认无误再点「确认并筛选」。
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
                  <span>{flow.status === "running" ? "筛选中…" : "确认并筛选"}</span>
                </button>
                <button
                  type="button"
                  className={styles.button}
                  onClick={handleEditConditions}
                  data-testid="screening-edit-conditions"
                >
                  修改条件
                </button>
              </div>
            </>
          ) : null}
        </section>
      ) : null}

      {/* ============================================ 3. 结果区（执行后成为页面主体） */}
      {result && resultState && table ? (
        <section
          className={styles.hero}
          data-testid="screening-result"
          ref={resultRef}
          aria-busy={flow.status === "running"}
        >
          <div className={styles.heroHead}>
            <h2 className={styles.heroTitle}>筛选结果</h2>
            <span className={styles.parserBadge}>
              {UNIVERSE_SHORT_LABELS[result.universe] ?? result.universe}
            </span>
          </div>

          {/* 重新筛选期间旧结果还在屏幕上，必须说清楚它是不是新的 */}
          {flow.status === "running" ? (
            <p className={styles.runningNote} data-testid="screening-result-stale">
              正在按新条件重新筛选，下面是上一次的结果…
            </p>
          ) : null}

          <div
            className={`${styles.banner} ${styles[`banner_${resultState.kind}`]}`}
            data-testid="screening-result-banner"
            data-state={resultState.kind}
          >
            <p className={styles.bannerTitle}>{resultState.title}</p>
            {resultState.hint ? <p className={styles.bannerHint}>{resultState.hint}</p> : null}
            {resultState.partialNote ? (
              <p className={styles.bannerHint} data-testid="screening-partial-note">
                {resultState.partialNote}
              </p>
            ) : null}
          </div>

          <dl className={styles.summaryGrid}>
            {resultSummaryLines(result).map((line) => (
              <div key={line.label} className={styles.summaryItem}>
                <dt>{line.label}</dt>
                <dd>{line.value}</dd>
              </div>
            ))}
          </dl>

          {result.truncated ? (
            <p className={styles.note}>
              命中的股票超过单次返回上限，本次只列出前 {result.returned_count} 只。
            </p>
          ) : null}

          {table.rows.length > 0 ? (
            <>
              <h3 className={styles.sectionLabel}>命中股票</h3>
              <div className={styles.tableWrap}>
                <table className={styles.table} data-testid="screening-result-table">
                  <thead>
                    <tr>
                      <th className={styles.stockColumn}>股票</th>
                      {table.columns.map((column) => (
                        <th key={column.path} className={styles.valueColumn}>
                          {column.label}
                        </th>
                      ))}
                      <th className={styles.verdictColumn}>结果</th>
                    </tr>
                  </thead>
                  <tbody>
                    {table.rows.map((row) => (
                      <tr key={row.ts_code}>
                        <td className={styles.stockColumn}>
                          <span className={styles.stockName}>{row.name}</span>
                          <span className={styles.stockCode}>{row.ts_code}</span>
                        </td>
                        {row.cells.map((cell, index) => (
                          <td
                            key={table.columns[index].path}
                            className={`${styles.valueColumn} ${
                              cell.missing
                                ? styles.cellMissing
                                : cell.passed
                                  ? styles.cellPass
                                  : styles.cellFail
                            }`}
                          >
                            <span className={styles.cellValue}>{cell.text}</span>
                            <span className={styles.cellMark}>
                              {cell.missing ? "—" : cell.passed ? "✓" : "✗"}
                            </span>
                          </td>
                        ))}
                        <td className={styles.verdictColumn}>
                          {row.data_status === "evaluated" ? (
                            <span className={styles.verdictPass}>符合</span>
                          ) : (
                            <span className={styles.stockStatus}>
                              {DATA_STATUS_LABELS[row.data_status]}
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className={styles.tableLegend}>
                表头就是筛选条件（与上方「AI 理解的筛选条件」一一对应），
                单元格是系统算出的实际值。{`${NO_DATA_TEXT} 表示该标的没有这个值，缺失部分按不满足处理。`}
              </p>
            </>
          ) : null}

          {result.rule_statistics.length > 0 ? (
            <>
              <h3 className={styles.sectionLabel}>每条条件的通过情况</h3>
              <ul className={styles.statistics}>
                {result.rule_statistics.map((stat) => (
                  <li key={stat.path} className={styles.statRow}>
                    <span>{displayConditionLabel(stat.label)}</span>
                    <span className={styles.statCounts}>
                      通过 {stat.passed_count} / 不通过 {stat.failed_count}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}

          <details className={styles.disclosure}>
            <summary className={styles.disclosureSummary}>数据覆盖情况</summary>
            <div className={styles.disclosureBody}>
              {dataSource ? (
                <p className={styles.note} data-testid="screening-data-source">
                  数据来源：{dataSource.provider}
                  {dataSource.is_live ? "（实时数据）" : "（非实时 / 样本数据）"}——{" "}
                  {dataSource.message}
                </p>
              ) : null}

              {insufficient.length > 0 ? (
                <p className={styles.note}>
                  <strong>数据不足（{insufficient.length} 只）</strong>
                  ：有行情但部分指标算不出来，缺失部分按不满足处理 ——
                  {insufficient
                    .slice(0, 12)
                    .map((item) => item.name)
                    .join("、")}
                  {insufficient.length > 12 ? " 等" : ""}
                </p>
              ) : null}

              {result.unavailable_stocks.length > 0 ? (
                <p className={styles.note}>
                  <strong>数据不可用（{result.unavailable_stocks.length} 只）</strong>
                  ：完全没有取到数据，未参与判断 ——
                  {result.unavailable_stocks
                    .slice(0, 12)
                    .map((item) => item.name)
                    .join("、")}
                  {result.unavailable_stocks.length > 12 ? " 等" : ""}
                </p>
              ) : null}

              {insufficient.length === 0 && result.unavailable_stocks.length === 0 ? (
                <p className={styles.note}>股票池里所有标的都拿到了所需数据，结果覆盖完整。</p>
              ) : null}
            </div>
          </details>

          <div className={styles.actions}>
            <button
              type="button"
              className={`${styles.button} ${nextStep === "edit" ? styles.primary : ""}`}
              onClick={handleEditConditions}
              data-testid="screening-edit-conditions-from-result"
            >
              <span>修改条件</span>
            </button>
            {canRun(flow) ? (
              <button
                type="button"
                className={`${styles.button} ${nextStep === "retry" ? styles.primary : ""}`}
                onClick={() => void handleConfirmRun()}
                disabled={busy}
              >
                <span>用原条件再筛一次</span>
              </button>
            ) : null}
          </div>

          <p className={styles.note}>
            筛选只回答「是否满足你明确给出的条件」，当前阶段不做任何综合评分、排序权重或投资建议。
          </p>
        </section>
      ) : null}

      {/* ============================================ 4. 条件编辑器（默认收起） */}
      <section className={styles.editor} data-testid="screening-editor" ref={editorRef}>
        <button
          type="button"
          className={styles.editorToggle}
          onClick={() => setEditorOpen((open) => !open)}
          aria-expanded={editorOpen}
        >
          <span>{editorOpen ? "收起条件编辑器" : "手动调整条件（可选）"}</span>
          <span className={styles.editorToggleMark}>{editorOpen ? "−" : "+"}</span>
        </button>

        {editorOpen ? (
          <div className={styles.editorBody}>
            {metaError ? (
              <p className={styles.error} role="alert">
                {metaError}
              </p>
            ) : null}

            {editorNotice ? (
              <p className={styles.notice} data-testid="screening-editor-notice">
                {editorNotice}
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
                          {operatorLabel(operator)}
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
                onClick={() => void handleRunDrafts()}
                disabled={busy}
                data-testid="screening-run-drafts"
              >
                <span>
                  {flow.status === "running"
                    ? "筛选中…"
                    : result
                      ? "重新筛选"
                      : "开始筛选"}
                </span>
              </button>
            </div>

            <p className={styles.note}>
              这里的条件会直接执行，<strong>不经过模型</strong> —— 改个阈值不需要再让 AI 理解一遍。
            </p>
          </div>
        ) : null}
      </section>
    </div>
  );
}
