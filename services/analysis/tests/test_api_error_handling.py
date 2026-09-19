"""统一错误处理测试。

接口契约里有一条硬性要求：**任何异常都不应该让请求直接崩溃**，
错误响应必须统一为 `{ error, message, details? }`。
这里逐条把四类异常出口都钉住。
"""

from __future__ import annotations

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.datasource.base import ProviderNotConfiguredError, ProviderRequestError
from app.datasource.local import LocalSeedProvider
from app.errors import ApiError, register_error_handlers
from app.main import create_app
from app.repository import StockRepository
from app.screening.universe import MockUniverseError


def build_test_app() -> FastAPI:
    """在真实应用上挂几条专门抛异常的测试路由。"""
    app = create_app(StockRepository(LocalSeedProvider()))

    @app.get("/__test/api-error")
    async def _api_error() -> None:
        raise ApiError(409, "CUSTOM_CONFLICT", "自定义业务错误", details={"hint": "x"})

    @app.get("/__test/stock-data-error")
    async def _stock_data_error() -> None:
        raise ProviderRequestError("模拟数据源故障")

    @app.get("/__test/not-configured")
    async def _not_configured() -> None:
        raise ProviderNotConfiguredError("未配置 TUSHARE_TOKEN")

    @app.get("/__test/universe-error")
    async def _universe_error() -> None:
        raise MockUniverseError("模拟数据文件损坏")

    @app.get("/__test/validation-error")
    async def _validation_error(limit: int) -> None:  # pragma: no cover - 由 FastAPI 触发
        del limit

    @app.get("/__test/unexpected")
    async def _unexpected() -> None:
        raise RuntimeError("不该泄漏到响应体的内部细节")

    return app


def client() -> TestClient:
    return TestClient(build_test_app(), raise_server_exceptions=False)


class TestUnifiedErrorShape:
    def test_all_errors_share_the_same_shape(self) -> None:
        with client() as test_client:
            for path in (
                "/__test/api-error",
                "/__test/stock-data-error",
                "/__test/universe-error",
                "/__test/unexpected",
                "/not-exist",
            ):
                body = test_client.get(path).json()
                assert set(body) <= {"error", "message", "details"}, path
                assert isinstance(body["error"], str) and body["error"], path
                assert isinstance(body["message"], str) and body["message"], path

    def test_api_error_keeps_status_code_and_details(self) -> None:
        with client() as test_client:
            response = test_client.get("/__test/api-error")

        assert response.status_code == 409
        assert response.json() == {
            "error": "CUSTOM_CONFLICT",
            "message": "自定义业务错误",
            "details": {"hint": "x"},
        }

    def test_api_error_without_details_omits_the_field(self) -> None:
        with client() as test_client:
            body = test_client.get("/stocks/search?q=").json()
        assert "details" not in body


class TestStockDataErrorsBecome503:
    """外部依赖问题应当是 503（可预期），而不是 500。"""

    def test_provider_request_error(self) -> None:
        with client() as test_client:
            response = test_client.get("/__test/stock-data-error")

        assert response.status_code == 503
        assert response.json()["error"] == "STOCK_PROVIDER_REQUEST_FAILED"

    def test_not_configured_error_keeps_its_own_code(self) -> None:
        with client() as test_client:
            response = test_client.get("/__test/not-configured")

        assert response.status_code == 503
        assert response.json()["error"] == "STOCK_PROVIDER_NOT_CONFIGURED"

    def test_universe_error_returns_503(self) -> None:
        with client() as test_client:
            response = test_client.get("/__test/universe-error")

        assert response.status_code == 503
        assert "模拟数据文件损坏" in response.json()["message"]


class TestValidationAndUnexpected:
    def test_request_validation_error_is_normalised(self) -> None:
        with client() as test_client:
            response = test_client.get("/__test/validation-error", params={"limit": "abc"})

        assert response.status_code == 422

        body = response.json()
        assert body["error"] == "VALIDATION_ERROR"
        assert body["message"]
        assert "errors" in body["details"]

    def test_unexpected_error_hides_internals(self) -> None:
        with client() as test_client:
            response = test_client.get("/__test/unexpected")

        assert response.status_code == 500

        body = response.json()
        assert body == {"error": "INTERNAL_ERROR", "message": "服务内部错误"}
        # 内部异常信息不能泄漏
        assert "不该泄漏" not in response.text

    def test_not_found_is_json_not_html(self) -> None:
        with client() as test_client:
            response = test_client.get("/definitely-not-a-route")

        assert response.status_code == 404
        assert response.json()["error"] == "NOT_FOUND"


class TestHandlerRegistrationIsIdempotent:
    def test_can_register_handlers_on_a_bare_app(self) -> None:
        app = FastAPI()
        register_error_handlers(app)

        @app.get("/boom")
        async def _boom() -> None:
            raise httpx.ConnectError("connection refused")

        with TestClient(app, raise_server_exceptions=False) as test_client:
            assert test_client.get("/boom").status_code == 500
