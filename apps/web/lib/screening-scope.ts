/**
 * 当前**生产筛选范围**的展示口径。
 *
 * 唯一的展示来源是后端的股票池 `a_share` —— 它的范围由
 * `services/analysis/app/screening/universes/a_share.py` 的
 * `SCREENING_EXCHANGES = {SSE, SZSE}` 决定：**只含沪深两市，不含北交所**。
 *
 * 为什么这里要写死一个数：
 *
 * - 后端 `/data/status` 的 `stock_count` 是**数据库里的股票总数**（5568 只，
 *   含 346 只北交所），它描述的是「数据底座里有什么」，不是「筛选池有多大」；
 *   直接拿它当股票池展示正是这次要修的错。
 * - `/screening/fields` 只给出股票池的 `name` 与 `capabilities`，**不含标的数**，
 *   所以前端无法推导出沪深两市各自的只数。
 *
 * 因此这里放一份显式的展示口径，并由 `lib/data-status.test.ts` 钉住。
 * **修改后端 `SCREENING_EXCHANGES` 时，必须同步改这里** ——
 * 更好的做法是让 `/data/status` 直接回报筛选范围与只数，那样就不会漂移了。
 */
export const SCREENING_SCOPE = {
  /** 后端股票池标识。 */
  universe: "a_share",
  /** 面向用户的短名。 */
  label: "沪深 A 股",
  /** 范围口径（只含沪深两市；北交所暂不纳入）。 */
  exchangesLabel: "SSE + SZSE",
  /** 范围内的标的数。 */
  stockCount: 5222,
} as const;

/** 股票池在页面上的完整展示名（下拉框里用）。 */
export const SCREENING_SCOPE_LABEL = `${SCREENING_SCOPE.label}（${SCREENING_SCOPE.exchangesLabel}）`;
