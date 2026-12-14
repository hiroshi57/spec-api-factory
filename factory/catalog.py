"""API の一覧（docs/api-catalog.md）。管理者は生成コードではなくこれを読む。AI 審査で決まったことも載せる。"""
from __future__ import annotations

from pathlib import Path

import yaml

from .model import ROOT, Domain, Spec, describe, output_fields, resolve

KIND_JA = {"list": "一覧", "get": "1件取得", "aggregate": "集計", "sql": "逃げ道（直接SQL）",
           "create": "登録", "update": "更新", "delete": "削除"}
ERRORS = {
    "get": ["404 NOT_FOUND"],
    "create": ["409 DUPLICATE", "422 REFERENCE_NOT_FOUND"],
    "update": ["404 NOT_FOUND", "409 VERSION_CONFLICT", "409 DUPLICATE", "422 REFERENCE_NOT_FOUND"],
    "delete": ["404 NOT_FOUND", "409 VERSION_CONFLICT", "409 IN_USE"],
}


def _decisions(spec: Spec) -> list[str]:
    p = Path(spec.path).with_name(Path(spec.path).stem + ".review.yaml")  # type: ignore[arg-type]
    if not p.exists():
        return []
    rec = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    qs = {q["id"]: q for r in rec.get("rounds", []) for q in r.get("questions", [])}
    return [f"{qs[k]['question']} → **{v['answer']}**" for k, v in rec.get("answers", {}).items() if k in qs]


def catalog(specs: list[Spec], domain: Domain) -> str:
    out = ["<!-- 自動生成（python -m factory generate）。手で直さない。 -->", "# API 一覧", "",
           "| API | 種類 | 内容 | 担当 |", "|---|---|---|---|"]
    for s in sorted(specs, key=lambda s: s.name):
        out.append(f"| [{s.name}](#{s.name.lower()}) | {KIND_JA[s.kind]} | {s.summary} | {s.owner or '—'} |")
    for s in sorted(specs, key=lambda s: s.name):
        out += ["", f"## {s.name}", "", f"`POST /rpc/{s.name}` — {KIND_JA[s.kind]}（表 `{s.source}`）", "", s.summary, ""]
        if s.background:
            out += [s.background.strip(), ""]
        if s.params:
            out += ["**入力**", "", "| 名前 | 型 | 必須 | 条件 | 説明 |", "|---|---|---|---|---|"]
            for n, p in s.params.items():
                f = resolve(s, domain, p.column)
                cond = f"{p.column} {p.filter}" if p.filter else p.column
                if p.max_items:
                    cond += f"（最大 {p.max_items} 個）"
                out.append(f"| {n} | {p.type} | {'○' if p.required else ''} | {cond} | {p.description or (f.col.description if f else '')} |")
            if s.kind == "list" and s.paging:
                out.append(f"| page / page_size | int |  | 既定 {s.paging.default}・最大 {s.paging.max} 件 | ページ送り |")
            out.append("")
        if s.idempotent:
            out += ["ヘッダー `Idempotency-Key` が必須（同じキー＋同じ内容の再送は、前と同じ結果を返す）。", ""]
        if s.lock:
            out += [f"楽観ロック: 読んだときの `{s.lock}` を送る。ほかの人が先に更新していれば 409 VERSION_CONFLICT。", ""]
        of = output_fields(s, domain)
        if of:
            out += ["**出力**", "", "| 名前 | 型 | null あり | 説明 |", "|---|---|---|---|"]
            for n, c in of.items():
                out.append(f"| {n} | {c.type}{f'（小数{c.scale}桁・文字列）' if c.type == 'decimal' else ''} | {'○' if c.nullable else ''} | {describe(s, domain, n)} |")
            out.append("")
        if s.fixed:
            out += ["**いつも付く条件**: " + "、".join(f"{f.column} = {f.value}" for f in s.fixed), ""]
        if s.order:
            out += ["**並び**: " + "、".join(f"{o.field} {'昇順' if o.dir == 'asc' else '降順'}" for o in s.order)
                    + "（文字は文字コード順。昇順は null が最後、降順は null が最初）", ""]
        errs = ["401 UNAUTHORIZED", "422 VALIDATION"] + ERRORS.get(s.kind, [])
        out += ["**エラー**: " + "、".join(errs), ""]
        for n, c in s.computes.items():
            out += [f"**計算 `{n}`**（AI が実装・例で検収）: " + c.rule.strip().replace("\n", " "), ""]
        dec = _decisions(s)
        if dec:
            out += ["**AI 審査で決まったこと**", ""] + [f"- {d}" for d in dec] + [""]
        out.append(f"例: {len(s.examples)} 件（`{Path(s.path).resolve().relative_to(ROOT).as_posix()}`）")  # type: ignore[arg-type]
    return "\n".join(out) + "\n"
