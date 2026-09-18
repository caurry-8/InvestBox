"""搜索引擎单元测试。

覆盖需求中列出的全部搜索维度：代码、简称、全称、别名、拼音、拼音首字母、
模糊匹配、多结果排序、空查询与无结果。
"""

from __future__ import annotations

from app.domain.stock import Exchange, Stock
from app.search.engine import (
    MATCH_SCORES,
    MatchType,
    SearchHit,
    StockSearchEngine,
    normalize_symbol,
    parse_query,
)


def names(engine: StockSearchEngine, query: str, limit: int = 10) -> list[str]:
    return [hit.stock.name for hit in engine.search(query, limit=limit)]


def first(engine: StockSearchEngine, query: str):
    hits = engine.search(query, limit=1)
    return hits[0] if hits else None


class TestCodeSearch:
    """1. 股票代码精确匹配。"""

    def test_exact_six_digit_code(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "600519")
        assert hit is not None
        assert hit.stock.name == "贵州茅台"
        assert hit.match_type is MatchType.CODE_EXACT

    def test_code_with_exchange_suffix(self, engine: StockSearchEngine) -> None:
        for query in ("600519.SH", "600519-sh", "sh.600519", "SH600519"):
            hit = first(engine, query)
            assert hit is not None, query
            assert hit.stock.name == "贵州茅台", query
            assert hit.match_type is MatchType.CODE_WITH_SUFFIX, query

    def test_shenzhen_code(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "300750.SZ")
        assert hit is not None
        assert hit.stock.name == "宁德时代"
        assert hit.stock.exchange.value == "SZSE"

    def test_wrong_exchange_suffix_returns_nothing(self, engine: StockSearchEngine) -> None:
        # 600519 属于上交所，带深交所后缀时不应命中
        assert engine.search("600519.SZ") == []

    def test_code_prefix_matches_multiple(self, engine: StockSearchEngine) -> None:
        hits = engine.search("6005", limit=10)
        assert len(hits) >= 2
        assert all(hit.stock.symbol.startswith("6005") for hit in hits)
        assert all(hit.match_type is MatchType.CODE_PREFIX for hit in hits)

    def test_unknown_code_returns_nothing(self, engine: StockSearchEngine) -> None:
        assert engine.search("999999") == []


class TestNameSearch:
    """2. 简称匹配 与 3. 公司全称匹配。"""

    def test_full_short_name(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "贵州茅台")
        assert hit is not None
        assert hit.match_type is MatchType.NAME_EXACT

    def test_partial_short_name(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "茅台")
        assert hit is not None
        assert hit.stock.name == "贵州茅台"

    def test_name_prefix(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "宁德时")
        assert hit is not None
        assert hit.stock.name == "宁德时代"
        assert hit.match_type is MatchType.NAME_PREFIX

    def test_full_company_name(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "贵州茅台酒股份有限公司")
        assert hit is not None
        assert hit.stock.name == "贵州茅台"
        assert hit.match_type is MatchType.FULL_NAME_CONTAINS

    def test_full_company_name_fragment(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "新能源科技")
        assert hit is not None
        assert hit.stock.name == "宁德时代"


class TestAliasSearch:
    """4. 常用简称 / 别名。"""

    def test_alias_not_a_substring_of_name(self, engine: StockSearchEngine) -> None:
        # 「招行」不是「招商银行」的连续子串，只能靠别名命中
        hit = first(engine, "招行")
        assert hit is not None
        assert hit.stock.name == "招商银行"
        assert hit.match_type is MatchType.ALIAS_EXACT

    def test_multiple_alias_entries(self, engine: StockSearchEngine) -> None:
        for query, expected in (
            ("工行", "工商银行"),
            ("建行", "建设银行"),
            ("农行", "农业银行"),
            ("中石油", "中国石油"),
            ("中石化", "中国石化"),
            ("宁王", "宁德时代"),
            ("东财", "东方财富"),
        ):
            hit = first(engine, query)
            assert hit is not None, query
            assert hit.stock.name == expected, query


class TestPinyinSearch:
    """5. 拼音 与 6. 拼音首字母。"""

    def test_full_pinyin_exact(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "guizhoumaotai")
        assert hit is not None
        assert hit.stock.name == "贵州茅台"
        assert hit.match_type is MatchType.PINYIN_EXACT

    def test_pinyin_prefix(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "guizhou")
        assert hit is not None
        assert hit.stock.name == "贵州茅台"
        assert hit.match_type is MatchType.PINYIN_PREFIX

    def test_pinyin_initial_exact(self, engine: StockSearchEngine) -> None:
        for query, expected in (
            ("gzmt", "贵州茅台"),
            ("zsyh", "招商银行"),
            ("ndsd", "宁德时代"),
            ("byd", "比亚迪"),
        ):
            hit = first(engine, query)
            assert hit is not None, query
            assert hit.stock.name == expected, query
            assert hit.match_type is MatchType.PINYIN_INITIALS_EXACT, query

    def test_pinyin_initial_prefix(self, engine: StockSearchEngine) -> None:
        hit = first(engine, "zsy")
        assert hit is not None
        assert hit.stock.name == "招商银行"


def _search_single(stocks: list[Stock], symbol: str, query: str) -> SearchHit:
    """在只含一只股票的引擎上查询。

    用于隔离模糊匹配等特定路径，避免被其它标的的排序平局干扰。
    """
    target = next(stock for stock in stocks if stock.symbol == symbol)
    hits = StockSearchEngine([target]).search(query, limit=1)
    assert hits, f"{query} 未命中 {symbol}"
    return hits[0]


class TestFuzzySearch:
    """7. 模糊匹配。"""

    def test_name_subsequence(self, seed_stocks: list[Stock]) -> None:
        # 「贵茅」在「贵州茅台」中顺序出现但不连续（「州茅」是连续的，会被判定为包含）
        hit = _search_single(seed_stocks, "600519", "贵茅")
        assert hit.match_type is MatchType.FUZZY_SUBSEQUENCE

    def test_initial_subsequence(self, seed_stocks: list[Stock]) -> None:
        # 「gmt」不是 gzmt 的连续子串，只能靠子序列命中
        hit = _search_single(seed_stocks, "600519", "gmt")
        assert hit.match_type is MatchType.FUZZY_SUBSEQUENCE

    def test_fuzzy_ranks_below_exact(self) -> None:
        assert MATCH_SCORES[MatchType.FUZZY_SUBSEQUENCE] < MATCH_SCORES[MatchType.NAME_EXACT]

    def test_fuzzy_ranks_below_contains(self) -> None:
        assert MATCH_SCORES[MatchType.FUZZY_SUBSEQUENCE] < MATCH_SCORES[MatchType.NAME_CONTAINS]


class TestRankingAndMultipleResults:
    """多结果与排序。"""

    def test_returns_multiple_zhaoshang(self, engine: StockSearchEngine) -> None:
        hits = engine.search("招商", limit=20)
        found = {hit.stock.name for hit in hits}
        assert {
            "招商银行",
            "招商证券",
            "招商轮船",
            "招商积余",
            "招商蛇口",
        } <= found

    def test_scores_are_sorted_desc(self, engine: StockSearchEngine) -> None:
        hits = engine.search("招商", limit=20)
        scores = [hit.score for hit in hits]
        assert scores == sorted(scores, reverse=True)

    def test_prefix_outranks_full_name_contains(self, engine: StockSearchEngine) -> None:
        # 「中国」既能命中简称以「中国」开头的股票，也能命中简称不含但全称含「中国」的股票
        hits = engine.search("中国", limit=50)
        assert len(hits) > 5

        kinds = {hit.match_type for hit in hits}
        assert MatchType.NAME_PREFIX in kinds
        assert MatchType.FULL_NAME_CONTAINS in kinds

        prefix_scores = [hit.score for hit in hits if hit.match_type is MatchType.NAME_PREFIX]
        full_name_scores = [
            hit.score for hit in hits if hit.match_type is MatchType.FULL_NAME_CONTAINS
        ]
        assert min(prefix_scores) > max(full_name_scores)

    def test_limit_is_respected(self, engine: StockSearchEngine) -> None:
        assert len(engine.search("招商", limit=2)) == 2

    def test_ordering_is_deterministic(self, engine: StockSearchEngine) -> None:
        first_run = [hit.stock.symbol for hit in engine.search("招商", limit=20)]
        for _ in range(5):
            assert [hit.stock.symbol for hit in engine.search("招商", limit=20)] == first_run

    def test_contains_ranks_below_prefix(self, engine: StockSearchEngine) -> None:
        assert MATCH_SCORES[MatchType.NAME_PREFIX] > MATCH_SCORES[MatchType.NAME_CONTAINS]
        assert MATCH_SCORES[MatchType.NAME_CONTAINS] > MATCH_SCORES[MatchType.FULL_NAME_CONTAINS]


class TestEdgeCases:
    """空查询与无结果。"""

    def test_empty_query(self, engine: StockSearchEngine) -> None:
        assert engine.search("") == []

    def test_whitespace_query(self, engine: StockSearchEngine) -> None:
        assert engine.search("   ") == []

    def test_punctuation_only_query(self, engine: StockSearchEngine) -> None:
        # 纯标点会被压成空键，不能因此命中全部数据
        assert engine.search("!!!") == []

    def test_no_result(self, engine: StockSearchEngine) -> None:
        assert engine.search("不存在的公司名") == []
        assert engine.search("zzzzzzzz") == []

    def test_is_empty_flag(self) -> None:
        assert parse_query("").is_empty
        assert parse_query("  ").is_empty
        assert not parse_query("茅台").is_empty


class TestSymbolNormalization:
    """代码解析。"""

    def test_variants_with_exchange(self) -> None:
        for query in ("600519.SH", "600519-SH", "sh600519", "SH.600519"):
            resolved = normalize_symbol(query)
            assert resolved is not None, query
            symbol, exchange = resolved
            assert symbol == "600519", query
            assert exchange is Exchange.SSE, query

    def test_bare_code_has_no_exchange(self) -> None:
        assert normalize_symbol("600519") == ("600519", None)

    def test_invalid(self) -> None:
        assert normalize_symbol("茅台") is None
        assert normalize_symbol("6005") is None
        assert normalize_symbol("6005199") is None


class TestEngineLookup:
    """按代码取单只股票。"""

    def test_get_by_symbol(self, engine: StockSearchEngine) -> None:
        stock = engine.get("600519")
        assert stock is not None
        assert stock.name == "贵州茅台"

    def test_get_with_suffix(self, engine: StockSearchEngine) -> None:
        assert engine.get("600519.SH") is not None
        assert engine.get("600519.SZ") is None

    def test_get_unknown(self, engine: StockSearchEngine) -> None:
        assert engine.get("999999") is None
        assert engine.get("茅台") is None
