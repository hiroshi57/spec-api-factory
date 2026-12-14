# AI が実装（Claude。この会話で factory implement と同じ手順・同じゲートで作成）。
# 手で直さず、直すときは設計書の rule と例を変えて python -m factory implement --force
import decimal


def summarize_ad_stats_by_media__cpa_band(cpa):
    if cpa is None:
        return "計測なし"
    value = decimal.Decimal(cpa)
    if value < 3000:
        return "良"
    if value < 10000:
        return "普通"
    return "要改善"
