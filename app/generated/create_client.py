# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/CreateClient.yaml
# 種類: create（1つのトランザクションで実行する）
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db, idem
from app.runtime.apierr import ApiError

NAME = "CreateClient"
KIND = "create"
IDEMPOTENT = True
STATUS = 201

SQL_INSERT = """
INSERT INTO "clients" ("client_code", "client_name", "industry", "is_active", "version")
VALUES (%(client_code)s, %(client_name)s, %(industry)s, %(is_active)s, 1)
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
SETTABLE = []


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_code: Annotated[str, Strict(), Field(max_length=20, pattern=r'^[^\x00]*$')] = Field(description='社内のクライアントコード（重複不可）')
    client_name: Annotated[str, Strict(), Field(max_length=100, pattern=r'^[^\x00]*$')] = Field(description='クライアント名')
    industry: Optional[Annotated[str, Strict(), Field(max_length=50, pattern=r'^[^\x00]*$')]] = Field(default=None, description='業種')
    is_active: Annotated[bool, Strict()] = Field(description='稼働中か')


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
    "/rpc/CreateClient",
    response_model=Response,
    status_code=STATUS,
    summary="\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u3092\u767b\u9332\u3059\u308b\uff08\u540c\u3058 Idempotency-Key \u306a\u3089\u4e8c\u91cd\u767b\u9332\u3057\u306a\u3044\uff09",
    description="\u55b6\u696d\u7ba1\u7406\u304b\u3089\u65b0\u898f\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u3092\u767b\u9332\u3059\u308b\u3002\u901a\u4fe1\u304c\u5207\u308c\u3066\u518d\u9001\u3055\u308c\u3066\u30821\u4ef6\u3060\u3051\u4f5c\u3089\u308c\u308b\u3088\u3046\u3001\nIdempotency-Key \u30d8\u30c3\u30c0\u30fc\u3092\u5fc5\u9808\u306b\u3059\u308b\u3002\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u30b3\u30fc\u30c9\u304c\u65e2\u306b\u3042\u308c\u3070 409\u3002\n",
    tags=["ads"],
    responses={
        401: {"description": "認証エラー"},
        422: {"description": "入力の誤り（VALIDATION / REFERENCE_NOT_FOUND / IDEMPOTENCY_KEY_REUSED）"},
        409: {"description": "競合（VERSION_CONFLICT / DUPLICATE）"},
    },
)
def handle(
    req: Request,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key", max_length=200),
    _: None = Depends(auth.require),
) -> Any:
    params: dict[str, Any] = req.model_dump()
    if not idempotency_key:
        raise ApiError(422, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key ヘッダーが必要です")
    with db.transaction(NAME) as cur:
        saved = idem.claim(cur, idempotency_key, NAME, req.model_dump(mode="json"))
        if saved is not None:
            return JSONResponse(saved[1], status_code=saved[0])
        row = db.execute_one(cur, SQL_INSERT, params)
        body = {"item": conv.row_json(row, OUT_TYPES)}
        idem.save(cur, idempotency_key, STATUS, body)
    return JSONResponse(body, status_code=STATUS)
