"""筛选 API 测试。

覆盖：字段注册表、validate、run、parse，以及
「mock 数据必须被明确标记」「规则不合法返回明确错误」「不破坏 Phase 1」。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.screening import codes
from tests.helpers import cond, group, rule


class TestFieldsEndpoint:
    """GET /screening/fields"""

    def test_returns_fields_and_operators(self, client: TestClient) -> None:
        response = client.get("/screening/fields")
        assert response.status_code == 200

        body = response.json()
        names = {field["name"] for field in body["fields"]}
        assert {"roe", "pe", "pb", "debt_ratio", "market_cap"} <= names
        assert {"ma20", "macd", "rsi", "volume"} <= names
        assert {"revenue_trend", "net_profit_trend", "roe_trend"} <= names

        operators = {item["operator"] for item in body["operators"]}
        assert {">", ">=", "<", "<=", "=", "between"} <= operators
        assert {"rising", "falling", "stable", "above", "below"} <= operators

    def test_marks_executability_per_field(self, client: TestClient) -> None:
        body = client.get("/screening/fields").json()
        fields = {field["name"]: field for field in body["fields"]}

        # 财务 / 估值与已接入的技术指标都可执行
        assert fields["roe"]["executable"] is True
        assert fields["ma20"]["executable"] is True
        assert fields["macd_signal"]["executable"] is True

        # 没有对应算法的仍然不可执行，并且要说明原因
        for name in ("support", "resistance", "net_profit_trend"):
            assert fields[name]["executable"] is False, name
            assert fields[name]["unsupported_reason"], name

    def test_executable_kinds_follow_the_registry(self, client: TestClient) -> None:
        """可执行的 kind 必须从字段注册表推出来，不能硬编码。"""
        body = client.get("/screening/fields").json()
        declared = {field["kind"] for field in body["fields"] if field["executable"]}

        assert set(body["executable_kinds"]) == declared
        assert {"numeric", "technical", "trend"} <= declared
        # 技术条件已可执行，提示语不应再说「尚未实现计算」
        assert "尚未实现计算" not in body["note"]
        assert "支撑位" in body["note"]

    def test_between_is_offered(self, client: TestClient) -> None:
        body = client.get("/screening/fields").json()
        fields = {field["name"]: field for field in body["fields"]}
        assert "between" in fields["roe"]["operators"]


class TestValidateEndpoint:
    """POST /screening/validate"""

    def test_valid_rule(self, client: TestClient) -> None:
        response = client.post(
            "/screening/validate", json=rule(cond("roe", ">=", 15), cond("pe", "<=", 30))
        )
        assert response.status_code == 200

        body = response.json()
        assert body["valid"] is True
        assert body["errors"] == []
        assert body["condition_count"] == 2
        assert body["referenced_fields"] == ["pe", "roe"]
        assert body["normalized_rule"]["logic"] == "and"

    def test_invalid_rule_still_returns_200(self, client: TestClient) -> None:
        """validate 是「查询」而不是「命令」：规则不合法也返回 200，用 valid 表达结论。"""
        response = client.post("/screening/validate", json={"conditions": []})
        assert response.status_code == 200

        body = response.json()
        assert body["valid"] is False
        assert body["errors"][0]["code"] == codes.CODE_EMPTY_CONDITIONS
        assert body["normalized_rule"] is None

    def test_unsupported_condition_is_explained(self, client: TestClient) -> None:
        # 支撑位仍然没有确定性算法，因此依旧报「不可执行」而不是「字段不存在」
        response = client.post("/screening/validate", json=rule(cond("support", ">", 10)))
        assert response.status_code == 200

        body = response.json()
        assert body["valid"] is False
        issue = body["errors"][0]
        assert issue["code"] == codes.CODE_UNSUPPORTED_CONDITION
        assert "尚未实现" in issue["message"]

    def test_technical_condition_is_now_valid(self, client: TestClient) -> None:
        """技术字段已接入筛选引擎：校验应通过，不再报不可执行。"""
        response = client.post("/screening/validate", json=rule(cond("ma20", ">", 10)))
        assert response.status_code == 200

        body = response.json()
        assert body["valid"] is True
        assert body["referenced_fields"] == ["ma20"]


class TestTechnicalConditionsWithoutTechnicalData:
    """mock 股票池只有财务 / 估值数据，因此技术条件是「可执行但不会匹配」。

    这是刻意的结果，不是缺陷：没有数据就是没有数据，
    既不当成 0，也不缩短窗口去凑一个值，而且必须能从 `actual: null` 看出来。
    """

    def test_condition_is_accepted_but_never_matches(self, client: TestClient) -> None:
        response = client.post("/screening/run", json=rule(cond("rsi", ">", 0)))
        assert response.status_code == 200

        body = response.json()
        assert body["universe_size"] == 16
        assert body["matched_count"] == 0

        condition = body["failed_stocks"][0]["conditions"][0]
        assert condition["field"] == "rsi"
        assert condition["actual"] is None
        assert condition["passed"] is False

    def test_statistics_count_every_stock_as_failed(self, client: TestClient) -> None:
        body = client.post("/screening/run", json=rule(cond("ma20", ">", 0))).json()

        [statistic] = body["rule_statistics"]
        assert statistic["passed_count"] == 0
        assert statistic["failed_count"] == 16

    def test_combined_with_financial_condition_is_and_semantics(self, client: TestClient) -> None:
        """技术条件不满足时，AND 整体必然不满足 —— 不引入三值逻辑。"""
        body = client.post(
            "/screening/run", json=rule(cond("roe", ">=", 15), cond("rsi", ">", 0))
        ).json()

        assert body["matched_count"] == 0


class TestRunEndpoint:
    """POST /screening/run"""

    def test_run_simple_condition(self, client: TestClient) -> None:
        response = client.post("/screening/run", json=rule(cond("roe", ">=", 15)))
        assert response.status_code == 200

        body = response.json()
        assert body["universe_size"] == 16
        assert body["matched_count"] == 9
        assert len(body["matched_stocks"]) == 9
        assert len(body["failed_stocks"]) == 7
        assert body["rule_statistics"][0]["passed_count"] == 9

    def test_run_nested_logic(self, client: TestClient) -> None:
        payload = rule(
            cond("roe", ">=", 15),
            group(cond("pe", "<=", 30), cond("pb", "<=", 4), logic="or"),
        )
        body = client.post("/screening/run", json=payload).json()
        assert body["matched_count"] == 6

        names = [item["name"] for item in body["matched_stocks"]]
        assert "贵州茅台" in names

    def test_matched_stock_is_explainable(self, client: TestClient) -> None:
        payload = rule(
            cond("roe", ">=", 15),
            cond("pe", "<=", 30),
            cond("net_profit_growth", ">", 10),
            cond("pb", "<=", 4),
        )
        body = client.post("/screening/run", json=payload).json()

        maotai = next(item for item in body["failed_stocks"] if item["symbol"] == "600519")
        assert maotai["passed"] is False
        assert maotai["passed_rules"] == [
            "净资产收益率 >= 15%",
            "市盈率 <= 30倍",
            "净利润增长率 > 10%",
        ]
        assert maotai["failed_rules"] == ["市净率 <= 4倍"]
        assert len(maotai["conditions"]) == 4
        assert maotai["ts_code"] == "600519.SH"

    def test_run_no_result(self, client: TestClient) -> None:
        body = client.post("/screening/run", json=rule(cond("roe", ">=", 100))).json()
        assert body["matched_count"] == 0
        assert body["matched_stocks"] == []
        assert len(body["failed_stocks"]) == 16

    def test_run_all_pass(self, client: TestClient) -> None:
        body = client.post("/screening/run", json=rule(cond("debt_ratio", "<=", 100))).json()
        assert body["matched_count"] == 16
        assert body["failed_stocks"] == []

    def test_invalid_rule_returns_400_with_details(self, client: TestClient) -> None:
        response = client.post("/screening/run", json=rule(cond("unknown_field", ">", 1)))
        assert response.status_code == 400

        body = response.json()
        assert body["error"] == codes.CODE_INVALID_RULE
        assert body["details"]["errors"][0]["code"] == codes.CODE_UNKNOWN_FIELD
        assert body["details"]["errors"][0]["path"] == "conditions[0]"

    def test_unsupported_universe(self, client: TestClient) -> None:
        response = client.post(
            "/screening/run", json={**rule(cond("roe", ">=", 15)), "universe": "tushare"}
        )
        assert response.status_code == 400
        assert response.json()["error"] == codes.CODE_UNSUPPORTED_UNIVERSE

    def test_invalid_limit(self, client: TestClient) -> None:
        response = client.post(
            "/screening/run", json={**rule(cond("roe", ">=", 15)), "limit": 9999}
        )
        assert response.status_code == 400

    def test_limit_caps_returned_not_total(self, client: TestClient) -> None:
        body = client.post(
            "/screening/run", json={**rule(cond("roe", ">=", 15)), "limit": 3}
        ).json()
        # matched_count 是真实总数，returned_count 才是本次返回的条数
        assert body["matched_count"] == 9
        assert body["returned_count"] == 3
        assert body["truncated"] is True
        assert len(body["matched_stocks"]) == 3
        assert len(body["failed_stocks"]) == 7

    def test_not_truncated_without_limit(self, client: TestClient) -> None:
        body = client.post("/screening/run", json=rule(cond("roe", ">=", 15))).json()
        assert body["matched_count"] == 9
        assert body["returned_count"] == 9
        assert body["truncated"] is False

    def test_include_failed_false(self, client: TestClient) -> None:
        body = client.post(
            "/screening/run", json={**rule(cond("roe", ">=", 15)), "include_failed": False}
        ).json()
        assert body["failed_stocks"] == []
        assert body["rule_statistics"][0]["failed_count"] == 7

    def test_mock_data_is_explicitly_marked(self, client: TestClient) -> None:
        """模拟数据必须被明确标记，绝不能表现成真实指标。"""
        body = client.post("/screening/run", json=rule(cond("roe", ">=", 15))).json()

        source = body["data_source"]
        assert source["kind"] == "mock"
        assert source["is_live"] is False
        assert source["provider"] == "mock-metrics"
        assert "模拟" in source["message"] or "编造" in source["message"]


class TestParseEndpoint:
    """POST /screening/parse"""

    def test_vague_text_returns_assumptions(self, client: TestClient) -> None:
        response = client.post(
            "/screening/parse",
            json={"text": "找一些ROE较高、利润增长稳定、估值合理的A股公司"},
        )
        assert response.status_code == 200

        body = response.json()
        assert body["parser"] == "mock"
        assert body["recognized"] is True
        assert body["needs_confirmation"] is True

        for item in body["interpretations"]:
            if item["kind"] == "assumption":
                assert item["requires_confirmation"] is True
                assert item["note"]

    def test_literal_text(self, client: TestClient) -> None:
        body = client.post("/screening/parse", json={"text": "ROE 大于 15 且 PE 小于 30"}).json()
        assert body["needs_confirmation"] is False
        assert body["rule"]["logic"] == "and"
        assert len(body["rule"]["conditions"]) == 2

    def test_empty_text_rejected(self, client: TestClient) -> None:
        for payload in ({"text": ""}, {"text": "   "}, {}):
            response = client.post("/screening/parse", json=payload)
            assert response.status_code == 400, payload
            assert response.json()["error"] == "VALIDATION_ERROR"

    def test_parsed_rule_can_be_run(self, client: TestClient) -> None:
        """解析结果直接送给 run，整条链路闭合并可执行。"""
        parsed = client.post("/screening/parse", json={"text": "ROE 大于 15 且 PE 小于 30"}).json()
        assert parsed["recognized"] is True

        body = client.post("/screening/run", json=parsed["rule"]).json()
        # 注意解析出的是严格比较（> 15、< 30），
        # 因此市盈率正好等于 30 的迈瑞医疗不会入选，共 5 只
        assert body["matched_count"] == 5
        names = [item["name"] for item in body["matched_stocks"]]
        assert "迈瑞医疗" not in names
        assert "贵州茅台" in names


class TestPhase1StillWorks:
    """确认 Phase 1 的能力没有被破坏。"""

    def test_stock_search(self, client: TestClient) -> None:
        body = client.get("/stocks/search", params={"q": "茅台"}).json()
        assert body["items"][0]["name"] == "贵州茅台"

    def test_stock_detail(self, client: TestClient) -> None:
        assert client.get("/stocks/600519").status_code == 200

    def test_health(self, client: TestClient) -> None:
        assert client.get("/health").status_code == 200

    def test_root_lists_screening_endpoints(self, client: TestClient) -> None:
        endpoints = client.get("/").json()["endpoints"]
        assert "/screening/run" in endpoints
        assert "/stocks/search" in endpoints
