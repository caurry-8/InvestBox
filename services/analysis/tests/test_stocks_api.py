"""股票 API 接口测试。

覆盖：正常返回、参数校验、空查询、无结果、多结果、统一错误格式、
以及数据源异常时的降级与 503 行为。
"""

from __future__ import annotations

from fastapi.testclient import TestClient


class TestSearchEndpoint:
    """GET /stocks/search"""

    def test_search_by_alias(self, client: TestClient) -> None:
        response = client.get("/stocks/search", params={"q": "茅台"})
        assert response.status_code == 200

        body = response.json()
        assert body["query"] == "茅台"
        assert body["count"] >= 1

        top = body["items"][0]
        assert top["name"] == "贵州茅台"
        assert top["symbol"] == "600519"
        assert top["ts_code"] == "600519.SH"
        assert top["exchange"] == "SSE"
        assert top["market"] == "CN"
        assert top["full_name"] == "贵州茅台酒股份有限公司"
        assert top["currency"] == "CNY"
        assert top["status"] == "listed"
        assert top["match_type"]
        assert top["score"] > 0

    def test_result_contains_required_fields(self, client: TestClient) -> None:
        body = client.get("/stocks/search", params={"q": "宁德"}).json()
        for item in body["items"]:
            for field in (
                "name",
                "symbol",
                "exchange",
                "market",
                "full_name",
                "ts_code",
                "currency",
                "status",
                "match_type",
                "matched_on",
                "score",
            ):
                assert field in item, field

    def test_search_by_code(self, client: TestClient) -> None:
        body = client.get("/stocks/search", params={"q": "600519"}).json()
        assert body["items"][0]["name"] == "贵州茅台"

    def test_search_by_code_with_suffix(self, client: TestClient) -> None:
        body = client.get("/stocks/search", params={"q": "600519.SH"}).json()
        assert body["items"][0]["name"] == "贵州茅台"

    def test_search_multiple_results(self, client: TestClient) -> None:
        body = client.get("/stocks/search", params={"q": "招商"}).json()
        assert body["count"] >= 4
        names = [item["name"] for item in body["items"]]
        assert "招商银行" in names
        assert "招商证券" in names

    def test_search_limit(self, client: TestClient) -> None:
        body = client.get("/stocks/search", params={"q": "招商", "limit": 2}).json()
        assert body["count"] == 2

    def test_search_no_result(self, client: TestClient) -> None:
        response = client.get("/stocks/search", params={"q": "完全不存在的公司"})
        assert response.status_code == 200

        body = response.json()
        assert body["count"] == 0
        assert body["items"] == []

    def test_empty_query_rejected(self, client: TestClient) -> None:
        for params in ({"q": ""}, {"q": "   "}, {}):
            response = client.get("/stocks/search", params=params)
            assert response.status_code == 400, params

            body = response.json()
            assert body["error"] == "VALIDATION_ERROR"
            assert "message" in body

    def test_invalid_limit_rejected(self, client: TestClient) -> None:
        response = client.get("/stocks/search", params={"q": "茅台", "limit": 999})
        assert response.status_code == 422

        body = response.json()
        assert body["error"] == "VALIDATION_ERROR"

    def test_data_source_info_is_present(self, client: TestClient) -> None:
        body = client.get("/stocks/search", params={"q": "茅台"}).json()
        info = body["data_source"]
        assert info["provider"] == "local-seed"
        assert info["is_live"] is False
        assert info["message"]


class TestDetailEndpoint:
    """GET /stocks/{symbol}"""

    def test_get_by_symbol(self, client: TestClient) -> None:
        response = client.get("/stocks/600519")
        assert response.status_code == 200

        body = response.json()
        item = body["item"]
        assert item["name"] == "贵州茅台"
        assert item["ts_code"] == "600519.SH"
        assert item["pinyin"] == "guizhoumaotai"
        assert item["pinyin_initials"] == "gzmt"
        assert isinstance(item["aliases"], list)
        assert body["data_source"]["is_live"] is False

    def test_get_with_suffix(self, client: TestClient) -> None:
        assert client.get("/stocks/600519.SH").status_code == 200
        assert client.get("/stocks/sh600519").status_code == 200

    def test_wrong_exchange_suffix_returns_404(self, client: TestClient) -> None:
        response = client.get("/stocks/600519.SZ")
        assert response.status_code == 404
        assert response.json()["error"] == "NOT_FOUND"

    def test_unknown_symbol_returns_404(self, client: TestClient) -> None:
        response = client.get("/stocks/999999")
        assert response.status_code == 404

        body = response.json()
        assert body["error"] == "NOT_FOUND"
        assert "message" in body

    def test_non_numeric_symbol_returns_404(self, client: TestClient) -> None:
        assert client.get("/stocks/notacode").status_code == 404


class TestDataSourceDegradation:
    """数据源异常时的行为。"""

    def test_falls_back_and_still_serves(self, fallback_client: TestClient) -> None:
        response = fallback_client.get("/stocks/search", params={"q": "茅台"})
        assert response.status_code == 200

        body = response.json()
        assert body["count"] >= 1

        info = body["data_source"]
        assert info["provider"] == "local-seed"
        assert info["is_live"] is False
        assert "降级" in info["message"]

    def test_unavailable_returns_503_not_crash(self, broken_client: TestClient) -> None:
        response = broken_client.get("/stocks/search", params={"q": "茅台"})
        assert response.status_code == 503

        body = response.json()
        assert body["error"] == "STOCK_DATA_UNAVAILABLE"
        assert body["message"]

    def test_detail_also_returns_503(self, broken_client: TestClient) -> None:
        assert broken_client.get("/stocks/600519").status_code == 503

    def test_health_still_works_without_data(self, broken_client: TestClient) -> None:
        # 数据源不可用不应影响存活检查
        assert broken_client.get("/health").status_code == 200


class TestPhase0EndpointsUnchanged:
    """确认 Phase 0 的接口没有被破坏。"""

    def test_health(self, client: TestClient) -> None:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["service"] == "analysis"

    def test_root(self, client: TestClient) -> None:
        body = client.get("/").json()
        assert body["name"] == "InvestBox"
        assert "/stocks/search" in body["endpoints"]

    def test_unknown_route(self, client: TestClient) -> None:
        assert client.get("/not-exist").status_code == 404
