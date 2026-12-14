"""API のエラー。本文はいつも {"error": {"code", "message", "field"?, "request_id"}} の形。"""
from __future__ import annotations

from typing import Any, Optional


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, field: Optional[str] = None, extra: Any = None):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message, self.field, self.extra = status, code, message, field, extra

    def body(self, request_id: str = "") -> dict[str, Any]:
        e: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.field:
            e["field"] = self.field
        if self.extra is not None:
            e["details"] = self.extra
        if request_id:
            e["request_id"] = request_id
        return {"error": e}
