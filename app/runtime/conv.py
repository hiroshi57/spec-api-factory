"""DB の値 → JSON の値。小数は桁をそろえた文字列にする（浮動小数の誤差を出さない）。"""
from __future__ import annotations

import datetime
import decimal
from typing import Any


def dec_str(v: Any, scale: int) -> str:
    d = v if isinstance(v, decimal.Decimal) else decimal.Decimal(str(v))
    return format(d.quantize(decimal.Decimal(1).scaleb(-scale), rounding=decimal.ROUND_HALF_UP), "f")


def value_out(v: Any, typ: str, scale: int) -> Any:
    if v is None:
        return None
    if typ == "decimal":
        return dec_str(v, scale)
    if typ == "int":
        return int(v)
    if typ == "date" and isinstance(v, datetime.datetime):
        return v.date()
    return v


def row_out(row: dict[str, Any], types: dict[str, tuple[str, int]]) -> dict[str, Any]:
    return {k: value_out(row[k], *types[k]) for k in types}


def row_json(row: dict[str, Any], types: dict[str, tuple[str, int]]) -> dict[str, Any]:
    out = row_out(row, types)
    return {k: v.isoformat() if isinstance(v, datetime.date) else v for k, v in out.items()}


def row_out_any(row: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in row.items():
        if isinstance(v, decimal.Decimal):
            v = format(v, "f")
        elif isinstance(v, (datetime.date, datetime.datetime)):
            v = v.isoformat()
        out[k] = v
    return out
