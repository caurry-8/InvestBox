"use client";

import type {
  ScreeningDataSourceInfo,
  ScreeningFieldDefinition,
  ScreeningFieldsResponse,
  ScreeningRunResult,
} from "@investbox/shared";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { copyStockCodes } from "@/lib/screening-clipboard";

import {
  buildManualRule,
  BOARD_OPTIONS,
  MARKET_BOARDS,
  manualFields,
  manualOperators,
  toggleBoard,
  validateBoards,
  validateManualFields,
  type MarketBoard,
  changeDraftOperator,
  crossReferenceOptions,
  createManualDraft,
  createIdFactory,
  draftsFromRule,
  isCrossOperator,
  isConsecutiveOperator,
  MANUAL_UNIVERSE,
  MAX_LOOKBACK_DAYS,
  MA_FIELDS,
  preferredOperator,
  supportsFieldComparison,
  supportsCrossWindow,
  validateDraftWindows,
  NO_VALUE_OPERATORS,
  partialDraftsFromRule,
  toValue,
  type DraftCondition,
} from "@/lib/screening-rule";
import {
  leafAtPath,
  replaceLeaf,
  verifyRunAgainstRule,
} from "@/lib/screening-path";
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
  SELECTABLE_UNIVERSES,
  TECHNICAL_LABELS,
  type RunOutcome,
} from "@/lib/screening-flow";
import {
  assumptionEditorRows,
  conditionGroups,
  DATA_STATUS_LABELS,
  describeResultState,
  EXAMPLE_PROMPTS,
  hasCompleteCoverage,
  insufficientStocks,
  interpretationRowText,
  interpretationValueText,
  logicHint,
  matchedTable,
  nextSort,
  NO_DATA_TEXT,
  resultNextStep,
  simplifyRule,
  sortableColumnPaths,
  sortResultTable,
  type ResultSort,
} from "@/lib/screening-view";

import styles from "./screening-builder.module.css";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:4000";

const nextId = createIdFactory();

/** 注入点：把全局 fetch 收成一个符合 `FetchLike` 的引用。 */
const fetchImpl = (input: string, init?: RequestInit): Promise<Response> => fetch(input, init);

/**
 * 选股页 —— InvestBox 的核心产品页。
 *
 * 一句话概括这个页面在做什么：
 *
 * > **选择指标和条件，一键筛选。**
 *
 * 1. 手动条件编辑器（默认展开，主要入口）
 * 2. AI 理解的筛选条件（按分类成卡片；含 OR / NOT 时改用缩进表格）
 * 3. 结果（统计口径 + 命中表 + 逐条条件的通过情况）
 * 4. 自然语言输入保留为辅助入口；不改变已有解析和条件组合语义。
 *
 * 安全约束一个字都没动：`canRun` 仍然是「不确认就不执行」的唯一保证，
 * 「确认并筛选」直接复用 `parseResult.rule`，**不会**再问一次模型。
 *
 * AI 理解区里的数值条件**可以直接改**：改的是 `activeRule` 里那一个叶子
 * （`parseResult` 一动不动），改完不自动跑，点了「重新筛选」才发一次
 * `/screening/run` —— 连着改几个条件也只跑一次。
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
  const [editorOpen, setEditorOpen] = useState(true);
  const [board, setBoard] = useState<MarketBoard[]>([...MARKET_BOARDS]);
  const [manualLogic, setManualLogic] = useState<"and" | "or">("and");

  /**
   * AI 理解区里「正在输入但还没成为合法数字」的文本。
   *
   * 正常路径上输入框直接反映 `activeRule` 的值；只有用户敲了「12.」这种
   * 中间态（或者干脆敲了字母）时才需要临时存一下 —— 否则受控输入会
   * 把用户正在打的字吃掉。这类内容**不会**进 `activeRule`，
   * 而且会禁用「重新筛选」，避免拿着旧值跑出和他的输入无关的结果。
   */
  const [valueDrafts, setValueDrafts] = useState<Record<string, string>>({});

  /**
   * 正在就地把数值改成输入框的那一行（`row.key`）；没有在编辑时为 null。
   *
   * 为什么不是「永远显示一个输入框」：输入框里的值是**表单状态**，
   * 不属于页面的文本内容 —— 选中复制、读屏、任何按文本取值的检查都读不到它。
   * 于是「涨跌幅 > 3%」在文本层面会变成「涨跌幅 > %」，一个孤零零的百分号
   * 挂在操作符后面，看上去就像数值丢了。
   *
   * 所以默认按**纯文本**渲染「字段 操作符 数值+单位」，
   * 只有用户真的要改这一行时（点它 / 键盘激活它）才在原位换成输入框。
   * 编辑能力一点没少，只是不再让数值只活在输入框里。
   */
  const [editingKey, setEditingKey] = useState<string | null>(null);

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
  const selectableFields = useMemo(() => manualFields(fields), [fields]);
  const manualError = validateBoards(board) ?? validateManualFields(drafts, fields)
    ?? validateDraftWindows(drafts, meta?.crossing_window_max_days ?? 1);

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

        const draft = createManualDraft(payload.fields, nextId());
        if (draft) setDrafts([draft]);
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
        detail: "例如：涨幅大于 3% 且换手率大于 5%。",
        code: null,
      });
      return;
    }

    // 上一次「修改条件」留下的提示是针对上一份规则的，重新理解之后就不成立了
    setEditorNotice(null);
    // 上一份规则上的输入草稿同理
    setValueDrafts({});
    // 行标识就是叶子的 path（`conditions[0]`），换一份规则会**重名** ——
    // 不在这里收起来的话，新解析出来的那一行会莫名其妙地直接处于编辑态
    setEditingKey(null);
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
   * 「确认并筛选 / 重新筛选」—— 唯一一条从 AI 理解结果走到执行的通路。
   *
   * 执行的是 `flow.activeRule`：默认就是解析出来的那份，
   * 用户直接改过阈值时是改动后的版本。两种情况都**不会**再调一次解析 ——
   * 同一句话重复过模型可能得到不同规则，「我确认的到底是哪条」必须唯一。
   */
  const handleConfirmRun = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;

    try {
      // 先进入 running：按钮变「筛选中…」并被 `busy` 禁用
      // 来源决定结果区怎么解释「这次跑的是哪一份」
      dispatch({ type: "run_started", source: flow.ruleEdited ? "assumption" : "parse" });
      applyRunOutcome(await confirmAndRun(fetchImpl, flow, { baseUrl: API_BASE_URL, universe }));
    } finally {
      inFlight.current = false;
    }
  }, [applyRunOutcome, flow, universe]);

  /**
   * 直接改「AI 理解出的那个阈值」。
   *
   * 只做一件事：把 `activeRule` 里那一个叶子换掉（`replaceLeaf` 是纯函数，
   * 原规则不动）。**不请求任何接口** —— 连续改几个条件也只在点「重新筛选」时
   * 跑一次 `/screening/run`，更不会再去问一次模型。
   *
   * 输入不是合法数字时（还在打「1.」、或者填了字母）只留在本地草稿里，
   * 不写进 `activeRule`，并让「重新筛选」暂时不可点。
   */
  const handleAssumptionChange = useCallback(
    (path: string, key: string, raw: string) => {
      setValueDrafts((current) => ({ ...current, [key]: raw }));

      const parsed = toValue(raw);
      if (typeof parsed !== "number" || !Number.isFinite(parsed)) return;

      const next = replaceLeaf(flow.activeRule, path, { value: parsed });
      if (!next) return;

      dispatch({ type: "rule_replaced", rule: next });
    },
    [flow.activeRule],
  );

  /** 输入框失焦且内容不合法时，把草稿丢掉，让输入框回到真正会被执行的值。 */
  const handleAssumptionBlur = useCallback(
    (key: string, raw: string) => {
      const parsed = toValue(raw);
      if (typeof parsed === "number" && Number.isFinite(parsed)) return;
      setValueDrafts((current) => {
        const next = { ...current };
        delete next[key];
        return next;
      });
    },
    [],
  );

  /** 打开条件编辑器并把**当前要执行的那份规则**填进去，方便在此基础上微调。 */
  const handleEditConditions = useCallback(() => {
    setEditorOpen(true);

    // 先按展示用的形态折叠掉没意义的单层嵌套，再尝试填入。
    // 用 activeRule 而不是 parseResult.rule：用户在上面改过阈值的话，
    // 编辑器里应当看到他改后的值，而不是 AI 最初的理解。
    const rule = simplifyRule(flow.activeRule);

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
  }, [flow.activeRule]);

  /* ------------------------------------------------------------ 手动编辑 */

  const addDraft = useCallback(() => {
    const draft = createManualDraft(fields, nextId());
    if (draft) setDrafts((current) => [...current, draft]);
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
        operator: definition ? preferredOperator(definition) : ">=",
        value: definition && isCrossOperator(preferredOperator(definition))
          ? crossReferenceOptions(fieldName, preferredOperator(definition))[0] ?? "" : "",
        value2: "",
        lookbackDays: undefined,
        consecutiveDays: undefined,
        valueKind: undefined,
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
    if (manualError) {
      dispatch({ type: "run_failed", title: manualError, detail: "", code: null, issues: [] });
      return;
    }

    setEditorNotice(null);
    dispatch({ type: "run_started", source: "editor" });
    applyRunOutcome(
      await runRule(fetchImpl, buildManualRule(drafts, board, manualLogic), {
        baseUrl: API_BASE_URL, universe: MANUAL_UNIVERSE,
      }),
    );
  }, [applyRunOutcome, drafts, board, manualLogic, manualError]);

  /* ------------------------------------------------------------ 派生展示 */

  const parsed = flow.parseResult;
  const result: ScreeningRunResult | null = flow.result;

  /**
   * 展示用的规则：把「逻辑相同的单层嵌套」折叠掉（`AND(AND(x))` → `AND(x)`）。
   * 纯粹为了少一层没意义的缩进。
   *
   * **它来自 `activeRule`（要执行的那份），不是 `parseResult.rule`** ——
   * 用户在上面把 15 改成 12 之后，条件区显示的必须是将要执行的值，
   * 否则又回到「看到的和跑的不是一回事」。AI 的原始理解由解读行的
   * 「原 15」对照保留，不靠这份展示。
   *
   * 注意这里只做**渲染**：任何 path / 节点定位都走 `activeRule` 原文
   * （`simplifyRule` 会折叠层级、改变 index，拿它算 path 会定位错节点）。
   */
  const displayRule = useMemo(() => simplifyRule(flow.activeRule), [flow.activeRule]);
  const description = useMemo(() => describeRule(displayRule, fields), [displayRule, fields]);
  const groups = useMemo(() => conditionGroups(description), [description]);

  /**
   * 本地 path 与后端实际执行的 path 的交叉校验（编辑安全网）。
   *
   * 「用户改的叶子 == 后端执行的叶子」这句话不能只靠约定自证：
   * `/screening/run` 会把每个叶子条件的 path 原样带回来，比一次就知道
   * 本地定位可不可信。对不上就整体关掉编辑，绝不让人对着错的定位改数字。
   *
   * 只在「当场这份结果确实出自当前 activeRule」时才校验 —— 判断逻辑
   * 与「为什么不该用上一句话的 path 去校验」都写在 `verifyRunAgainstRule` 里。
   */
  const pathCheck = verifyRunAgainstRule(flow.activeRule, flow.lastRunRule, result);
  const editingEnabled = pathCheck?.ok ?? true;

  /** AI 理解区的可编辑阈值行 */
  const assumptionRows = useMemo(
    () =>
      assumptionEditorRows({
        interpretations: parsed?.interpretations ?? [],
        activeRule: flow.activeRule,
        originalRule: parsed?.rule ?? null,
        fields,
        editingEnabled,
      }),
    [parsed, flow.activeRule, fields, editingEnabled],
  );

  /** 有输入框里还不是合法数字 —— 此时不允许发起筛选 */
  const hasInvalidDraft = Object.entries(valueDrafts).some(([, raw]) => {
    const value = toValue(raw);
    return typeof value !== "number" || !Number.isFinite(value);
  });
  const editedCount = assumptionRows.filter((row) => row.edited).length;

  const table = useMemo(() => (result ? matchedTable(result, fields) : null), [result, fields]);
  const resultState = useMemo(() => (result ? describeResultState(result) : null), [result]);
  const insufficient = useMemo(() => (result ? insufficientStocks(result) : []), [result]);

  /**
   * 结果表的排序状态。`null` = 后端返回的默认顺序。
   *
   * 排序**只作用于已经拿到手的那批命中结果** —— 不重新请求、不重跑筛选、
   * 不改任何条件判断，也不改命中数量。
   *
   * 状态里连「它属于哪一份结果」一起记：换了一份结果，排序就自动失效，
   * 而不必用 effect 把它 setState 回 null —— 那样既多一轮渲染，
   * 又把「effect 与结果到达的先后」变成一个容易写错的时序问题。
   */
  const [sortState, setSortState] = useState<{
    forResult: ScreeningRunResult | null;
    sort: ResultSort | null;
  }>({ forResult: null, sort: null });

  const resultSort = sortState.forResult === result ? sortState.sort : null;

  const sortablePaths = useMemo(
    () => (table ? sortableColumnPaths(table) : new Set<string>()),
    [table],
  );

  const sortedTable = useMemo(
    () => (table ? sortResultTable(table, resultSort) : null),
    [table, resultSort],
  );

  const [copying, setCopying] = useState(false);
  const [copyNotice, setCopyNotice] = useState<{
    forResult: ScreeningRunResult | null; message: string;
  } | null>(null);

  const handleCopyCodes = async () => {
    if (copying) return;
    setCopying(true);
    try {
      const count = await copyStockCodes(sortedTable?.rows ?? [], async (text) => {
        if (!navigator.clipboard?.writeText) throw new Error("clipboard unavailable");
        await navigator.clipboard.writeText(text);
      });
      setCopyNotice({ forResult: result, message: count ? `已复制 ${count} 只股票代码` : "暂无可复制的股票" });
    } catch (error) {
      setCopyNotice({ forResult: result, message: error instanceof Error && error.message.includes("非标准")
        ? error.message : "复制失败，请允许剪贴板访问后重试。" });
    } finally {
      setCopying(false);
    }
  };

  /** 点表头：高→低 → 低→高 → 恢复默认（规则在 `nextSort` 里，可单测）。 */
  const handleSort = useCallback(
    (path: string) => {
      setSortState((current) => ({
        forResult: result,
        sort: nextSort(current.forResult === result ? current.sort : null, path),
      }));
    },
    [result],
  );

  /** 「逻辑关系」那句话的后半句（含子分组时不能只说顶层逻辑） */
  const logicNote = useMemo(() => logicHint(description), [description]);

  /** 0 结果时该突出哪个按钮；有命中时为 null（两个都是次要动作） */
  const nextStep = resultState ? resultNextStep(resultState) : null;

  /**
   * 结果算出来了，但用的不是上面那份 AI 理解 —— 用户在编辑器里改过条件，
   * 或者直接改过阈值。此时两处的阈值本来就不一样，必须说出来。
   */
  const editedBeforeRun =
    result !== null && parsed !== null && (flow.runSource === "editor" || flow.runSource === "assumption");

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
      {/* ============================================ 1. 手动条件筛选（主要入口） */}
      <section className={styles.editor} data-testid="screening-editor" ref={editorRef}>
        <button
          type="button"
          className={styles.editorToggle}
          onClick={() => setEditorOpen((open) => !open)}
          aria-expanded={editorOpen}
        >
          <span>手动条件筛选</span>
          <span className={styles.editorToggleMark}>{editorOpen ? "−" : "+"}</span>
        </button>

        {editorOpen ? (
          <div className={styles.editorBody}>
          <div className={styles.boardSection} role="group" aria-label="市场板块">
            <span className={styles.inlineLabel}>市场板块</span>
            <div className={styles.boardButtons}>
              {MARKET_BOARDS.map((name) => (
                <button key={name} type="button" className={styles.boardButton}
                  aria-pressed={board.includes(name)}
                  onClick={() => setBoard((current) => toggleBoard(current, name))}>
                  {BOARD_OPTIONS[name]}{board.includes(name) ? <span aria-hidden="true"> ✓</span> : null}
                </button>
              ))}
              <button type="button" className={styles.button} onClick={() => setBoard([...MARKET_BOARDS])}>全选</button>
              <button type="button" className={styles.button} onClick={() => setBoard([])}>清空</button>
            </div>
          </div>
            <p className={styles.note}>多个板块合并筛选，全选表示不限板块。已选：{board.length ? board.map((name) => BOARD_OPTIONS[name]).join("、") : "尚未选择"}。</p>
            <label className={styles.inlineField}>
              <span className={styles.inlineLabel}>技术条件</span>
              <select className={styles.select} aria-label="技术条件组合" value={manualLogic}
                onChange={(event) => setManualLogic(event.target.value as "and" | "or")}>
                <option value="and">全部满足（且）</option>
                <option value="or">任意一条满足（或）</option>
              </select>
            </label>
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
                const allowedOperators = definition ? manualOperators(definition) : [];
                const isRange = draft.operator === "between";
                const isCross = isCrossOperator(draft.operator);
                const isConsecutive = isConsecutiveOperator(draft.operator);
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
                      {!selectableFields.some((field) => field.name === draft.field) ? (
                        <option value={draft.field} disabled>原条件暂不可用，请更换</option>
                      ) : null}
                      {selectableFields.map((field) => (
                        <option key={field.name} value={field.name}>
                          {field.label}
                        </option>
                      ))}
                    </select>

                    <select
                      className={`${styles.select} ${styles.opSelect}`}
                      value={draft.operator}
                      onChange={(event) => updateDraft(
                        draft.id, changeDraftOperator(draft, event.target.value),
                      )}
                      aria-label={`条件 ${index + 1} 比较符`}
                    >
                      {!allowedOperators.includes(draft.operator) ? (
                        <option value={draft.operator} disabled>原关系请重新选择</option>
                      ) : null}
                      {allowedOperators.map((operator) => (
                        <option key={operator} value={operator}>
                          {operatorLabel(operator)}
                        </option>
                      ))}
                    </select>

                    {supportsFieldComparison(draft) ? (
                      <select
                        className={styles.select}
                        aria-label={`条件 ${index + 1} 比较对象类型`}
                        value={draft.valueKind ?? "number"}
                        onChange={(event) => updateDraft(draft.id, {
                          valueKind: event.target.value === "field" ? "field" : undefined,
                          value: event.target.value === "field" ? crossReferenceOptions(draft.field)[0] ?? "" : "",
                        })}
                      >
                        <option value="number">数值</option>
                        <option value="field">另一条均线</option>
                      </select>
                    ) : null}

                    {isCross || isConsecutive || (supportsFieldComparison(draft) && draft.valueKind === "field") ? (
                      <select
                        className={`${styles.select} ${styles.valueInput}`}
                        value={draft.value}
                        onChange={(event) => updateDraft(draft.id, { value: event.target.value })}
                        aria-label={`条件 ${index + 1} 比较对象`}
                      >
                        <option value="" disabled>选择比较对象</option>
                        {(isCross || isConsecutive ? crossReferenceOptions(draft.field, draft.operator) : [...MA_FIELDS]).map((name) => (
                          <option key={name} value={name}>{fieldByName.get(name)?.label ?? name.toUpperCase()}</option>
                        ))}
                      </select>
                    ) : draft.field === "macd_signal" ? (
                      <select
                        className={`${styles.select} ${styles.valueInput}`}
                        value={draft.value}
                        onChange={(event) => updateDraft(draft.id, { value: event.target.value })}
                        aria-label={`条件 ${index + 1} MACD 事件`}
                      >
                        <option value="" disabled>选择 MACD 事件</option>
                        <option value="golden_cross">{TECHNICAL_LABELS.golden_cross}</option>
                        <option value="death_cross">{TECHNICAL_LABELS.death_cross}</option>
                        <option value="none">最新日未交叉</option>
                      </select>
                    ) : needsValue && definition?.allowed_values.length ? (
                      <select
                        className={`${styles.select} ${styles.valueInput}`}
                        value={draft.value}
                        onChange={(event) => updateDraft(draft.id, { value: event.target.value })}
                        aria-label={`条件 ${index + 1} 状态`}
                      >
                        <option value="" disabled>选择状态</option>
                        {definition.allowed_values.map((value) => (
                          <option key={value} value={value}>{TECHNICAL_LABELS[value] ?? value}</option>
                        ))}
                      </select>
                    ) : needsValue ? (
                      <input
                        className={`${styles.input} ${styles.valueInput}`}
                        value={draft.value}
                        onChange={(event) => updateDraft(draft.id, { value: event.target.value })}
                        aria-label={`条件 ${index + 1} 数值`}
                        placeholder="数值"
                      />
                    ) : null}

                    {isConsecutive ? (
                      <label className={styles.inlineField}>
                        <span className={styles.inlineLabel}>连续</span>
                        <input
                          className={`${styles.input} ${styles.windowInput}`}
                          type="number" min={1} max={MAX_LOOKBACK_DAYS} step={1} required
                          value={draft.consecutiveDays ?? "3"}
                          onChange={(event) => updateDraft(draft.id, { consecutiveDays: event.target.value })}
                          aria-label={`条件 ${index + 1} 连续有效交易日数`}
                        />
                        <span className={styles.inlineLabel}>个有效交易日均满足</span>
                      </label>
                    ) : null}
                    {supportsCrossWindow(draft) && meta?.crossing_window_max_days ? (
                      <label className={styles.inlineField}>
                        <span className={styles.inlineLabel}>最近</span>
                        <input
                          className={`${styles.input} ${styles.windowInput}`}
                          type="number" min={1} max={MAX_LOOKBACK_DAYS} step={1} required
                          value={draft.lookbackDays ?? "1"}
                          onChange={(event) => updateDraft(draft.id, { lookbackDays: event.target.value })}
                          aria-label={`条件 ${index + 1} 最近有效交易日数`}
                        />
                        <span className={styles.inlineLabel}>个交易日</span>
                      </label>
                    ) : supportsCrossWindow(draft) ? (
                      <span className={styles.hint}>最新有效交易日（多日窗口暂不可用）</span>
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

            {manualError ? (
              <p className={styles.error} role="alert" data-testid="screening-window-error">
                {manualError}
              </p>
            ) : null}
            <div className={styles.actions}>
              <button type="button" className={styles.button} onClick={addDraft}>
                + 添加条件
              </button>
              <button
                type="button"
                className={`${styles.button} ${styles.primary}`}
                onClick={() => void handleRunDrafts()}
                disabled={busy || !!manualError || !meta}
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
              市场板块限定筛选范围，技术条件按所选的“且 / 或”组合。上穿 / 下穿表示发生交叉，窗口内任一天发生即命中。
              “今日”指各股票最新有效行情日；最近 N 个交易日按该股票实际日 K 线计算，最多 20 日。
              部分日期无法判断时会提示指标不全，不能据此确认不符合条件。
            </p>
          </div>
        ) : null}
      </section>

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

      <details className={styles.disclosure}>
        <summary className={styles.disclosureSummary}>用一句话描述条件（AI 辅助）</summary>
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
          placeholder="例如：涨幅大于 3% 且换手率大于 5%"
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
            <span className={styles.inlineLabel}>AI 筛选范围</span>
            <select className={styles.select} value={universe} aria-label="AI 筛选股票池"
              onChange={(event) => setUniverse(event.target.value)}>
              {SELECTABLE_UNIVERSES.map((name) => (
                <option key={name} value={name}>{UNIVERSE_LABELS[name]}</option>
              ))}
            </select>
          </label>
        </div>


      </section>

      </details>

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

          {assumptionRows.length > 0 ? (
            <>
              <h3 className={styles.sectionLabel}>可以直接改数值</h3>
              <ul className={styles.interpretations} data-testid="screening-interpretations">
                {assumptionRows.map((row) => {
                  const draft = valueDrafts[row.key];
                  const shown = draft ?? row.valueText;
                  const invalid =
                    draft !== undefined &&
                    (() => {
                      const value = toValue(draft);
                      return typeof value !== "number" || !Number.isFinite(value);
                    })();

                  return (
                    <li
                      key={row.key}
                      className={`${styles.interpretation} ${row.edited ? styles.interpretationEdited : ""}`}
                      data-testid="screening-interpretation"
                    >
                      <div className={styles.interpretationHead}>
                        <span>你说的是「{row.phrase}」</span>

                        {row.editable && row.path ? (
                          /* 可编辑：默认是**纯文本**的「字段 操作符 数值+单位」，
                             点它才在原位换成输入框（原因见 `editingKey` 的说明）。
                             改的始终是 activeRule 里那一个叶子。 */
                          <span className={styles.interpretationEdit}>
                            <span aria-hidden="true">→</span>
                            {editingKey === row.key ? (
                              <>
                                <span className={styles.interpretationField}>{row.fieldLabel}</span>
                                <span className={styles.groupCardOp}>{row.operatorText}</span>
                                <span className={styles.interpretationValueToken}>
                                  <input
                                    className={`${styles.input} ${styles.assumptionInput} ${
                                      invalid ? styles.assumptionInputInvalid : ""
                                    }`}
                                    value={shown}
                                    inputMode="decimal"
                                    autoFocus
                                    aria-label={`${row.fieldLabel} ${row.operatorText} 的数值`}
                                    data-testid={`screening-assumption-input-${row.path}`}
                                    onChange={(event) =>
                                      handleAssumptionChange(row.path!, row.key, event.target.value)
                                    }
                                    onBlur={(event) => {
                                      handleAssumptionBlur(row.key, event.target.value);
                                      setEditingKey(null);
                                    }}
                                    onKeyDown={(event) => {
                                      if (event.key === "Enter") {
                                        // 回车只是收尾输入 —— **不**触发筛选，
                                        // 跑不跑由「重新筛选」决定
                                        event.currentTarget.blur();
                                      }
                                      if (event.key === "Escape") {
                                        setEditingKey(null);
                                      }
                                    }}
                                  />
                                  {row.unit ? (
                                    <span className={styles.interpretationUnit}>{row.unit}</span>
                                  ) : null}
                                </span>
                              </>
                            ) : (
                              <button
                                type="button"
                                className={styles.interpretationValue}
                                onClick={() => setEditingKey(row.key)}
                                aria-label={`修改「${interpretationRowText(row)}」，当前值 ${interpretationValueText(row)}`}
                                title="点击修改这个数值"
                                data-testid={`screening-assumption-value-${row.path}`}
                              >
                                <span className={styles.interpretationField}>{row.fieldLabel}</span>
                                <span className={styles.groupCardOp}>{row.operatorText}</span>
                                <span className={styles.interpretationValueText}>
                                  {interpretationValueText(row)}
                                </span>
                              </button>
                            )}
                          </span>
                        ) : (
                          <span>→ {row.appliedAsText}</span>
                        )}

                        <span
                          className={
                            row.requiresConfirmation ? styles.badgeConfirm : styles.badgeLiteral
                          }
                        >
                          {row.requiresConfirmation ? "默认假设 · 请确认" : "字面理解"}
                        </span>
                      </div>

                      {row.edited ? (
                        <div
                          className={styles.interpretationChanged}
                          data-testid={`screening-assumption-edited-${row.path ?? row.key}`}
                        >
                          已改为 {row.valueText}
                          {row.unit}
                          <span className={styles.interpretationWas}>
                            （AI 最初理解：{row.originalValueText}
                            {row.unit}）
                          </span>
                        </div>
                      ) : null}

                      {invalid ? (
                        <div className={styles.assumptionInvalidHint}>请填一个数字。</div>
                      ) : null}

                      {row.reason ? (
                        <div className={styles.interpretationNote} data-testid="screening-readonly-reason">
                          {row.reason}
                        </div>
                      ) : null}

                      {row.note ? <div className={styles.interpretationNote}>{row.note}</div> : null}
                    </li>
                  );
                })}
              </ul>
            </>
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
              {/* 本地 path 与后端执行的 path 对不上 —— 关掉编辑并说明白 */}
              {pathCheck && !pathCheck.ok ? (
                <p className={styles.error} role="alert" data-testid="screening-path-mismatch">
                  {pathCheck.message}
                </p>
              ) : null}

              {editedBeforeRun ? (
                <p className={styles.notice} data-testid="screening-edited-notice">
                  结果用的是<strong>修改后</strong>的条件（见结果表表头）。
                  {flow.runSource === "editor"
                    ? "你在下面的条件编辑器里改过条件。"
                    : "上面改过的阈值已经生效。"}
                  这条理解仍保留 AI 最初读到的样子。
                </p>
              ) : null}

              {editedCount > 0 ? (
                <p className={styles.editedHint} data-testid="screening-conditions-edited">
                  已修改 {editedCount} 处条件 —— 改完不会自动筛选，点「重新筛选」才会按新条件算一遍。
                </p>
              ) : null}

              {needsConfirmation(flow) ? (
                <p className={styles.confirmHint} data-testid="screening-confirm-hint">
                  以上是 AI 对这句话的理解，<strong>还没有执行任何筛选</strong>。
                  {assumptionRows.some((row) => row.editable)
                    ? "可以直接改上面的数值；"
                    : ""}
                  如果少了你想说的条件，点「修改条件」手动补上。
                </p>
              ) : null}

              {hasInvalidDraft ? (
                <p className={styles.error} role="alert" data-testid="screening-draft-invalid">
                  有一个条件填的不是数字，改好之后才能筛选。
                </p>
              ) : null}

              <div className={styles.actions}>
                <button
                  type="button"
                  className={`${styles.button} ${styles.primary}`}
                  onClick={() => void handleConfirmRun()}
                  disabled={!canRun(flow) || busy || hasInvalidDraft}
                  data-testid="screening-confirm-run"
                >
                  <span>
                    {flow.status === "running"
                      ? "筛选中…"
                      : flow.ruleEdited
                        ? "重新筛选"
                        : "确认并筛选"}
                  </span>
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

          {dataSource && dataSource.is_live === false ? (
            <p
              className={styles.demoNotice}
              data-testid="screening-demo-notice"
              role="note"
            >
              <strong>当前为本地演示数据</strong>
              ，仅用于功能体验。结果数量有限，不能作为投资依据。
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

          <div className={styles.actions}>
            <button type="button" className={styles.button} data-testid="screening-copy-codes"
              disabled={copying || busy || !sortedTable?.rows.length}
              onClick={() => void handleCopyCodes()}>
              复制代码
            </button>
            <span role="status" aria-live="polite" data-testid="screening-copy-notice">
              {copyNotice?.forResult === result ? copyNotice.message : ""}
            </span>
          </div>

          {result.truncated ? (
            <p className={styles.note}>
              命中的股票超过单次返回上限，本次只列出前 {result.returned_count} 只。
            </p>
          ) : null}

          {sortedTable && sortedTable.rows.length > 0 ? (
            <>
              <h3 className={styles.sectionLabel}>命中股票</h3>
              <div className={styles.tableWrap}>
                <table className={styles.table} data-testid="screening-result-table">
                  <thead>
                    <tr>
                      <th className={styles.stockColumn}>股票</th>
                      {sortedTable.columns.map((column) => {
                        // 只有拿到过有限数值的列才可排序；状态 / 枚举列不给点
                        const sortable = sortablePaths.has(column.path);
                        const active =
                          resultSort?.path === column.path ? resultSort.direction : null;

                        return (
                          <th
                            key={column.path}
                            data-lookback-days={result.normalized_rule
                              ? leafAtPath(result.normalized_rule, column.path)?.lookback_days : undefined}
                            className={`${styles.valueColumn} ${
                              active ? styles.sortHeaderActive : ""
                            }`}
                            aria-sort={
                              active === "desc"
                                ? "descending"
                                : active === "asc"
                                  ? "ascending"
                                  : "none"
                            }
                          >
                            {sortable ? (
                              <button
                                type="button"
                                className={`${styles.sortButton} ${
                                  active ? styles.sortButtonActive : ""
                                }`}
                                onClick={() => handleSort(column.path)}
                                title={`按「${column.label}」排序：高→低 → 低→高 → 恢复默认顺序`}
                                data-testid={`screening-sort-${column.path}`}
                              >
                                <span>{column.label}</span>
                                <span className={styles.sortMark} aria-hidden="true">
                                  {active === "desc" ? "↓" : active === "asc" ? "↑" : "↕"}
                                </span>
                              </button>
                            ) : (
                              <span className={styles.sortStatic}>{column.label}</span>
                            )}
                          </th>
                        );
                      })}
                      <th className={styles.verdictColumn}>结果</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sortedTable.rows.map((row) => (
                      <tr key={row.ts_code}>
                        <td className={styles.stockColumn}>
                          <span className={styles.stockName}>{row.name}</span>
                          <span className={styles.stockCode}>{row.ts_code}</span>
                          {row.trade_date ? (
                            <span className={styles.stockCode}>行情日：{row.trade_date}</span>
                          ) : null}
                        </td>
                        {row.cells.map((cell, index) => (
                          <td
                            key={sortedTable.columns[index].path}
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
                表头就是本次执行的筛选条件，
                单元格是系统算出的实际值。{`${NO_DATA_TEXT} 表示该标的没有这个值，缺失部分按不满足处理。`}
                行情日为各股票最新有效行情日；最近 N 日包含该日，按有效 K 线逐日与前一根比较，停牌股票日期可能不同。
                {sortablePaths.size > 0
                  ? "点带 ↕ 的表头可按该列排序：高→低 → 低→高 → 恢复默认顺序；排序只重排已筛出的这些股票，不改变命中数量。"
                  : ""}
              </p>
            </>
          ) : null}

          {result.rule_statistics.length > 0 ? (
            <>
              <h3 className={styles.sectionLabel}>各条件独立通过情况</h3>
              <ul className={styles.statistics}>
                {result.rule_statistics.map((stat) => (
                  <li key={stat.path} className={styles.statRow}>
                    <span>{displayConditionLabel(stat.label)}</span>
                    <span className={styles.statCounts}>
                      {/* 分母是进入执行器的标的数，包含缺失值按未通过处理的标的。 */}
                      单独满足 {stat.passed_count} / {stat.passed_count + stat.failed_count}
                    </span>
                  </li>
                ))}
              </ul>
              <p className={styles.note} data-testid="screening-statistics-note">
                以上为各条件<strong>分别单独</strong>应用于进入执行器的股票后的统计，
                分母包含缺失值按未通过处理的股票；最终结果按筛选规则的组合逻辑计算。
              </p>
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

              {result.skipped_count > 0 ? (
                <p className={styles.note}>
                  <strong>数据不足（{result.skipped_count} 只）</strong>
                  ：部分所需指标缺失，可能因历史行情不足或数据缺失；缺失条件按未通过处理，
                  不代表已确认这些股票不符合条件。
                  {insufficient.length > 0 ? "当前返回名单：" : "当前返回结果未包含对应名单。"}
                  {insufficient
                    .slice(0, 12)
                    .map((item) => item.name)
                    .join("、")}
                  {insufficient.length > 0 && (
                    insufficient.length > 12 || insufficient.length < result.skipped_count
                  ) ? "（仅列出部分标的）" : ""}
                </p>
              ) : null}

              {result.data_unavailable_count > 0 ? (
                <p className={styles.note}>
                  <strong>数据不可用（{result.data_unavailable_count} 只）</strong>
                  ：完全没有取到数据，未参与判断 ——
                  {result.unavailable_stocks
                    .slice(0, 12)
                    .map((item) => item.name)
                    .join("、")}
                  {result.unavailable_stocks.length > 12 ? " 等" : ""}
                </p>
              ) : null}

              {hasCompleteCoverage(result) ? (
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


    </div>
  );
}
