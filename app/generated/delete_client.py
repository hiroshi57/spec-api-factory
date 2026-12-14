# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/DeleteClient.yaml
# 種類: delete（1つのトランザクションで実行する）
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db, idem
from app.runtime.apierr import ApiError

NAME = "DeleteClient"
KIND = "delete"
IDEMPOTENT = False
STATUS = 200

SQL_LOCK = """
SELECT "version" AS "_v"
FROM "clients"
WHERE "id" = %(id)s
FOR UPDATE
"""

SQL_IN_USE_AD_DAILY_STATS = """
SELECT 1 FROM "ad_daily_stats" WHERE "client_id" = %(id)s LIMIT 1
"""

SQL_DELETE = """
DELETE FROM "clients"
WHERE "id" = %(id)s
"""

OUT_TYPES: dict[str, tuple[str, int]] = {
}
SETTABLE = []


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[int, Strict(), Field(ge=-9223372036854775808, le=9223372036854775807)] = Field(description='クライアントID（自動採番）')
    version: Annotated[int, Strict(), Field(ge=1, le=9223372036854775807)] = Field(description='楽観ロックの版（更新のたびに +1）')


class Response(BaseModel):
    ok: bool


router = APIRouter()


@router.post(
    "/rpc/DeleteClient",
    response_model=Response,
    status_code=STATUS,
    summary="\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u3092\u524a\u9664\u3059\u308b\uff08\u5b9f\u7e3e\u304c\u6b8b\u3063\u3066\u3044\u308c\u3070\u6d88\u3055\u306a\u3044\u30fb\u697d\u89b3\u30ed\u30c3\u30af\uff09",
    description="\u8aa4\u3063\u3066\u4f5c\u3063\u305f\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u3092\u6d88\u3059\u3002\u5e83\u544a\u5b9f\u7e3e\u304b\u3089\u53c2\u7167\u3055\u308c\u3066\u3044\u308c\u3070 409 IN_USE\uff08\u5b9f\u7e3e\u304c\u5b64\u7acb\u3057\u306a\u3044\u3088\u3046\u306b\uff09\u3002",
    tags=["ads"],
    responses={
        401: {"description": "認証エラー"},
        422: {"description": "入力の誤り（VALIDATION / REFERENCE_NOT_FOUND）"},
        404: {"description": "見つからない（NOT_FOUND）"},
        409: {"description": "競合（VERSION_CONFLICT / IN_USE）"},
    },
)
def handle(
    req: Request,
    _: None = Depends(auth.require),
) -> Any:
    params: dict[str, Any] = req.model_dump()
    with db.transaction(NAME) as cur:
        cur.execute(SQL_LOCK, params)
        locked = cur.fetchone()
        if locked is None:
            raise ApiError(404, "NOT_FOUND", "見つかりません")
        if locked["_v"] != params["version"]:
            raise ApiError(409, "VERSION_CONFLICT", "ほかの人が先に更新しました。読み直してください", field="version")
        cur.execute(SQL_IN_USE_AD_DAILY_STATS, params)
        if cur.fetchone() is not None:
            raise ApiError(409, "IN_USE", "ad_daily_stats から参照されているので削除できません")
        cur.execute(SQL_DELETE, params)
        body: dict[str, Any] = {"ok": True}
    return JSONResponse(body, status_code=STATUS)
