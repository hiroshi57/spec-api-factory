# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/UpdateClient.yaml
# 種類: update（1つのトランザクションで実行する）
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db, idem
from app.runtime.apierr import ApiError

NAME = "UpdateClient"
KIND = "update"
IDEMPOTENT = False
STATUS = 200

SQL_LOCK = """
SELECT "version" AS "_v"
FROM "clients"
WHERE "id" = %(id)s
FOR UPDATE
"""

SQL_UPDATE = """
UPDATE "clients"
SET "client_code" = CASE WHEN %(_set_client_code)s THEN %(client_code)s::text ELSE "client_code" END,
    "client_name" = CASE WHEN %(_set_client_name)s THEN %(client_name)s::text ELSE "client_name" END,
    "industry" = CASE WHEN %(_set_industry)s THEN %(industry)s::text ELSE "industry" END,
    "is_active" = CASE WHEN %(_set_is_active)s THEN %(is_active)s::boolean ELSE "is_active" END,
    "version" = "version" + 1
WHERE "id" = %(id)s
RETURNING "id" AS "id", "client_code" AS "client_code", "client_name" AS "client_name", "industry" AS "industry", "is_active" AS "is_active", "version" AS "version"
"""

OUT_TYPES: dict[str, tuple[str, int]] = {
    "id": ("int", 2),
    "client_code": ("text", 2),
    "client_name": ("text", 2),
    "industry": ("text", 2),
    "is_active": ("bool", 2),
    "version": ("int", 2),
}
SETTABLE = ['client_code', 'client_name', 'industry', 'is_active']


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[int, Strict(), Field(ge=-9223372036854775808, le=9223372036854775807)] = Field(description='クライアントID（自動採番）')
    version: Annotated[int, Strict(), Field(ge=1, le=9223372036854775807)] = Field(description='読んだときの版')
    client_code: Annotated[str, Strict(), Field(max_length=20, pattern=r'^[^\x00]*$')] = Field(default=None, description='社内のクライアントコード（重複不可）')
    client_name: Annotated[str, Strict(), Field(max_length=100, pattern=r'^[^\x00]*$')] = Field(default=None, description='クライアント名')
    industry: Optional[Annotated[str, Strict(), Field(max_length=50, pattern=r'^[^\x00]*$')]] = Field(default=None, description='業種')
    is_active: Annotated[bool, Strict()] = Field(default=None, description='稼働中か')


class Item(BaseModel):
    id: int = Field(description='クライアントID（自動採番）')
    client_code: str = Field(description='社内のクライアントコード（重複不可）')
    client_name: str = Field(description='クライアント名')
    industry: Optional[str] = Field(description='業種')
    is_active: bool = Field(description='稼働中か')
    version: int = Field(description='楽観ロックの版（更新のたびに +1）')


class Response(BaseModel):
    item: Item


router = APIRouter()


@router.post(
    "/rpc/UpdateClient",
    response_model=Response,
    status_code=STATUS,
    summary="\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u3092\u66f4\u65b0\u3059\u308b\uff08\u9001\u3063\u305f\u9805\u76ee\u3060\u3051\u5909\u3048\u308b\u30fb\u697d\u89b3\u30ed\u30c3\u30af\uff09",
    description="\u7ba1\u7406\u753b\u9762\u306e\u7de8\u96c6\u3002\u753b\u9762\u3067\u8aad\u3093\u3060\u3068\u304d\u306e version \u3092\u9001\u308a\u3001\u305d\u306e\u9593\u306b\u307b\u304b\u306e\u4eba\u304c\u66f4\u65b0\u3057\u3066\u3044\u305f\u3089 409 \u3067\u6b62\u3081\u308b\u3002\n\u9001\u3089\u306a\u304b\u3063\u305f\u9805\u76ee\u306f\u305d\u306e\u307e\u307e\u3002\u696d\u7a2e\u306f null \u3092\u9001\u308b\u3068\u7a7a\u306b\u3067\u304d\u308b\u3002\n",
    tags=["ads"],
    responses={
        401: {"description": "認証エラー"},
        422: {"description": "入力の誤り（VALIDATION / REFERENCE_NOT_FOUND）"},
        404: {"description": "見つからない（NOT_FOUND）"},
        409: {"description": "競合（VERSION_CONFLICT / DUPLICATE）"},
    },
)
def handle(
    req: Request,
    _: None = Depends(auth.require),
) -> Any:
    params: dict[str, Any] = req.model_dump()
    for n in SETTABLE:  # 送られた項目だけ変える（送られなかった項目はそのまま）
        params[f"_set_{n}"] = n in req.model_fields_set
    with db.transaction(NAME) as cur:
        cur.execute(SQL_LOCK, params)
        locked = cur.fetchone()
        if locked is None:
            raise ApiError(404, "NOT_FOUND", "見つかりません")
        if locked["_v"] != params["version"]:
            raise ApiError(409, "VERSION_CONFLICT", "ほかの人が先に更新しました。読み直してください", field="version")
        row = db.execute_one(cur, SQL_UPDATE, params)
        body = {"item": conv.row_json(row, OUT_TYPES)}
    return JSONResponse(body, status_code=STATUS)
