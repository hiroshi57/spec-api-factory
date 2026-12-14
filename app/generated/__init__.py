# 自動生成ファイル。手で直さないでください。
from importlib import import_module

MODULES = [
    "app.generated.create_client",
    "app.generated.delete_client",
    "app.generated.get_client",
    "app.generated.list_active_clients",
    "app.generated.list_ad_daily_stats",
    "app.generated.summarize_ad_stats_by_media",
    "app.generated.summarize_monthly_cost_by_client",
    "app.generated.summarize_weekly_stats",
    "app.generated.top_campaigns_by_cost",
    "app.generated.update_client",
]


def routers():
    return [import_module(m).router for m in MODULES]
