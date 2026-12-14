"""ランダムな準備データと入力を作る。
- 値の種類を少なくして、同じ値・0・NULL がよく出るようにする（同点の並び・分母0・NULL の合計を試す）
- ときどき境界の値（最大・最小・桁いっぱい・長い文字・記号・絵文字・SQL っぽい文字列）を混ぜる
"""
from __future__ import annotations

import datetime
import decimal
import random
from typing import Any

from .model import INT_MAX, Column, Domain, Spec, resolve

BASE_DATE = datetime.date(2026, 11, 1)
TEXT_POOL = ["A社", "B社", "a", "Z", "Abc", "abc", "広告", "検索", "", "ア", "あ", "ｱ"]
TEXT_EDGE = ["O'Reilly", "100%", "a_b", "back\\slash", "'; DROP TABLE clients; --", "😀絵文字", "Ａ全角", " 前後空白 ", "%", "_"]
DATE_EDGE = [datetime.date(1900, 1, 1), datetime.date(2099, 12, 31), datetime.date(2026, 10, 31),
             datetime.date(2026, 12, 31), datetime.date(2027, 1, 1), datetime.date(2026, 12, 28)]


def _clip(vals: list, c: Column) -> list:
    out = []
    for v in vals:
        if c.min is not None and v < c.min:
            continue
        if c.max is not None and v > c.max:
            continue
        out.append(v)
    return out


def pool(tname: str, cname: str, c: Column, domain: Domain) -> list[Any]:
    t = domain.tables[tname]
    if c.enum:
        return list(c.enum)
    if c.type == "int":
        if cname in t.primary_key:
            return list(range(1, 13))
        if c.references:
            return [1, 2, 3, 99]  # 99 は親が無い（LEFT JOIN で null）
        return _clip([0, 0, 1, 2, 3, 7, 100], c) or [int(c.min or 0)]
    if c.type == "decimal":
        q = decimal.Decimal(1).scaleb(-c.scale)
        return _clip([decimal.Decimal(x).quantize(q) for x in ("0", "0", "1", "2.5", "3.33", "10", "999.99")], c)
    if c.type == "text":
        return [x for x in TEXT_POOL if len(x) <= (c.max_length or 10**9)]
    if c.type == "date":
        return [BASE_DATE + datetime.timedelta(days=i) for i in range(6)]
    return [True, False]


def edge(tname: str, cname: str, c: Column, domain: Domain) -> list[Any]:
    """境界の値（その列に入る範囲で）。"""
    t = domain.tables[tname]
    if c.enum or cname in t.primary_key or c.references or c.type == "bool":
        return []
    if c.type == "int":
        lo = int(c.min) if c.min is not None else -(2**31)
        hi = int(c.max) if c.max is not None else INT_MAX
        return [lo, min(hi, 2**53 + 1), hi]
    if c.type == "decimal":
        big = decimal.Decimal("9" * (c.precision - c.scale) + ("." + "9" * c.scale if c.scale else ""))
        small = decimal.Decimal(1).scaleb(-c.scale)
        return _clip([big, small, decimal.Decimal("0.5") if c.scale else decimal.Decimal(1)], c)
    if c.type == "text":
        n = c.max_length or 300
        return [x for x in TEXT_EDGE if len(x) <= n] + ["長" * n]
    if c.type == "date":
        return DATE_EDGE
    return []


def dataset(rng: random.Random, domain: Domain, n_max: int = 20) -> dict[str, list[dict]]:
    data: dict[str, list[dict]] = {}
    for tname, t in domain.tables.items():
        n = rng.randint(0, n_max)
        subs = {}
        for cname, c in t.columns.items():
            full = pool(tname, cname, c, domain)
            k = 1 if rng.random() < 0.3 else rng.randint(1, len(full))  # 3割は1種類だけ＝同点が必ず出る
            subs[cname] = rng.sample(full, k)
            if rng.random() < 0.15:
                subs[cname] += edge(tname, cname, c, domain)
        rows = []
        uniq_seen: set = set()
        for i in range(1, n + 1):
            r: dict[str, Any] = {}
            for cname, c in t.columns.items():
                if cname in t.primary_key and c.type == "int":
                    r[cname] = i
                elif c.nullable and rng.random() < 0.2:
                    r[cname] = None
                else:
                    r[cname] = rng.choice(subs[cname])
            ok = True
            for u in t.unique:  # 一意の列は重ならないように
                key = tuple(r[c] for c in u)
                if key in uniq_seen:
                    ok = False
                uniq_seen.add(key)
            if ok:
                rows.append(r)
        rng.shuffle(rows)  # 入れる順を主キー順にしない（並びの決め手が抜けたら気づけるように）
        data[tname] = rows
    return data


def _value(rng: random.Random, spec: Spec, domain: Domain, column: str) -> Any:
    f = resolve(spec, domain, column)
    assert f
    if f.kind == "base":
        pl = pool(spec.source, column, f.col, domain)
        if rng.random() < 0.15:
            pl = pl + edge(spec.source, column, f.col, domain)
    elif f.kind == "lookup":
        lk = spec.lookup[column]
        ptab = domain.tables[spec.source].columns[lk.via].references.split(".")[0]  # type: ignore[union-attr]
        pl = pool(ptab, lk.column, f.col, domain)
    else:
        pl = [BASE_DATE.replace(day=1), datetime.date(2026, 10, 26), datetime.date(2026, 12, 1)]
    return rng.choice(pl)


def request(rng: random.Random, spec: Spec, domain: Domain, data: dict | None = None) -> dict[str, Any]:
    if spec.is_command:
        return command_request(rng, spec, domain, data or {})[0]
    req: dict[str, Any] = {}
    present = (data or {}).get(spec.source, [])

    def pick(column: str) -> Any:
        # 半分はデータに実際にある値から選ぶ（絞り込みが当たる入力を増やす）
        f = resolve(spec, domain, column)
        if present and f and f.kind == "base" and rng.random() < 0.5:
            vals = [r[column] for r in present if r.get(column) is not None]
            if vals:
                return rng.choice(vals)
        return _value(rng, spec, domain, column)

    for name, p in spec.params.items():
        if not p.required and rng.random() < 0.35:
            continue
        if p.filter == "in":
            vals = list({str(v): v for v in (pick(p.column) for _ in range(6))}.values())
            req[name] = vals[: rng.randint(1, min(p.max_items or 1, len(vals)))]
        elif p.filter == "prefix":
            v = pick(p.column)
            req[name] = v[: rng.randint(0, len(v))] if isinstance(v, str) else v
        else:
            req[name] = pick(p.column)
    if spec.kind == "list":
        assert spec.paging
        req["page_size"] = rng.choice([1, 2, 3, 5, min(spec.paging.default, spec.paging.max)])
        req["page"] = rng.choice([1, 1, 2, 3])
    return req


def command_request(rng: random.Random, spec: Spec, domain: Domain, data: dict) -> tuple[dict, set[str]]:
    """登録・更新・削除の入力と、送った項目の集合（更新で「送らなかった＝そのまま」を試す）。"""
    t = domain.tables[spec.source]
    rows = data.get(spec.source, [])
    target = rng.choice(rows) if rows and rng.random() < 0.8 else None
    req: dict[str, Any] = {}
    sent: set[str] = set()
    for n, p in spec.params.items():
        c = t.columns[p.column]
        if p.column in t.primary_key:
            req[n] = target[p.column] if target else 999
        elif p.column == spec.lock:
            cur = target[p.column] if target else 1
            req[n] = cur if rng.random() < 0.75 else cur + rng.choice([-1, 1])
            req[n] = max(req[n], 1)
        elif spec.kind == "update" and not p.required and rng.random() < 0.4:
            continue  # 送らない＝そのまま
        elif c.nullable and rng.random() < 0.2:
            req[n] = None
        else:
            pl = pool(spec.source, p.column, c, domain)
            if rng.random() < 0.15:
                pl = pl + edge(spec.source, p.column, c, domain)
            req[n] = rng.choice(pl)
        sent.add(n)
    return req, sent


def to_json(v: Any) -> Any:
    if isinstance(v, decimal.Decimal):
        return str(v)
    if isinstance(v, datetime.date):
        return v.isoformat()
    if isinstance(v, list):
        return [to_json(x) for x in v]
    if isinstance(v, dict):
        return {k: to_json(x) for k, x in v.items()}
    return v
