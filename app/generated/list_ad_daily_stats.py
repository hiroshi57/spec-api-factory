# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/ListAdDailyStats.yaml
# 種類: list
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db
from app.runtime.apierr import ApiError

NAME = "ListAdDailyStats"
KIND = "list"

SQL = """
SELECT
  t."stat_date" AS "stat_date",
  "j_client_id"."client_name" AS "client_name",
  t."media" AS "media",
  t."campaign_name" AS "campaign_name",
  t."impressions" AS "impressions",
  t."clicks" AS "clicks",
  t."cost" AS "cost",
  t."conversions" AS "conversions"
FROM "ad_daily_stats" t
LEFT JOIN "clients" "j_client_id" ON "j_client_id"."id" = t."client_id"
WHERE t."client_id" = %(client_id)s::bigint
  AND t."stat_date" >= %(date_from)s::date
  AND t."stat_date" <= %(date_to)s::date
  AND (%(media)s::text[] IS NULL OR t."media" = ANY(%(media)s::text[]))
  AND (%(campaign_prefix)s::text IS NULL OR starts_with(t."campaign_name", %(campaign_prefix)s::text))
  AND t."is_deleted" = FALSE
ORDER BY t."stat_date" DESC NULLS FIRST, t."media" COLLATE "C" ASC NULLS LAST, t."id" ASC NULLS LAST
LIMIT %(_limit)s OFFSET %(_offset)s
"""

# 出力フィールドの型（JSON にするときの変換に使う）
OUT_TYPES: dict[str, tuple[str, int]] = {
    "stat_date": ("date", 2),
    "client_name": ("text", 2),
    "media": ("text", 2),
    "campaign_name": ("text", 2),
    "impressions": ("int", 2),
    "clicks": ("int", 2),
    "cost": ("decimal", 2),
    "conversions": ("int", 2),
}


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: Annotated[int, Strict(), Field(ge=-9223372036854775808, le=9223372036854775807)] = Field(description='クライアントID')
    date_from: datetime.date = Field(description='開始日（この日を含む）')
    date_to: datetime.date = Field(description='終了日（この日を含む）')
    media: Optional[list[Literal['google', 'yahoo', 'meta', 'line', 'tiktok']]] = Field(default=None, min_length=1, max_length=5, description='媒体')
    campaign_prefix: Optional[Annotated[str, Strict(), Field(max_length=200, pattern=r'^[^\x00]*$')]] = Field(default=None, description='キャンペーン名の先頭')
    page: Annotated[int, Strict(), Field(ge=1, le=100000, description="1 から始まるページ番号")] = 1
    page_size: Annotated[int, Strict(), Field(ge=1, le=500)] = 50


class Item(BaseModel):
    stat_date: datetime.date = Field(description='日付')
    client_name: Optional[str] = Field(description='クライアント名（クライアントが無ければ null）')
    media: str = Field(description='媒体')
    campaign_name: str = Field(description='キャンペーン名')
    impressions: int = Field(description='表示回数')
    clicks: int = Field(description='クリック数')
    cost: str = Field(description='広告費（円）')
    conversions: int = Field(description='CV数')


class Response(BaseModel):
    items: list[Item]
    next_page: Optional[int] = None


def _compute(row: dict[str, Any]) -> dict[str, Any]:
    return row


router = APIRouter()


@router.post(
    "/rpc/ListAdDailyStats",
    response_model=Response,
    summary="\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u306e\u5e83\u544a\u5b9f\u7e3e\u3092\u65e5\u5225\u30fb\u30ad\u30e3\u30f3\u30da\u30fc\u30f3\u5225\u306b\u4e00\u89a7\u3067\u8fd4\u3059\uff08\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u540d\u3064\u304d\uff09",
    description="\u5b9a\u4f8b\u30ec\u30dd\u30fc\u30c8\u306e\u660e\u7d30\u8868\u306b\u4f7f\u3046\u3002\u524a\u9664\u6e08\u307f\u306e\u884c\u306f\u51fa\u3055\u306a\u3044\u3002\u671f\u9593\u306f\u4e21\u7aef\u3092\u542b\u3080\u3002",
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
