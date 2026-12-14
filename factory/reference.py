"""参照実装: 設計書の意味を Python でそのまま計算する（SQL とは別の作り）。
差分テストで「生成された API の答え」と「この答え」を突き合わせる。
登録・更新・削除は、テーブルの状態（行の一覧）を受け取り、実行後の状態も返す。
"""
from __future__ import annotations

import copy
import datetime
import decimal
import hashlib
import importlib
import json
from typing import Any, Optional

from .model import INT_MAX, Domain, Spec, output_fields

CTX = decimal.Context(prec=60)


def _dec_str(v: Any, scale: int) -> str:
    d = v if isinstance(v, decimal.Decimal) else decimal.Decimal(str(v))
    return format(d.quantize(decimal.Decimal(1).scaleb(-scale), rounding=decimal.ROUND_HALF_UP), "f")


def _json(v: Any, typ: str, scale: int) -> Any:
    if v is None:
        return None
    if typ == "decimal":
        return _dec_str(v, scale)
    if isinstance(v, datetime.date):
        return v.isoformat()
    return v


def _bucket(d: Optional[datetime.date], trunc: str) -> Optional[datetime.date]:
    if d is None:
        return None
    if trunc == "month":
        return d.replace(day=1)
    return d - datetime.timedelta(days=d.weekday())  # 週は月曜はじまり（Postgres の date_trunc('week') と同じ）


def _augment(spec: Spec, domain: Domain, tables: dict[str, list[dict]]) -> list[dict]:
    t = domain.tables[spec.source]
    parents: dict[str, dict[Any, dict]] = {}
    for lk in spec.lookup.values():
        ptab, pcol = t.columns[lk.via].references.split(".")  # type: ignore[union-attr]
        parents.setdefault(lk.via, {r[pcol]: r for r in tables.get(ptab, [])})
    out = []
    for r in tables.get(spec.source, []):
        x = dict(r)
        for n, lk in spec.lookup.items():
            p = parents[lk.via].get(r[lk.via])
            x[n] = p[lk.column] if p else None
        for n, b in spec.buckets.items():
            x[n] = _bucket(r[b.column], b.trunc)
        out.append(x)
    return out


def _match(row: dict, spec: Spec, req: dict) -> bool:
    for name, p in spec.params.items():
        v = req.get(name)
        if v is None:
            continue
        x = row[p.column]
        if x is None:
            return False
        f = p.filter
        if (f == "eq" and not x == v) or (f == "in" and x not in v) or (f == "gte" and not x >= v) \
                or (f == "lte" and not x <= v) or (f == "gt" and not x > v) or (f == "lt" and not x < v) \
                or (f == "prefix" and not x.startswith(v)):
            return False
    for fx in spec.fixed:
        if row[fx.column] is None or row[fx.column] != fx.value:
            return False
    return True


def _text_key(v: Any) -> Any:
    # COLLATE "C" ＝ UTF-8 のバイト順 ＝ Unicode の符号位置の順
    return v.encode("utf-8") if isinstance(v, str) else v


def _sort(rows: list[dict], order: list) -> list[dict]:
    # ASC は NULL を最後、DESC は NULL を最初（SQL 側と同じ約束）
    out = list(rows)
    for o in reversed(order):
        out.sort(key=lambda r, f=o.field: (r[f] is None, _text_key(r[f])), reverse=(o.dir == "desc"))
    return out


def _agg(fn: str, vals: list) -> Any:
    if fn == "count":
        return len(vals)
    nn = [v for v in vals if v is not None]
    if fn == "count_distinct":
        return len(set(nn))
    if not nn:
        return None
    if fn == "sum":
        return sum(nn[1:], nn[0])
    key = _text_key
    return min(nn, key=key) if fn == "min" else max(nn, key=key)


def _ratio(num: Any, den: Any, scale: int) -> Any:
    if num is None or den is None or den == 0:
        return None
    q = CTX.divide(decimal.Decimal(num), decimal.Decimal(den))
    return q.quantize(decimal.Decimal(1).scaleb(-scale), rounding=decimal.ROUND_HALF_UP)


def _rank(rows: list[dict], by: list) -> list[int]:
    """RANK(): 同じ値は同じ順位、次は飛ばす。"""
    srt = _sort([dict(r, __i=i) for i, r in enumerate(rows)], by)
    ranks = [0] * len(rows)
    prev, prev_rank = None, 0
    for pos, r in enumerate(srt, 1):
        key = tuple(r[o.field] for o in by)
        if key != prev:
            prev, prev_rank = key, pos
        ranks[r["__i"]] = prev_rank
    return ranks


def _computes(spec: Spec, row: dict) -> dict:
    from .generate import compute_fn

    for n, c in spec.computes.items():
        fn = compute_fn(spec, n)
        mod = importlib.import_module(f"app.compute.{fn}")
        row[n] = getattr(mod, fn)(*(row[a] for a in c.args))
    return row


def answer(spec: Spec, domain: Domain, tables: dict[str, list[dict]], req: dict) -> tuple[int, Any]:
    """参照系: (HTTP ステータス, 本文) を返す。"""
    of = output_fields(spec, domain)
    rows = [r for r in _augment(spec, domain, tables) if _match(r, spec, req)]

    def out(r: dict) -> dict:
        r = _computes(spec, r)
        return {k: _json(r[k], c.type, c.scale) for k, c in of.items()}

    if spec.kind == "get":
        return (200, {"item": out(rows[0])}) if rows else (404, {"error": {"code": "NOT_FOUND"}})

    if spec.kind == "list":
        rows = _sort(rows, spec.order)
        size, page = req["page_size"], req["page"]
        chunk = rows[(page - 1) * size : page * size + 1]
        has_next = len(chunk) > size
        return 200, {"items": [out(r) for r in chunk[:size]], "next_page": page + 1 if has_next else None}

    if spec.kind == "aggregate":
        groups: dict[tuple, list[dict]] = {}
        if not spec.group_by:
            groups[()] = rows
        for r in rows if spec.group_by else []:
            groups.setdefault(tuple(r[g] for g in spec.group_by), []).append(r)
        res = []
        for key, grp in groups.items():
            o: dict[str, Any] = dict(zip(spec.group_by, key))
            for mname, m in spec.measures.items():
                o[mname] = _agg(m.fn, [r[m.column] for r in grp] if m.column else grp)
            for dname, d in spec.derived.items():
                o[dname] = _ratio(o[d.ratio[0]], o[d.ratio[1]], d.scale)
            res.append(o)
        if spec.rank:
            for r, rk in zip(res, _rank(res, spec.rank.by)):
                r[spec.rank.name] = rk
        res = _sort(res, spec.order)
        if spec.limit:
            res = res[: spec.limit]
        return 200, {"items": [out(r) for r in res]}

    raise ValueError(f"参照実装のない種類です: {spec.kind}")


# ---------------- 登録・更新・削除 ----------------
def _err(status: int, code: str) -> tuple[int, Any]:
    return status, {"error": {"code": code}}


def command(spec: Spec, domain: Domain, tables: dict[str, list[dict]], req: dict, fields_set: set[str],
            idem_key: Optional[str] = None, idem_store: Optional[dict] = None) -> tuple[int, Any, dict[str, list[dict]]]:
    """(ステータス, 本文, 実行後のテーブル)。エラーなら本文は {"error": {"code"}} だけ（比べるのは code）。"""
    state = copy.deepcopy(tables)
    t = domain.tables[spec.source]
    rows = state.setdefault(spec.source, [])
    of = output_fields(spec, domain)
    pk = t.primary_key
    col_of = {n: p.column for n, p in spec.params.items()}
    by_col = {p.column: n for n, p in spec.params.items()}
    status_ok = 201 if spec.kind == "create" else 200

    if spec.idempotent:
        if not idem_key:
            return (*_err(422, "IDEMPOTENCY_KEY_REQUIRED"), tables)
        h = hashlib.sha256(json.dumps(_json_req(req), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        store = idem_store if idem_store is not None else {}
        if idem_key in store:
            api, hh, st, body = store[idem_key]
            if api != spec.name or hh != h:
                return (*_err(422, "IDEMPOTENCY_KEY_REUSED"), tables)
            return st, body, tables

    # 参照先の確認
    for n, p in spec.params.items():
        c = t.columns[p.column]
        if c.references and req.get(n) is not None and (spec.kind == "create" or n in fields_set):
            ptab, pcol = c.references.split(".")
            if not any(r[pcol] == req[n] for r in state.get(ptab, [])):
                return (*_err(422, "REFERENCE_NOT_FOUND"), tables)

    def unique_ok(new: dict, ignore: Optional[dict]) -> bool:
        for u in [pk] + t.unique:
            key = tuple(new[c] for c in u)
            if any(r is not ignore and tuple(r[c] for c in u) == key for r in rows):
                return False
        return True

    def out(r: dict) -> dict:
        return {k: _json(r[k], c.type, c.scale) for k, c in of.items()}

    if spec.kind == "create":
        new: dict[str, Any] = {}
        for cname, c in t.columns.items():
            if c.generated:
                new[cname] = max([r[cname] for r in rows] + [0]) + 1
            elif cname == spec.lock:
                new[cname] = 1
            else:
                new[cname] = req.get(by_col[cname]) if cname in by_col else None
        if not unique_ok(new, None):
            return (*_err(409, "DUPLICATE"), tables)
        rows.append(new)
        body: Any = {"item": out(new)} if spec.output else {"ok": True}
    else:
        key = {c: req[by_col[c]] for c in pk}
        target = next((r for r in rows if all(r[c] == v for c, v in key.items())), None)
        if target is None:
            return (*_err(404, "NOT_FOUND"), tables)
        if spec.lock and target[spec.lock] != req[by_col[spec.lock]]:
            return (*_err(409, "VERSION_CONFLICT"), tables)
        if spec.kind == "update":
            new = dict(target)
            for n, cname in col_of.items():
                if cname in pk or cname == spec.lock or n not in fields_set:
                    continue
                new[cname] = req.get(n)
            if spec.lock:
                new[spec.lock] = target[spec.lock] + 1
                if new[spec.lock] > INT_MAX:  # bigint をあふれる（DB は NumericValueOutOfRange）
                    return (*_err(422, "OUT_OF_RANGE"), tables)
            if not unique_ok(new, target):
                return (*_err(409, "DUPLICATE"), tables)
            rows[rows.index(target)] = new
            body = {"item": out(new)} if spec.output else {"ok": True}
        else:
            for tname, ot in domain.tables.items():
                for cname, c in ot.columns.items():
                    if c.references == f"{spec.source}.{pk[0]}" and any(r[cname] == target[pk[0]] for r in state.get(tname, [])):
                        return (*_err(409, "IN_USE"), tables)
            rows.remove(target)
            body = {"ok": True}
    if spec.idempotent and idem_store is not None:
        idem_store[idem_key] = (spec.name, h, status_ok, body)
    return status_ok, body, state


def _json_req(req: dict) -> dict:
    out = {}
    for k, v in req.items():
        if isinstance(v, decimal.Decimal):
            v = str(v)
        elif isinstance(v, datetime.date):
            v = v.isoformat()
        out[k] = v
    return out
