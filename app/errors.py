"""统一的 API 错误类型，由 main 注册异常处理器转成 JSON。"""
from __future__ import annotations


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}

    def detail(self) -> dict:
        return {"code": self.code, "message": self.message, **self.extra}
