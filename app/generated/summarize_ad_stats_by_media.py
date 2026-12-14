# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/SummarizeAdStatsByMedia.yaml
# 種類: aggregate
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db
from app.runtime.apierr import ApiError
from app.compute.summarize_ad_stats_by_media__cpa_band import summarize_ad_stats_by_media__cpa_band

NAME = "SummarizeAdStatsByMedia"
KIND = "aggregate"

SQL = """
SELECT
  t."media" AS "media",
  SUM(t."impressions") AS "impressions",
  SUM(t."clicks") AS "clicks",
  SUM(t."cost") AS "cost",
  SUM(t."conversions") AS "conversions",
  SUM(t."revenue") AS "revenue",
  COUNT(*) AS "days",
  COUNT(DISTINCT t."campaign_name") AS "campaigns",
  CASE WHEN SUM(t."impressions") = 0 THEN NULL ELSE factory_round_div(SUM(t."clicks"), SUM(t."impressions"), 4) END AS "ctr",
  CASE WHEN SUM(t."conversions") = 0 THEN NULL ELSE factory_round_div(SUM(t."cost"), SUM(t."conversions"), 0) END AS "cpa",
  CASE WHEN SUM(t."cost") = 0 THEN NULL ELSE factory_round_div(SUM(t."revenue"), SUM(t."cost"), 2) END AS "roas",
  RANK() OVER (ORDER BY SUM(t."cost") DESC NULLS FIRST) AS "cost_rank"
FROM "ad_daily_stats" t
WHERE t."client_id" = %(client_id)s::bigint
  AND t."stat_date" >= %(date_from)s::date
  AND t."stat_date" <= %(date_to)s::date
  AND t."is_deleted" = FALSE
GROUP BY t."media"
ORDER BY SUM(t."cost") DESC NULLS FIRST, t."media" COLLATE "C" ASC NULLS LAST
"""

# 出力フィールドの型（JSON にするときの変換に使う）
OUT_TYPES: dict[str, tuple[str, int]] = {
    "media": ("text", 2),
    "impressions": ("int", 2),
    "clicks": ("int", 2),
    "cost": ("decimal", 2),
    "conversions": ("int", 2),
    "revenue": ("decimal", 2),
    "days": ("int", 2),
    "campaigns": ("int", 2),
    "ctr": ("decimal", 4),
    "cpa": ("decimal", 0),
    "roas": ("decimal", 2),
    "cost_rank": ("int", 2),
    "cpa_band": ("text", 2),
}


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: Annotated[int, Strict(), Field(ge=-9223372036854775808, le=9223372036854775807)] = Field(description='クライアントID')
    date_from: datetime.date = Field(description='日付')
    date_to: datetime.date = Field(description='日付')


class Item(BaseModel):
    media: str = Field(description='媒体')
    impressions: Optional[int] = Field(description='表示回数')
    clicks: Optional[int] = Field(description='クリック数')
    cost: Optional[str] = Field(description='広告費（円）')
    conversions: Optional[int] = Field(description='CV数')
    revenue: Optional[str] = Field(description='売上の合計（全部未計測なら null）')
    days: int = Field(description='行数')
    campaigns: int = Field(description='キャンペーンの数')
    ctr: Optional[str] = Field(description='クリック率')
    cpa: Optional[str] = Field(description='CV 1件あたりの費用（円）')
    roas: Optional[str] = Field(description='費用1円あたりの売上')
    cost_rank: int = Field(description='費用の多い順の順位（同じ額は同じ順位）')
    cpa_band: Optional[str] = Field(description='CPA の評価')


class Response(BaseModel):
    items: list[Item]


def _compute(row: dict[str, Any]) -> dict[str, Any]:
    row["cpa_band"] = summarize_ad_stats_by_media__cpa_band(row["cpa"])
    return row


router = APIRouter()


@router.post(
    "/rpc/SummarizeAdStatsByMedia",
    response_model=Response,
    summary="\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u306e\u671f\u9593\u5185\u306e\u5e83\u544a\u5b9f\u7e3e\u3092\u5a92\u4f53\u3054\u3068\u306b\u5408\u8a08\u3057\u3001CTR\u30fbCPA\u30fbROAS\u30fb\u8cbb\u7528\u306e\u9806\u4f4d\u30fbCPA \u306e\u8a55\u4fa1\u3082\u8fd4\u3059",
    description="\u5b9a\u4f8b\u30ec\u30dd\u30fc\u30c8\u306e\u5a92\u4f53\u5225\u30b5\u30de\u30ea\u30fc\u8868\u306b\u4f7f\u3046\u3002\u5206\u6bcd\u304c0\u306e\u3068\u304d\u306e\u7387\u306f null\u3002\u524a\u9664\u6e08\u307f\u306e\u884c\u306f\u6570\u3048\u306a\u3044\u3002",
    tags=["ads"],
    responses={401: {"description": "認証エラー"}, 422: {"description": "入力の誤り"}},
)
def handle(req: Request, _: None = Depends(auth.require)) -> dict[str, Any]:
    params: dict[str, Any] = req.model_dump()
    rows = db.fetch_all(SQL, params, NAME)
    return {"items": [conv.row_out(_compute(r), OUT_TYPES) for r in rows]}
