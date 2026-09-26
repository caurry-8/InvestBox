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


class TestUniverseCapabilityGate:
    """股票池的数据能力闸门（Phase 2B-3）。

    `mock` 池只有财务 / 估值模拟指标，**没有任何行情**，因此算不出技术指标。

    历史上这里是「接受技术条件，再把所有标的判为不满足」——
    结果是 `matched_count: 0` 既可能表示「没有一只满足」，也可能表示
    「这个池子根本没有这项数据」，调用方无从区分。
    现在改成在执行前明确拒绝，让两件事不可能被混淆：

    | 请求 | 结果 |
    | --- | --- |
    | `universe=mock` + 财务条件 | 正常执行（原有行为不变） |
    | `universe=mock` + 技术条件 | 400 `UNSUPPORTED_DATA_CAPABILITY` |
    | `universe=a_share` + 技术条件 | 正常执行（真实行情链路） |
    | `universe=a_share` + 财务条件 | 400 `UNSUPPORTED_DATA_CAPABILITY` |

    技术条件「取值缺失 → 不满足且 `actual` 为 `null`」的语义本身没有变，
    只是它现在由真正具备技术数据的股票池触发，见 `test_screening_technical.py`
    与 `test_screening_a_share_api.py`。
    """

    def test_technical_condition_on_mock_is_rejected(self, client: TestClient) -> None:
        response = client.post("/screening/run", json=rule(cond("rsi", ">", 0)))
        assert response.status_code == 400

        body = response.json()
        assert body["error"] == codes.CODE_UNSUPPORTED_DATA_CAPABILITY
        assert body["details"]["universe"] == "mock"
        assert body["details"]["unsupported_fields"] == ["rsi"]
        # 「没有数据」与「没有一只符合条件」必须能被区分，所以这里不能是 200 + matched_count 0
        assert "matched_count" not in body

    def test_error_says_why_and_what_is_available(self, client: TestClient) -> None:
        body = client.post("/screening/run", json=rule(cond("ma20", ">", 10))).json()

        message = body["message"]
        assert "ma20" in message
        assert "technical" in message
        assert "financial" in message and "valuation" in message
        assert body["details"]["capabilities"] == ["financial", "valuation"]

    def test_mixed_condition_is_rejected_before_execution(self, client: TestClient) -> None:
        """`ROE >= 15 AND RSI < 70` 不能被降级成「只算一半」。

        能力闸门必须整体拒绝：否则会先算出 RSI、再把 ROE 当 false，
        最后返回一个看起来正常的 0 —— 这正是最容易被误读的结果。
        """
        response = client.post(
            "/screening/run", json=rule(cond("roe", ">=", 15), cond("rsi", ">", 0))
        )
        assert response.status_code == 400
        assert response.json()["error"] == codes.CODE_UNSUPPORTED_DATA_CAPABILITY

    def test_financial_condition_is_unaffected(self, client: TestClient) -> None:
        """mock 的财务 / 估值语义完全没有被改动。"""
        response = client.post("/screening/run", json=rule(cond("roe", ">=", 15)))
        assert response.status_code == 200
        assert response.json()["matched_count"] == 9

    def test_validate_is_universe_agnostic(self, client: TestClient) -> None:
        """`/screening/validate` 只回答「规则写对了吗」，不做能力判断。

        否则同一份规则会因为请求里带不带 universe 而拿到不同的 valid，
        把「规则语法」和「数据能力」两件事混成一件。
        """
        body = client.post(
            "/screening/validate", json={**rule(cond("rsi", ">", 0)), "universe": "a_share"}
        ).json()
        assert body["valid"] is True
        assert body["errors"] == []

    def test_fields_endpoint_declares_universes_and_capabilities(self, client: TestClient) -> None:
        body = client.get("/screening/fields").json()

        universes = {item["name"]: set(item["capabilities"]) for item in body["universes"]}
        assert universes["mock"] == {"financial", "valuation"}
        # a_share 不声明 financial：121 积分账号拿不到财务数据（见 ASHARE_CAPABILITIES）
        assert universes["a_share"] == {"market", "technical", "valuation"}
        assert body["default_universe"] == "mock"
        assert "UNSUPPORTED_DATA_CAPABILITY" in body["note"]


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

    def test_reports_universe_and_counts(self, client: TestClient) -> None:
        """mock 池所有标的都有数据，因此 evaluated 覆盖全部。"""
        body = client.post("/screening/run", json=rule(cond("roe", ">=", 15))).json()

        assert body["universe"] == "mock"
        assert body["capabilities"] == ["financial", "valuation"]
        assert body["evaluated_count"] == 16
        assert body["skipped_count"] == 0
        assert body["data_unavailable_count"] == 0
        assert body["unavailable_stocks"] == []

        # 三个状态必须刚好铺满股票池，否则统计口径就有洞
        assert (
            body["evaluated_count"] + body["skipped_count"] + body["data_unavailable_count"]
            == body["universe_size"]
        )

    def test_evaluation_carries_data_status(self, client: TestClient) -> None:
        body = client.post("/screening/run", json=rule(cond("roe", ">=", 15))).json()

        assert body["matched_stocks"][0]["data_status"] == "evaluated"
        assert body["failed_stocks"][0]["data_status"] == "evaluated"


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
