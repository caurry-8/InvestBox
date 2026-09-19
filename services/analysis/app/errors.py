"""统一的 API 错误结构。

所有错误响应都遵循 `{error, message, details?}`，
与 Node API 层保持一致（对应 `packages/shared` 中的 `ApiErrorBody`）。
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.datasource.base import StockDataError

logger = logging.getLogger(__name__)

CODE_VALIDATION_ERROR = "VALIDATION_ERROR"
CODE_NOT_FOUND = "NOT_FOUND"
CODE_INTERNAL_ERROR = "INTERNAL_ERROR"

#: HTTP 状态码 -> 默认错误码
_STATUS_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: CODE_NOT_FOUND,
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: CODE_VALIDATION_ERROR,
    429: "TOO_MANY_REQUESTS",
    500: CODE_INTERNAL_ERROR,
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
}


class ApiError(Exception):
    """业务层可直接抛出的错误，会被统一转换成错误响应。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def register_error_handlers(app: FastAPI) -> None:
    """注册统一错误处理，保证任何异常都不会让请求直接崩溃。"""

    @app.exception_handler(ApiError)
    async def _handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        body: dict[str, object] = {"error": exc.code, "message": exc.message}
        if exc.details:
            body["details"] = exc.details
        return JSONResponse(status_code=exc.status_code, content=body)

    @app.exception_handler(StockDataError)
    async def _handle_stock_data_error(_request: Request, exc: StockDataError) -> JSONResponse:
        # 数据源异常统一降级为 503，而不是 500 —— 这是可预期的外部依赖问题
        logger.warning("股票数据源异常：%s", exc)
        return JSONResponse(
            status_code=503,
            content={"error": exc.code, "message": str(exc)},
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": CODE_VALIDATION_ERROR,
                "message": "请求参数不合法",
                "details": {"errors": jsonable_encoder(exc.errors())},
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        """把 FastAPI / Starlette 抛出的 HTTPException 也纳入统一结构。

        默认情况下 FastAPI 返回的是 `{"detail": ...}`，与本项目
        `{error, message}` 的约定不一致 —— 例如访问一个不存在的路由时。
        """
        if isinstance(exc.detail, dict) and "error" in exc.detail:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)

        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": _STATUS_CODES.get(exc.status_code, f"HTTP_{exc.status_code}"),
                "message": str(exc.detail),
            },
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("未处理的异常：%s", exc)
        return JSONResponse(
            status_code=500,
            content={"error": CODE_INTERNAL_ERROR, "message": "服务内部错误"},
        )
