# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/ListActiveClients.yaml
# 種類: list
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db
from app.runtime.apierr import ApiError

NAME = "ListActiveClients"
KIND = "list"

SQL = """
SELECT
  t."id" AS "id",
  t."client_code" AS "client_code",
  t."client_name" AS "client_name",
  t."industry" AS "industry"
FROM "clients" t
WHERE (%(industry)s::text IS NULL OR t."industry" = %(industry)s::text)
  AND (%(name_prefix)s::text IS NULL OR starts_with(t."client_name", %(name_prefix)s::text))
  AND t."is_active" = TRUE
ORDER BY t."client_name" COLLATE "C" ASC NULLS LAST, t."id" ASC NULLS LAST
LIMIT %(_limit)s OFFSET %(_offset)s
"""

# 出力フィールドの型（JSON にするときの変換に使う）
OUT_TYPES: dict[str, tuple[str, int]] = {
    "id": ("int", 2),
    "client_code": ("text", 2),
    "client_name": ("text", 2),
    "industry": ("text", 2),
}


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    industry: Optional[Annotated[str, Strict(), Field(max_length=50, pattern=r'^[^\x00]*$')]] = Field(default=None, description='業種')
    name_prefix: Optional[Annotated[str, Strict(), Field(max_length=100, pattern=r'^[^\x00]*$')]] = Field(default=None, description='クライアント名の先頭の文字（% や _ も文字として扱う）')
    page: Annotated[int, Strict(), Field(ge=1, le=100000, description="1 から始まるページ番号")] = 1
    page_size: Annotated[int, Strict(), Field(ge=1, le=1000)] = 100


class Item(BaseModel):
    id: int = Field(description='クライアントID（自動採番）')
    client_code: str = Field(description='社内のクライアントコード（重複不可）')
    client_name: str = Field(description='クライアント名')
    industry: Optional[str] = Field(description='業種')


class Response(BaseModel):
    items: list[Item]
    next_page: Optional[int] = None


def _compute(row: dict[str, Any]) -> dict[str, Any]:
    return row


router = APIRouter()


@router.post(
    "/rpc/ListActiveClients",
    response_model=Response,
    summary="\u7a3c\u50cd\u4e2d\u306e\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u3092\u540d\u524d\u9806\u3067\u4e00\u89a7\u306b\u3059\u308b",
    description="\u30ec\u30dd\u30fc\u30c8\u4f5c\u6210\u753b\u9762\u306e\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u9078\u629e\u306b\u4f7f\u3046\u3002\u696d\u7a2e\u3067\u7d5e\u308c\u3001\u540d\u524d\u306e\u524d\u65b9\u4e00\u81f4\u3067\u63a2\u305b\u308b\u3002",
    tags=["ads"],
    responses={401: {"description": "認証エラー"}, 422: {"description": "入力の誤り"}},
)
def handle(req: Request, _: None = Depends(auth.require)) -> dict[str, Any]:
    params: dict[str, Any] = req.model_dump()
    params["_limit"] = req.page_size + 1
    params["_offset"] = (req.page - 1) * req.page_size
    rows = db.fetch_all(SQL, params, NAME)
    has_next = len(rows) > req.page_size
    items = [conv.row_out(_compute(r), OUT_TYPES) for r in rows[: req.page_size]]
    return {"items": items, "next_page": req.page + 1 if has_next else None}
