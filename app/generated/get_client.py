# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/GetClient.yaml
# 種類: get
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db
from app.runtime.apierr import ApiError

NAME = "GetClient"
KIND = "get"

SQL = """
SELECT
  t."id" AS "id",
  t."client_code" AS "client_code",
  t."client_name" AS "client_name",
  t."industry" AS "industry",
  t."is_active" AS "is_active",
  t."version" AS "version"
FROM "clients" t
WHERE t."id" = %(id)s::bigint
LIMIT 1
"""

# 出力フィールドの型（JSON にするときの変換に使う）
OUT_TYPES: dict[str, tuple[str, int]] = {
    "id": ("int", 2),
    "client_code": ("text", 2),
    "client_name": ("text", 2),
    "industry": ("text", 2),
    "is_active": ("bool", 2),
    "version": ("int", 2),
}


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[int, Strict(), Field(ge=-9223372036854775808, le=9223372036854775807)] = Field(description='クライアントID（自動採番）')


class Item(BaseModel):
    id: int = Field(description='クライアントID（自動採番）')
    client_code: str = Field(description='社内のクライアントコード（重複不可）')
    client_name: str = Field(description='クライアント名')
    industry: Optional[str] = Field(description='業種')
    is_active: bool = Field(description='稼働中か')
    version: int = Field(description='楽観ロックの版（更新のたびに +1）')


class Response(BaseModel):
    item: Item


def _compute(row: dict[str, Any]) -> dict[str, Any]:
    return row


router = APIRouter()


@router.post(
    "/rpc/GetClient",
    response_model=Response,
    summary="\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u30921\u4ef6\u8fd4\u3059\u3002\u7121\u3051\u308c\u3070 404",
    description="\u30ec\u30dd\u30fc\u30c8\u306e\u8868\u7d19\u306b\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u540d\u3092\u51fa\u3059\u3002\u66f4\u65b0\u753b\u9762\u3067\u306f version \u3092\u8aad\u3093\u3067\u3001\u66f4\u65b0\u306e\u3068\u304d\u306b\u9001\u308a\u8fd4\u3059\u3002",
    tags=["ads"],
    responses={401: {"description": "認証エラー"}, 422: {"description": "入力の誤り"}, 404: {"description": "見つからない"}},
)
def handle(req: Request, _: None = Depends(auth.require)) -> dict[str, Any]:
    params: dict[str, Any] = req.model_dump()
    rows = db.fetch_all(SQL, params, NAME)
    if not rows:
        raise ApiError(404, "NOT_FOUND", "見つかりません")
    return {"item": conv.row_out(_compute(rows[0]), OUT_TYPES)}
