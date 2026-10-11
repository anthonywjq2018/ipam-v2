# -*- coding: utf-8 -*-
"""统一业务异常：所有 API 错误均以 {"code": "...", "detail": "..."} 格式返回。"""


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
