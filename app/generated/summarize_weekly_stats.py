# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/SummarizeWeeklyStats.yaml
# 種類: aggregate
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db
from app.runtime.apierr import ApiError

NAME = "SummarizeWeeklyStats"
KIND = "aggregate"

SQL = """
SELECT
  (date_trunc('week', t."stat_date"))::date AS "week",
  SUM(t."impressions") AS "impressions",
  SUM(t."clicks") AS "clicks",
  SUM(t."cost") AS "cost",
  CASE WHEN SUM(t."impressions") = 0 THEN NULL ELSE factory_round_div(SUM(t."clicks"), SUM(t."impressions"), 4) END AS "ctr"
FROM "ad_daily_stats" t
WHERE t."client_id" = %(client_id)s::bigint
  AND t."stat_date" >= %(date_from)s::date
  AND t."stat_date" <= %(date_to)s::date
  AND (%(media)s::text[] IS NULL OR t."media" = ANY(%(media)s::text[]))
  AND t."is_deleted" = FALSE
GROUP BY (date_trunc('week', t."stat_date"))::date
ORDER BY (date_trunc('week', t."stat_date"))::date ASC NULLS LAST
"""

# 出力フィールドの型（JSON にするときの変換に使う）
OUT_TYPES: dict[str, tuple[str, int]] = {
    "week": ("date", 2),
    "impressions": ("int", 2),
    "clicks": ("int", 2),
    "cost": ("decimal", 2),
    "ctr": ("decimal", 4),
}


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: Annotated[int, Strict(), Field(ge=-9223372036854775808, le=9223372036854775807)] = Field(description='クライアントID')
    date_from: datetime.date = Field(description='日付')
    date_to: datetime.date = Field(description='日付')
    media: Optional[list[Literal['google', 'yahoo', 'meta', 'line', 'tiktok']]] = Field(default=None, min_length=1, max_length=5, description='媒体')


class Item(BaseModel):
    week: datetime.date = Field(description='週（その週の月曜日）')
    impressions: Optional[int] = Field(description='表示回数')
    clicks: Optional[int] = Field(description='クリック数')
    cost: Optional[str] = Field(description='広告費（円）')
    ctr: Optional[str]


class Response(BaseModel):
    items: list[Item]


def _compute(row: dict[str, Any]) -> dict[str, Any]:
    return row


router = APIRouter()


@router.post(
    "/rpc/SummarizeWeeklyStats",
    response_model=Response,
    summary="\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u306e\u9031\u3054\u3068\uff08\u6708\u66dc\u306f\u3058\u307e\u308a\uff09\u306e\u8868\u793a\u30fb\u30af\u30ea\u30c3\u30af\u30fb\u8cbb\u7528",
    description="\u9031\u6b21\u306e\u5b9a\u4f8b\u3067\u63a8\u79fb\u306e\u30b0\u30e9\u30d5\u306b\u4f7f\u3046\u3002\u9031\u306f\u6708\u66dc\u306f\u3058\u307e\u308a\u3067\u3001\u5e74\u3092\u307e\u305f\u3050\u9031\u3082\u305d\u306e\u307e\u307e1\u3064\u306e\u9031\u3002",
    tags=["ads"],
    responses={401: {"description": "認証エラー"}, 422: {"description": "入力の誤り"}},
)
def handle(req: Request, _: None = Depends(auth.require)) -> dict[str, Any]:
    params: dict[str, Any] = req.model_dump()
    rows = db.fetch_all(SQL, params, NAME)
    return {"items": [conv.row_out(_compute(r), OUT_TYPES) for r in rows]}
