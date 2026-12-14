"""① 設計書のゲート（機械チェック）。通らない設計書からはコードを作らない。
エラー（errors）は止める。注意（warnings）は止めないが PR に出す。
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

from .model import ROOT, Domain, Spec, resolve

COMPARABLE = {"int", "decimal", "date", "text"}
RESERVED = {"page", "page_size"}
ALLOWED_IMPORTS = {"decimal", "datetime", "math", "__future__", "typing"}
FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "__import__", "input", "print", "globals", "locals",
                   "getattr", "setattr", "delattr", "vars", "breakpoint", "exit", "quit"}


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def check_spec(spec: Spec, domain: Domain, all_names: list[str] | None = None) -> list[str]:
    return check(spec, domain, all_names).errors


def check(spec: Spec, domain: Domain, all_names: list[str] | None = None) -> Report:
    rep = Report()
    add, warn = rep.errors.append, rep.warnings.append

    if all_names and all_names.count(spec.name) > 1:
        add(f"API 名 {spec.name} が重複しています")
    if not spec.name[:1].isupper() or not spec.name.isidentifier():
        add("API 名は英字の大文字で始まる名前（例: ListAdDailyStats）にしてください")
    if spec.path and not spec.path.replace("\\", "/").endswith(f"/{spec.name}.yaml"):
        add(f"ファイル名は {spec.name}.yaml にしてください")
    if spec.source not in domain.tables:
        rep.errors.append(f"source のテーブル {spec.source} がドメインにありません")
        return rep
    t = domain.tables[spec.source]
    cols = t.columns

    def fld(name: str, where: str):
        f = resolve(spec, domain, name)
        if f is None:
            add(f"{where}: {name} はテーブル {spec.source} の列にも lookup / buckets にもありません")
        return f

    # 付け足す項目
    for n, lk in spec.lookup.items():
        if n in cols:
            add(f"lookup.{n}: 元の表の列と同じ名前は使えません")
        c = cols.get(lk.via)
        if not c or not c.references:
            add(f"lookup.{n}: via の {lk.via} は references（参照先）を持つ列にしてください")
        elif resolve(spec, domain, n) is None:
            add(f"lookup.{n}: 参照先の表に列 {lk.column} がありません")
    for n, b in spec.buckets.items():
        if n in cols:
            add(f"buckets.{n}: 元の表の列と同じ名前は使えません")
        if b.column not in cols or cols[b.column].type != "date":
            add(f"buckets.{n}: {b.column} は日付の列にしてください")

    # 入力パラメータ
    for pname, p in spec.params.items():
        if pname in RESERVED:
            add(f"params.{pname}: 予約語（page, page_size）は使えません")
        if not pname.isidentifier() or pname.startswith("_"):
            add(f"params.{pname}: 英字で始まる名前にしてください")
        f = fld(p.column, f"params.{pname}")
        if not f:
            continue
        if p.type != f.col.type:
            add(f"params.{pname}: 型 {p.type} が {p.column} の型 {f.col.type} と違います")
        if spec.is_command:
            if p.filter:
                add(f"params.{pname}: 登録・更新・削除に filter は書けません")
            if f.kind != "base":
                add(f"params.{pname}: 登録・更新・削除は元の表の列だけを書けます")
            continue
        if spec.kind != "sql" and not p.filter:
            add(f"params.{pname}: filter（eq / in / gte / lte / gt / lt / prefix）が必要です")
        if p.filter in ("gte", "lte", "gt", "lt") and f.col.type not in COMPARABLE:
            add(f"params.{pname}: {f.col.type} 型に大小比較は使えません")
        if p.filter == "prefix" and f.col.type != "text":
            add(f"params.{pname}: prefix は文字列の列だけに使えます")
        if p.filter == "in":
            if not p.max_items or p.max_items < 1:
                add(f"params.{pname}: in には max_items（個数の上限）が必要です")
        elif p.max_items is not None:
            add(f"params.{pname}: max_items は in のときだけ書けます")

    for i, fx in enumerate(spec.fixed):
        if spec.is_command:
            add("登録・更新・削除に fixed は書けません")
        fld(fx.column, f"fixed[{i}]")

    k = spec.kind
    if k == "sql":
        if not spec.sql:
            add("kind: sql には sql が必要です")
        warn("逃げ道（kind: sql）です。参照実装が無いので、検収は例だけです。例を多めに書いてください")
    if k in ("list", "get"):
        if not spec.output:
            add("output が空です")
        for o in spec.output:
            fld(o, "output")
    if k in ("list", "get", "sql") or spec.is_command:
        if spec.group_by or spec.measures or spec.derived or spec.rank or spec.limit:
            add(f"kind: {k} に group_by / measures / derived / rank / limit は書けません")

    if k == "get":
        keys = {p.column for p in spec.params.values() if p.filter == "eq" and p.required}
        if not set(t.primary_key) <= keys:
            add(f"kind: get は主キー {t.primary_key} をすべて必須の eq 条件にしてください（1件に決まらないため）")
        if spec.order or spec.paging:
            add("kind: get に order / paging は書けません")

    if k == "list":
        if not spec.paging:
            add("kind: list には paging（既定値と最大値）が必要です")
        elif not (1 <= spec.paging.default <= spec.paging.max <= 10000):
            add("paging は 1 ≦ default ≦ max ≦ 10000 にしてください")
        if not spec.order:
            add("kind: list には order が必要です")
        for o in spec.order:
            if o.field in spec.computes:
                add(f"order: 計算関数の結果 {o.field} では並べられません")
            else:
                fld(o.field, "order")
        if not set(t.primary_key) <= {o.field for o in spec.order}:
            add(f"order に主キー {t.primary_key} を入れてください（並びが毎回同じにならず、ページ送りで行が飛ぶため）")

    if k == "aggregate":
        _check_aggregate(spec, domain, add, fld)

    if spec.is_command:
        _check_command(spec, domain, add, warn)

    _check_computes(spec, domain, add)
    _check_examples(spec, domain, add, warn)
    return rep


def _check_aggregate(spec: Spec, domain: Domain, add, fld) -> None:
    if spec.output:
        add("kind: aggregate では output ではなく group_by / measures / derived を書きます")
    if spec.paging:
        add("kind: aggregate に paging は書けません（上位だけなら limit）")
    if not spec.measures:
        add("measures が空です")
    for g in spec.group_by:
        fld(g, "group_by")
    for mname, m in spec.measures.items():
        if m.fn == "count":
            if m.column:
                add(f"measures.{mname}: count に column は書けません（行数を数えます。値の種類数なら count_distinct）")
            continue
        if not m.column:
            add(f"measures.{mname}: {m.fn} には column が必要です")
            continue
        f = fld(m.column, f"measures.{mname}")
        if f is None:
            continue
        if m.fn == "sum" and f.col.type not in ("int", "decimal"):
            add(f"measures.{mname}: sum は数値の列だけに使えます")
        if m.fn in ("min", "max") and f.col.type not in COMPARABLE:
            add(f"measures.{mname}: {m.fn} は {f.col.type} 型に使えません")
    names = list(spec.group_by) + list(spec.measures) + list(spec.derived) + ([spec.rank.name] if spec.rank else [])
    dup = {n for n in names if names.count(n) > 1} | (set(names) & set(spec.computes))
    if dup:
        add(f"出力名が重複しています: {sorted(dup)}")
    for dname, d in spec.derived.items():
        for r in d.ratio:
            if r not in spec.measures:
                add(f"derived.{dname}: {r} は measures にありません")
            elif spec.measures[r].fn not in ("sum", "count", "count_distinct"):
                add(f"derived.{dname}: 率に使えるのは sum / count / count_distinct だけです")
        if not 0 <= d.scale <= 8:
            add(f"derived.{dname}: scale は 0〜8 にしてください")
    outs = set(names)
    if spec.rank:
        for o in spec.rank.by:
            if o.field not in spec.measures and o.field not in spec.derived:
                add(f"rank.by: {o.field} は measures か derived にしてください")
    for o in spec.order:
        if o.field not in outs:
            add(f"order: {o.field} は出力にありません（計算関数の結果では並べられません）")
    if spec.group_by and not set(spec.group_by) <= {o.field for o in spec.order}:
        add(f"order に group_by の列 {spec.group_by} をすべて入れてください（並びを毎回同じにするため）")
    if spec.limit is not None:
        if not 1 <= spec.limit <= 10000:
            add("limit は 1〜10000 にしてください")
        if not spec.order:
            add("limit を使うときは order が必要です（どの N 件か決まらないため）")


def _check_command(spec: Spec, domain: Domain, add, warn) -> None:
    t = domain.tables[spec.source]
    cols = t.columns
    pcols = [p.column for p in spec.params.values()]
    if len(set(pcols)) != len(pcols):
        add("同じ列を2つの入力に割り当てています")
    for o in spec.output:
        if o not in cols:
            add(f"output: {o} は元の表の列にしてください")
    if spec.lock:
        if spec.lock not in cols or cols[spec.lock].type != "int":
            add(f"lock: {spec.lock} は int の列にしてください")
    if spec.kind == "create":
        for cname, c in cols.items():
            if c.generated or cname == spec.lock or c.nullable:
                continue
            if cname not in pcols:
                add(f"登録: NULL にできない列 {cname} を入力に入れてください")
            else:
                p = next(p for p in spec.params.values() if p.column == cname)
                if not p.required:
                    add(f"登録: NULL にできない列 {cname} は required: true にしてください")
        for cname, c in cols.items():
            if c.generated and cname in pcols:
                add(f"登録: 自動採番の列 {cname} は入力に入れられません")
        if spec.lock and spec.lock in pcols:
            add(f"登録: 版の列 {spec.lock} は 1 から始まるので入力に入れません")
        if not spec.output:
            warn("登録の結果を返さない設計です（作られた ID が分かりません）")
    else:
        keys = {p.column for p in spec.params.values() if p.required}
        if not set(t.primary_key) <= keys:
            add(f"更新・削除は主キー {t.primary_key} を必須の入力にしてください")
        if spec.lock:
            lp = [p for p in spec.params.values() if p.column == spec.lock]
            if not lp or not lp[0].required:
                add(f"楽観ロック: 版の列 {spec.lock} を必須の入力にしてください（読んだときの版を送る）")
        else:
            warn("楽観ロック（lock）がありません。同時に更新すると後から来た方で上書きされます")
        if spec.idempotent:
            add("idempotent は登録（create）だけで使えます")
    if spec.kind == "update":
        changeable = [p for p in spec.params.values() if p.column not in t.primary_key and p.column != spec.lock]
        if not changeable:
            add("更新: 変える列がありません")
        for p in changeable:
            if p.required:
                warn(f"更新: {p.column} が必須です。送られなかった列はそのまま、にするなら required: false")
    if spec.kind == "delete" and spec.output:
        add("削除に output は書けません")


def _check_computes(spec: Spec, domain: Domain, add) -> None:
    from .generate import compute_path, snake

    if not spec.computes:
        return
    if spec.kind not in ("list", "get", "aggregate"):
        add("computes は list / get / aggregate だけで使えます")
        return
    avail = set(spec.output) | set(spec.group_by) | set(spec.measures) | set(spec.derived)
    if spec.rank:
        avail.add(spec.rank.name)
    for n, c in spec.computes.items():
        if not n.isidentifier():
            add(f"computes.{n}: 英字の名前にしてください")
        for a in c.args:
            if a not in avail:
                add(f"computes.{n}: 引数 {a} は出力にありません")
        if len(c.examples) < 3:
            add(f"computes.{n}: 例を3つ以上書いてください（AI の実装はこの例で検収します）")
        for ex in c.examples:
            if len(ex.args) != len(c.args):
                add(f"computes.{n}: 例の引数の数が {len(c.args)} 個ではありません")
        p = compute_path(spec, n)
        if p.exists():
            for e in guard_compute(p.read_text(encoding="utf-8"), f"{snake(spec.name)}__{n}"):
                add(f"computes.{n}（{p.relative_to(ROOT)}）: {e}")


def guard_compute(src: str, fname: str) -> list[str]:
    """④ 経路のゲート: AI が書いた関数が純粋関数か（DB・ネットワーク・ファイル・状態に触れないか）。"""
    errs: list[str] = []
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [f"構文エラー: {e}"]
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    if not any(f.name == fname for f in funcs):
        errs.append(f"関数 {fname} がありません")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for m in mods:
                if m.split(".")[0] not in ALLOWED_IMPORTS:
                    errs.append(f"使えないモジュール {m} を import しています（使えるのは {sorted(ALLOWED_IMPORTS)}）")
        if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            errs.append(f"{node.id} は使えません")
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            errs.append(f"{node.attr} には触れられません")
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            errs.append("global / nonlocal は使えません（状態を持たない関数にしてください）")
        if isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef, ast.Lambda, ast.Try, ast.While)):
            errs.append(f"{type(node).__name__} は使えません")
    for stmt in tree.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.Import, ast.ImportFrom, ast.Expr)):
            errs.append("モジュールの直下には関数と import だけを書いてください")
    return sorted(set(errs))


def _check_examples(spec: Spec, domain: Domain, add, warn) -> None:
    if not spec.examples:
        add("examples（この入力ならこの出力）を1つ以上書いてください")
        return
    allowed_inputs = set(spec.params) | ({"page", "page_size"} if spec.kind == "list" else set())

    def one(ex, w):
        for tname, rows in ex.data.items():
            if tname not in domain.tables:
                add(f"{w}: テーブル {tname} がありません")
                continue
            for r in rows:
                for kk in r:
                    if kk not in domain.tables[tname].columns:
                        add(f"{w}: {tname}.{kk} という列はありません")
        for kk in ex.input:
            if kk not in allowed_inputs:
                add(f"{w}: 入力 {kk} は params にありません")
        if ex.expect_status < 400:
            for pname, p in spec.params.items():
                if p.required and pname not in ex.input:
                    add(f"{w}: 必須の入力 {pname} がありません")
        if ex.expect_status == 200 and ex.expect is None and not spec.is_command:
            add(f"{w}: expect がありません")

    for ex in spec.examples:
        one(ex, f"examples「{ex.name}」")
        for i, st in enumerate(ex.steps):
            one(st, f"examples「{ex.name}」の手順{i + 2}")

    # 例の網羅（注意）
    statuses = {ex.expect_status for ex in spec.examples} | {s.expect_status for ex in spec.examples for s in ex.steps}
    if spec.kind in ("list", "aggregate"):
        if not any(ex.expect and ex.expect.get("items") == [] for ex in spec.examples):
            warn("0件になる例がありません（条件に合う行が無いときの返り値を例で決めておくと安心です）")
    if spec.kind == "list" and not any(ex.expect and ex.expect.get("next_page") for ex in spec.examples):
        warn("次のページがある例がありません")
    if spec.kind == "aggregate" and spec.derived:
        if not any(ex.expect and any(it.get(d) is None for it in ex.expect.get("items", []) for d in spec.derived)
                   for ex in spec.examples):
            warn("率の分母が0（null になる）例がありません")
    if spec.kind in ("get", "update", "delete") and 404 not in statuses:
        warn("見つからない（404）例がありません")
    if spec.lock and 409 not in statuses:
        warn("版が古い（409）例がありません")
    if spec.is_command and not any(ex.expect_state is not None for ex in spec.examples):
        warn("実行後のテーブル（expect_state）を確かめる例がありません")


def check_all(specs: list[Spec], domain: Domain) -> dict[str, list[str]]:
    names = [s.name for s in specs]
    return {s.name: check_spec(s, domain, names) for s in specs}


def reports(specs: list[Spec], domain: Domain) -> dict[str, Report]:
    names = [s.name for s in specs]
    return {s.name: check(s, domain, names) for s in specs}
