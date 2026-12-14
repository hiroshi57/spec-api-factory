"""② 決まった形の SQL を設計書から組み立てる（AI は使わない。同じ設計書からは毎回同じ SQL）。
入力はすべてプレースホルダ（%(名前)s）で渡し、SQL の文字列に値を埋め込まない。
"""
from __future__ import annotations

import datetime
import decimal

from .model import Column, Domain, Spec, alias, resolve

PG = {"int": "bigint", "decimal": "numeric", "text": "text", "date": "date", "bool": "boolean"}
OPS = {"eq": "=", "gte": ">=", "lte": "<=", "gt": ">", "lt": "<"}


def q(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def literal(v, c: Column) -> str:
    """設計書に書かれた固定値（fixed）だけを SQL に書く。利用者の入力は使わない。"""
    if v is None:
        return "NULL"
    if c.type == "bool":
        return "TRUE" if v else "FALSE"
    if c.type == "int":
        return str(int(v))
    if c.type == "decimal":
        return f"{decimal.Decimal(str(v))}::numeric"
    if c.type == "date":
        d = v if isinstance(v, datetime.date) else datetime.date.fromisoformat(str(v))
        return f"'{d.isoformat()}'::date"
    return "'" + str(v).replace("'", "''") + "'"


def coll(expr: str, c: Column) -> str:
    # 文字列の並び・最小最大は文字コード順（DB の照合順序に左右されない）
    return expr + ' COLLATE "C"' if c.type == "text" else expr


def from_clause(spec: Spec, domain: Domain) -> str:
    t = domain.tables[spec.source]
    out = f"{q(spec.source)} t"
    vias = []
    for lk in spec.lookup.values():
        if lk.via not in vias:
            vias.append(lk.via)
    for via in vias:
        ptab, pcol = t.columns[via].references.split(".")  # type: ignore[union-attr]
        out += f"\nLEFT JOIN {q(ptab)} {alias(via)} ON {alias(via)}.{q(pcol)} = t.{q(via)}"
    return out


def where_clause(spec: Spec, domain: Domain) -> list[str]:
    conds: list[str] = []
    for name, p in spec.params.items():
        f = resolve(spec, domain, p.column)
        assert f, p.column
        ph = f"%({name})s"
        if p.filter == "in":
            arr = f"{ph}::{PG[p.type]}[]"
            expr = f"{f.sql} = ANY({arr})"
            conds.append(expr if p.required else f"({arr} IS NULL OR {expr})")
        elif p.filter == "prefix":
            typed = f"{ph}::text"
            expr = f"starts_with({f.sql}, {typed})"  # LIKE を使わない（% や _ を文字として扱う）
            conds.append(expr if p.required else f"({typed} IS NULL OR {expr})")
        else:
            typed = f"{ph}::{PG[p.type]}"
            expr = f"{f.sql} {OPS[p.filter]} {typed}"  # type: ignore[index]
            conds.append(expr if p.required else f"({typed} IS NULL OR {expr})")
    for fx in spec.fixed:
        f = resolve(spec, domain, fx.column)
        assert f
        conds.append(f"{f.sql} = {literal(fx.value, f.col)}")
    return conds or ["TRUE"]


def order_dir(d: str) -> str:
    # NULL の位置を明示（参照実装と合わせる）
    return "ASC NULLS LAST" if d == "asc" else "DESC NULLS FIRST"


def measure_expr(spec: Spec, domain: Domain, name: str) -> str:
    m = spec.measures[name]
    if m.fn == "count":
        return "COUNT(*)"
    f = resolve(spec, domain, m.column or "")
    assert f
    if m.fn == "count_distinct":
        return f"COUNT(DISTINCT {f.sql})"
    return f"{m.fn.upper()}({coll(f.sql, f.col) if m.fn in ('min', 'max') else f.sql})"


def derived_expr(spec: Spec, domain: Domain, name: str) -> str:
    d = spec.derived[name]
    num, den = (measure_expr(spec, domain, r) for r in d.ratio)
    # ROUND(a / b) は割り算の時点で有効数字16桁ほどに丸まるので、整数の割り算と余りで正確に四捨五入する
    return f"CASE WHEN {den} = 0 THEN NULL ELSE factory_round_div({num}, {den}, {d.scale}) END"


def agg_field_expr(spec: Spec, domain: Domain, field: str) -> str:
    if field in spec.group_by:
        f = resolve(spec, domain, field)
        assert f
        return coll(f.sql, f.col)
    if field in spec.measures:
        return measure_expr(spec, domain, field)
    if field in spec.derived:
        return derived_expr(spec, domain, field)
    assert spec.rank and field == spec.rank.name
    return rank_expr(spec, domain)


def rank_expr(spec: Spec, domain: Domain) -> str:
    assert spec.rank
    by = ", ".join(f"{agg_field_expr(spec, domain, o.field)} {order_dir(o.dir)}" for o in spec.rank.by)
    return f"RANK() OVER (ORDER BY {by})"


def effective_order(spec: Spec) -> list:
    """並びの決め手のうち、前の項目で決まってしまうもの（lookup の via が先に出ている）は SQL に書かない。
    例: client_id で並べた後の client_name は、client_id から1つに決まるので意味がない。"""
    seen: set[str] = set()
    out = []
    for o in spec.order:
        lk = spec.lookup.get(o.field)
        if lk and lk.via in seen:
            continue
        seen.add(o.field)
        out.append(o)
    return out


def build_sql(spec: Spec, domain: Domain) -> str:
    """参照系（list / get / aggregate / sql）の SQL。"""
    where = "\n  AND ".join(where_clause(spec, domain))
    frm = from_clause(spec, domain)

    if spec.kind == "sql":
        return spec.sql.strip()  # type: ignore[union-attr]

    if spec.kind in ("list", "get"):
        sel = ",\n  ".join(f"{resolve(spec, domain, c).sql} AS {q(c)}" for c in spec.output)  # type: ignore[union-attr]
        sql = f"SELECT\n  {sel}\nFROM {frm}\nWHERE {where}"
        if spec.kind == "get":
            return sql + "\nLIMIT 1"
        orders = []
        for o in effective_order(spec):
            f = resolve(spec, domain, o.field)
            assert f
            orders.append(f"{coll(f.sql, f.col)} {order_dir(o.dir)}")
        return sql + "\nORDER BY " + ", ".join(orders) + "\nLIMIT %(_limit)s OFFSET %(_offset)s"

    # aggregate
    parts = [f"{resolve(spec, domain, g).sql} AS {q(g)}" for g in spec.group_by]  # type: ignore[union-attr]
    parts += [f"{measure_expr(spec, domain, n)} AS {q(n)}" for n in spec.measures]
    parts += [f"{derived_expr(spec, domain, n)} AS {q(n)}" for n in spec.derived]
    if spec.rank:
        parts.append(f"{rank_expr(spec, domain)} AS {q(spec.rank.name)}")
    sql = "SELECT\n  " + ",\n  ".join(parts) + f"\nFROM {frm}\nWHERE {where}"
    if spec.group_by:
        sql += "\nGROUP BY " + ", ".join(resolve(spec, domain, g).sql for g in spec.group_by)  # type: ignore[union-attr]
    if spec.order:
        sql += "\nORDER BY " + ", ".join(f"{agg_field_expr(spec, domain, o.field)} {order_dir(o.dir)}" for o in effective_order(spec))
    if spec.limit:
        sql += f"\nLIMIT {int(spec.limit)}"
    return sql


# ---------------- 登録・更新・削除 ----------------
def key_where(spec: Spec, domain: Domain) -> str:
    t = domain.tables[spec.source]
    return " AND ".join(f"{q(k)} = %({_param_for(spec, k)})s" for k in t.primary_key)


def _param_for(spec: Spec, column: str) -> str:
    for n, p in spec.params.items():
        if p.column == column:
            return n
    raise KeyError(column)


def returning(spec: Spec) -> str:
    return ", ".join(f"{q(c)} AS {q(c)}" for c in spec.output) if spec.output else "1 AS \"_ok\""


def command_sql(spec: Spec, domain: Domain) -> dict[str, str]:
    """名前→SQL。1つのトランザクションの中で、生成されたハンドラが順に使う。"""
    t = domain.tables[spec.source]
    src = q(spec.source)
    out: dict[str, str] = {}
    # 参照先の存在確認（多対一の列に値を入れるとき）
    for n, p in spec.params.items():
        c = t.columns[p.column]
        if c.references and spec.kind in ("create", "update"):
            ptab, pcol = c.references.split(".")
            out[f"SQL_REF_{n.upper()}"] = f"SELECT 1 FROM {q(ptab)} WHERE {q(pcol)} = %({n})s"
    if spec.kind == "create":
        cols = [p.column for p in spec.params.values()]
        vals = [f"%({n})s" for n in spec.params]
        if spec.lock:
            cols.append(spec.lock)
            vals.append("1")
        out["SQL_INSERT"] = (
            f"INSERT INTO {src} ({', '.join(q(c) for c in cols)})\nVALUES ({', '.join(vals)})\nRETURNING {returning(spec)}"
        )
        return out
    sel = q(spec.lock) + ' AS "_v"' if spec.lock else '1 AS "_v"'
    out["SQL_LOCK"] = f"SELECT {sel}\nFROM {src}\nWHERE {key_where(spec, domain)}\nFOR UPDATE"
    if spec.kind == "update":
        keys = set(t.primary_key)
        sets = []
        for n, p in spec.params.items():
            if p.column in keys or p.column == spec.lock:
                continue
            sets.append(f"{q(p.column)} = CASE WHEN %(_set_{n})s THEN %({n})s::{PG[p.type]} ELSE {q(p.column)} END")
        if spec.lock:
            sets.append(f"{q(spec.lock)} = {q(spec.lock)} + 1")
        out["SQL_UPDATE"] = f"UPDATE {src}\nSET " + ",\n    ".join(sets) + f"\nWHERE {key_where(spec, domain)}\nRETURNING {returning(spec)}"
    if spec.kind == "delete":
        for tname, ot in domain.tables.items():
            for cname, c in ot.columns.items():
                if c.references == f"{spec.source}.{t.primary_key[0]}":
                    out[f"SQL_IN_USE_{tname.upper()}"] = (
                        f"SELECT 1 FROM {q(tname)} WHERE {q(cname)} = %({_param_for(spec, t.primary_key[0])})s LIMIT 1"
                    )
        out["SQL_DELETE"] = f"DELETE FROM {src}\nWHERE {key_where(spec, domain)}"
    return out


# ---------------- スキーマ ----------------
# n / d を小数 s 桁で四捨五入（0 から遠い方へ）。div / mod は numeric で正確に計算される。
ROUND_DIV_FN = """CREATE OR REPLACE FUNCTION factory_round_div(n numeric, d numeric, s int) RETURNS numeric
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
  SELECT (div(n * power(10::numeric, s), d)
          + CASE WHEN 2 * abs(mod(n * power(10::numeric, s), d)) >= abs(d) THEN sign(n) * sign(d) ELSE 0 END)
         / power(10::numeric, s)
$$;"""
def auto_indexes(specs: list[Spec], domain: Domain) -> dict[str, list[list[str]]]:
    """参照系の絞り込み（等しい→範囲の順）に合わせた索引を作る。"""
    idx: dict[str, list[list[str]]] = {}
    for s in specs:
        if s.kind not in ("list", "aggregate") or s.source not in domain.tables:
            continue
        cols = domain.tables[s.source].columns
        eq = [p.column for p in s.params.values() if p.filter in ("eq", "in") and p.required and p.column in cols]
        rng = [p.column for p in s.params.values() if p.filter in ("gte", "lte", "gt", "lt") and p.column in cols]
        key = list(dict.fromkeys(eq + rng[:1]))
        if key and key != domain.tables[s.source].primary_key[: len(key)]:
            idx.setdefault(s.source, [])
            if key not in idx[s.source]:
                idx[s.source].append(key)
    return idx


def schema_sql(domain: Domain, specs: list[Spec] | None = None) -> str:
    out = ["-- 自動生成（domain/*.yaml と設計書から）。手で直さない。"]
    auto = auto_indexes(specs or [], domain)
    for tname, t in domain.tables.items():
        lines = []
        for cname, c in t.columns.items():
            typ = f"numeric({c.precision},{c.scale})" if c.type == "decimal" else PG[c.type]
            if c.generated:
                typ += " GENERATED BY DEFAULT AS IDENTITY"
            lines.append(f"  {q(cname)} {typ}{'' if c.nullable else ' NOT NULL'}")
        lines.append(f"  PRIMARY KEY ({', '.join(q(k) for k in t.primary_key)})")
        for u in t.unique:
            lines.append(f"  UNIQUE ({', '.join(q(k) for k in u)})")
        out.append(f"CREATE TABLE IF NOT EXISTS {q(tname)} (\n" + ",\n".join(lines) + "\n);")
        if t.description:
            out.append(f"COMMENT ON TABLE {q(tname)} IS '{t.description}';")
        for cols in t.indexes + auto.get(tname, []):
            iname = "ix_" + tname + "_" + "_".join(cols)
            out.append(f"CREATE INDEX IF NOT EXISTS {q(iname)} ON {q(tname)} ({', '.join(q(c) for c in cols)});")
    out.append(ROUND_DIV_FN)
    out.append(
        'CREATE TABLE IF NOT EXISTS "_idempotency" (\n  "key" text PRIMARY KEY,\n  "api" text NOT NULL,\n'
        '  "request_hash" text NOT NULL,\n  "status" int,\n  "body" json,\n  "created_at" timestamptz NOT NULL DEFAULT now()\n);'
    )
    return "\n".join(out) + "\n"
