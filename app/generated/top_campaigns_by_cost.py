# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/TopCampaignsByCost.yaml
# 種類: aggregate
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db
from app.runtime.apierr import ApiError

NAME = "TopCampaignsByCost"
KIND = "aggregate"

SQL = """
SELECT
  t."campaign_name" AS "campaign_name",
  SUM(t."cost") AS "cost",
  COUNT(DISTINCT t."media") AS "media_count",
  MIN(t."stat_date") AS "first_day",
  RANK() OVER (ORDER BY SUM(t."cost") DESC NULLS FIRST) AS "rank"
FROM "ad_daily_stats" t
WHERE t."client_id" = %(client_id)s::bigint
  AND t."stat_date" >= %(date_from)s::date
  AND t."stat_date" <= %(date_to)s::date
  AND t."is_deleted" = FALSE
GROUP BY t."campaign_name"
ORDER BY SUM(t."cost") DESC NULLS FIRST, t."campaign_name" COLLATE "C" ASC NULLS LAST
LIMIT 5
"""

# 出力フィールドの型（JSON にするときの変換に使う）
OUT_TYPES: dict[str, tuple[str, int]] = {
    "campaign_name": ("text", 2),
    "cost": ("decimal", 2),
    "media_count": ("int", 2),
    "first_day": ("date", 2),
    "rank": ("int", 2),
}


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: Annotated[int, Strict(), Field(ge=-9223372036854775808, le=9223372036854775807)] = Field(description='クライアントID')
    date_from: datetime.date = Field(description='日付')
    date_to: datetime.date = Field(description='日付')


class Item(BaseModel):
    campaign_name: str = Field(description='キャンペーン名')
    cost: Optional[str] = Field(description='広告費（円）')
    media_count: int = Field(description='使った媒体の数')
    first_day: Optional[datetime.date] = Field(description='期間内で最初に出稿した日')
    rank: int


class Response(BaseModel):
    items: list[Item]


def _compute(row: dict[str, Any]) -> dict[str, Any]:
    return row


router = APIRouter()


@router.post(
    "/rpc/TopCampaignsByCost",
    response_model=Response,
    summary="\u671f\u9593\u5185\u3067\u8cbb\u7528\u306e\u591a\u3044\u30ad\u30e3\u30f3\u30da\u30fc\u30f3\u306e\u4e0a\u4f4d5\u4ef6",
    description="\u5b9a\u4f8b\u30ec\u30dd\u30fc\u30c8\u306e\u300c\u8cbb\u7528\u306e\u591a\u3044\u30ad\u30e3\u30f3\u30da\u30fc\u30f3 TOP5\u300d\u3002\u540c\u3058\u8cbb\u7528\u306f\u540c\u3058\u9806\u4f4d\u3067\u30016\u4f4d\u4ee5\u964d\u306f\u51fa\u3055\u306a\u3044\u3002",
    tags=["ads"],
    responses={401: {"description": "認証エラー"}, 422: {"description": "入力の誤り"}},
)
def handle(req: Request, _: None = Depends(auth.require)) -> dict[str, Any]:
    params: dict[str, Any] = req.model_dump()
    rows = db.fetch_all(SQL, params, NAME)
    return {"items": [conv.row_out(_compute(r), OUT_TYPES) for r in rows]}
