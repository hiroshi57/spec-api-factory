"""設計書とドメイン定義の読み込み（型つきモデル）と、項目名の解決。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parent.parent
TYPES = ("int", "decimal", "text", "date", "bool")
Typ = Literal["int", "decimal", "text", "date", "bool"]
INT_MIN, INT_MAX = -(2**63), 2**63 - 1


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- ドメイン ----------
class Column(Strict):
    type: Typ
    nullable: bool = False
    scale: int = 2  # decimal の小数の桁
    precision: int = 18  # decimal の全体の桁
    enum: Optional[list[str]] = None
    references: Optional[str] = None  # "表.列"（多対一）
    generated: bool = False  # 主キーの自動採番（int のみ）
    min: Optional[float] = None
    max: Optional[float] = None
    max_length: Optional[int] = None
    description: str = ""


class Table(Strict):
    description: str = ""
    primary_key: list[str]
    unique: list[list[str]] = []
    indexes: list[list[str]] = []
    columns: dict[str, Column]


class Domain(Strict):
    name: str
    tables: dict[str, Table]


# ---------- 設計書 ----------
class Param(Strict):
    type: Typ
    required: bool = False
    filter: Optional[Literal["eq", "in", "gte", "lte", "gt", "lt", "prefix"]] = None  # 参照系で必須
    column: str
    max_items: Optional[int] = None  # in のとき必須
    description: str = ""


class Fixed(Strict):
    column: str
    op: Literal["eq"] = "eq"
    value: Any


class Order(Strict):
    field: str
    dir: Literal["asc", "desc"] = "asc"


class Paging(Strict):
    default: int
    max: int


class Measure(Strict):
    fn: Literal["sum", "count", "min", "max", "count_distinct"]
    column: Optional[str] = None
    description: str = ""


class Derived(Strict):
    ratio: list[str] = Field(min_length=2, max_length=2)
    scale: int = 4
    description: str = ""


class Lookup(Strict):
    """多対一の関連テーブルから1項目を付け足す（LEFT JOIN。親が無ければ null）。"""
    via: str  # この表の列（references を持つ）
    column: str  # 参照先の表の列
    description: str = ""


class Bucket(Strict):
    """日付を月・週の頭に丸めた項目（集計の単位に使う）。"""
    column: str
    trunc: Literal["month", "week"]
    description: str = ""


class Rank(Strict):
    name: str
    by: list[Order]
    description: str = ""


class ComputeExample(Strict):
    args: list[Any]
    expect: Any


class Compute(Strict):
    """AI が実装する純粋関数。DB・ネットワーク・ファイルに触れたらゲートで落ちる。"""
    args: list[str]
    returns: Typ
    rule: str
    examples: list[ComputeExample]
    description: str = ""


class Example(Strict):
    name: str
    data: dict[str, list[dict[str, Any]]] = {}
    input: dict[str, Any] = {}
    headers: dict[str, str] = {}
    expect: Optional[dict[str, Any]] = None
    expect_status: int = 200
    expect_state: Optional[dict[str, list[dict[str, Any]]]] = None  # 登録・更新・削除の後のテーブル
    steps: list["Example"] = []  # 続けて呼ぶ（同じキーで2回など）


class Spec(Strict):
    name: str
    summary: str
    background: str = ""
    owner: str = ""
    kind: Literal["list", "get", "aggregate", "sql", "create", "update", "delete"]
    source: str
    params: dict[str, Param] = {}
    fixed: list[Fixed] = []
    lookup: dict[str, Lookup] = {}
    buckets: dict[str, Bucket] = {}
    output: list[str] = []
    descriptions: dict[str, str] = {}
    order: list[Order] = []
    paging: Optional[Paging] = None
    group_by: list[str] = []
    measures: dict[str, Measure] = {}
    derived: dict[str, Derived] = {}
    rank: Optional[Rank] = None
    limit: Optional[int] = None  # 集計の上位 N 件
    computes: dict[str, Compute] = {}
    lock: Optional[str] = None  # 楽観ロックの版の列（update / delete）
    idempotent: bool = False  # create で Idempotency-Key を受ける
    sql: Optional[str] = None  # 逃げ道（kind: sql）
    examples: list[Example] = []
    path: Optional[str] = Field(default=None, exclude=True)

    @property
    def is_command(self) -> bool:
        return self.kind in ("create", "update", "delete")


# ---------- 項目名の解決 ----------
@dataclass
class FieldRef:
    name: str
    sql: str  # SQL の式
    col: Column  # 型
    kind: str  # base / lookup / bucket


def resolve(spec: Spec, domain: Domain, name: str) -> Optional[FieldRef]:
    """表の列・付け足した項目・日付の区切りを、SQL の式と型に解決する。"""
    t = domain.tables.get(spec.source)
    if t is None:
        return None
    if name in spec.lookup:
        lk = spec.lookup[name]
        ref = t.columns.get(lk.via)
        if not ref or not ref.references:
            return None
        ptab, _ = ref.references.split(".")
        pc = domain.tables.get(ptab, Table(primary_key=[], columns={})).columns.get(lk.column)
        if pc is None:
            return None
        c = pc.model_copy(update={"nullable": True})
        return FieldRef(name, f'{alias(lk.via)}."{lk.column}"', c, "lookup")
    if name in spec.buckets:
        b = spec.buckets[name]
        bc = t.columns.get(b.column)
        if bc is None or bc.type != "date":
            return None
        return FieldRef(name, f"(date_trunc('{b.trunc}', t.\"{b.column}\"))::date", bc.model_copy(), "bucket")
    if name in t.columns:
        return FieldRef(name, f't."{name}"', t.columns[name], "base")
    return None


def alias(via: str) -> str:
    return f'"j_{via}"'


def load_domain(root: Path = ROOT) -> Domain:
    merged: dict[str, Any] = {"name": "all", "tables": {}}
    for f in sorted((root / "domain").glob("*.yaml")):
        d = yaml.safe_load(f.read_text(encoding="utf-8"))
        merged["tables"].update(d.get("tables", {}))
    return Domain.model_validate(merged)


def load_spec(path: Path) -> Spec:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    s = Spec.model_validate(raw)
    s.path = str(path)
    return s


def spec_paths(root: Path = ROOT) -> list[Path]:
    return sorted(p for p in (root / "design").rglob("*.yaml")
                  if not p.name.endswith((".answers.yaml", ".review.yaml")) and "/.review" not in p.as_posix())


def load_specs(root: Path = ROOT) -> list[Spec]:
    return [load_spec(p) for p in spec_paths(root)]


# ---------- 出力フィールドの型 ----------
def output_fields(spec: Spec, domain: Domain) -> dict[str, Column]:
    """API が返す各フィールドの型（計算関数の結果も含む）。"""
    out: dict[str, Column] = {}
    if spec.kind in ("list", "get", "create", "update"):
        for f in spec.output:
            r = resolve(spec, domain, f)
            if r:
                out[f] = r.col
    elif spec.kind == "aggregate":
        for g in spec.group_by:
            r = resolve(spec, domain, g)
            if r:
                out[g] = r.col
        for name, m in spec.measures.items():
            if m.fn in ("count", "count_distinct"):
                out[name] = Column(type="int")
            else:
                r = resolve(spec, domain, m.column or "")
                if r:
                    out[name] = r.col.model_copy(update={"nullable": True, "enum": None})
        for name, d in spec.derived.items():
            out[name] = Column(type="decimal", scale=d.scale, nullable=True)
        if spec.rank:
            out[spec.rank.name] = Column(type="int")
    for name, c in spec.computes.items():
        out[name] = Column(type=c.returns, nullable=True, scale=2)
    return out


def describe(spec: Spec, domain: Domain, field: str) -> str:
    """OpenAPI に出す項目の説明。設計書の descriptions → 各定義 → ドメインの列の説明 の順。"""
    if field in spec.descriptions:
        return spec.descriptions[field]
    for group in (spec.lookup, spec.buckets, spec.measures, spec.derived, spec.computes):
        if field in group and getattr(group[field], "description", ""):
            return group[field].description
    if spec.rank and field == spec.rank.name:
        return spec.rank.description
    r = resolve(spec, domain, field)
    return r.col.description if r else ""
