# 自動生成ファイル。手で直さないでください（直すときは設計書を変えて再生成）。
# 設計書: design/ads/SummarizeMonthlyCostByClient.yaml
# 種類: aggregate
from __future__ import annotations

import datetime
import decimal
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, Strict

from app.runtime import auth, conv, db
from app.runtime.apierr import ApiError

NAME = "SummarizeMonthlyCostByClient"
KIND = "aggregate"

SQL = """
SELECT
  (date_trunc('month', t."stat_date"))::date AS "month",
  t."client_id" AS "client_id",
  "j_client_id"."client_name" AS "client_name",
  SUM(t."cost") AS "cost",
  SUM(t."conversions") AS "conversions",
  CASE WHEN SUM(t."conversions") = 0 THEN NULL ELSE factory_round_div(SUM(t."cost"), SUM(t."conversions"), 0) END AS "cpa"
FROM "ad_daily_stats" t
LEFT JOIN "clients" "j_client_id" ON "j_client_id"."id" = t."client_id"
WHERE t."stat_date" >= %(date_from)s::date
  AND t."stat_date" <= %(date_to)s::date
  AND (%(industry)s::text IS NULL OR "j_client_id"."industry" = %(industry)s::text)
  AND t."is_deleted" = FALSE
GROUP BY (date_trunc('month', t."stat_date"))::date, t."client_id", "j_client_id"."client_name"
ORDER BY (date_trunc('month', t."stat_date"))::date ASC NULLS LAST, SUM(t."cost") DESC NULLS FIRST, t."client_id" ASC NULLS LAST
"""

# 出力フィールドの型（JSON にするときの変換に使う）
OUT_TYPES: dict[str, tuple[str, int]] = {
    "month": ("date", 2),
    "client_id": ("int", 2),
    "client_name": ("text", 2),
    "cost": ("decimal", 2),
    "conversions": ("int", 2),
    "cpa": ("decimal", 0),
}


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date_from: datetime.date = Field(description='日付')
    date_to: datetime.date = Field(description='日付')
    industry: Optional[Annotated[str, Strict(), Field(max_length=50, pattern=r'^[^\x00]*$')]] = Field(default=None, description='業種で絞る')


class Item(BaseModel):
    month: datetime.date = Field(description='月（その月の1日）')
    client_id: int = Field(description='クライアントID')
    client_name: Optional[str] = Field(description='クライアント名')
    cost: Optional[str] = Field(description='広告費（円）')
    conversions: Optional[int] = Field(description='CV数')
    cpa: Optional[str]


class Response(BaseModel):
    items: list[Item]


def _compute(row: dict[str, Any]) -> dict[str, Any]:
    return row


router = APIRouter()


@router.post(
    "/rpc/SummarizeMonthlyCostByClient",
    response_model=Response,
    summary="\u6708\u3054\u3068\u30fb\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u3054\u3068\u306e\u5e83\u544a\u8cbb\u3068 CV\uff08\u30af\u30e9\u30a4\u30a2\u30f3\u30c8\u540d\u30fb\u696d\u7a2e\u3064\u304d\uff09",
    description="\u7d4c\u55b6\u4f1a\u8b70\u306e\u6708\u6b21\u8cc7\u6599\u7528\u3002\u4ee5\u524d\u306f JOIN \u304c\u8981\u308b\u306e\u3067\u9003\u3052\u9053\uff08\u76f4\u63a5 SQL\uff09\u3067\u66f8\u3044\u3066\u3044\u305f\u304c\u3001\nlookup\uff08\u591a\u5bfe\u4e00\u306e\u4ed8\u3051\u8db3\u3057\uff09\u3068 buckets\uff08\u6708\u306e\u533a\u5207\u308a\uff09\u3067\u6c7a\u307e\u3063\u305f\u5f62\u306b\u3067\u304d\u308b\u3088\u3046\u306b\u306a\u3063\u305f\u3002\n",
    tags=["ads"],
    responses={401: {"description": "認証エラー"}, 422: {"description": "入力の誤り"}},
)
def handle(req: Request, _: None = Depends(auth.require)) -> dict[str, Any]:
    params: dict[str, Any] = req.model_dump()
    rows = db.fetch_all(SQL, params, NAME)
    return {"items": [conv.row_out(_compute(r), OUT_TYPES) for r in rows]}
