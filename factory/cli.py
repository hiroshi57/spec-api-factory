"""工場のコマンド。

  python -m factory check              # ① 設計書のゲート
  python -m factory generate           # ② コード生成（db/schema.sql, app/generated/）
  python -m factory stale              #    生成物が設計書と合っているか（手直し・再生成忘れの検出）
  python -m factory verify [API...]    # ③ 検収（例・型・差分・変異）
  python -m factory review [--changed BASE]  # AI 審査（ANTHROPIC_API_KEY があるとき）
  python -m factory answer API R1-F1=2 # AI 審査の質問に答える
  python -m factory new list ListX --source 表  # 設計書のひな形
  python -m factory stats              # 種類ごとの本数と逃げ道の割合
  python -m factory implement          # 計算関数を AI に書かせる（ANTHROPIC_API_KEY）
  python -m factory perf               # 大量データでの速さと実行計画
  python -m factory migrate            #    DATABASE_URL のDBにテーブルを作る
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .check import check_all
from .model import ROOT, load_domain, load_specs


def _load():
    domain = load_domain()
    specs = load_specs()
    return domain, specs


def cmd_check(_a) -> int:
    from .check import reports

    domain, specs = _load()
    reps = reports(specs, domain)
    bad = [k for k, r in reps.items() if r.errors]
    for name in sorted(reps):
        r = reps[name]
        print(("❌ " if r.errors else ("⚠️  " if r.warnings else "✅ ")) + name)
        for e in r.errors:
            print(f"   - {e}")
        for w in r.warnings:
            print(f"   - 注意: {w}")
    print(f"\n{len(specs) - len(bad)}/{len(specs)} 本の設計書がゲートを通過")
    return 1 if bad else 0


def cmd_generate(_a) -> int:
    from .generate import write

    if cmd_check(_a):
        print("ゲートを通らない設計書があるので生成しません")
        return 1
    domain, specs = _load()
    changed, removed = write(specs, domain)
    for p in changed:
        print(f"生成: {p.relative_to(ROOT)}")
    for p in removed:
        print(f"削除: {p.relative_to(ROOT)}")
    if not changed and not removed:
        print("変更なし")
    return 0


def cmd_stale(_a) -> int:
    from .generate import stale

    domain, specs = _load()
    bad = stale(specs, domain)
    for p in bad:
        print(f"❌ 設計書と合わない生成物: {p.relative_to(ROOT)}")
    if bad:
        print("→ 生成物は手で直さず、python -m factory generate で作り直してください")
    else:
        print("✅ 生成物は設計書と一致")
    return 1 if bad else 0


def cmd_verify(a) -> int:
    from .verify import TestDB, report_md, verify_spec

    domain, specs = _load()
    if check_all(specs, domain) and any(check_all(specs, domain).values()):
        print("ゲートを通らない設計書があります。先に python -m factory check")
        return 1
    all_specs = specs
    if a.api:
        specs = [s for s in specs if s.name in a.api]
    db = TestDB(domain, all_specs)
    results = []
    try:
        for s in specs:
            r = verify_spec(s, domain, db, seeds=tuple(range(1, a.seeds + 1)), datasets=a.datasets, per=a.per,
                            mutation=not a.no_mutation)
            print(f"{'✅' if r.ok else '❌'} {s.name}: 例 {r.examples[0]}/{r.examples[1]}, 型 {r.typed[0]}/{r.typed[1]}, "
                  f"差分 {r.diff_cases - r.diff_fail}/{r.diff_cases}, 変異 {r.killed}/{r.mutants}（{r.seconds}s）", flush=True)
            results.append(r)
    finally:
        db.close()
        from app.runtime import db as rdb

        rdb.close_all()
    md = report_md(results)
    out = ROOT / ".factory"
    out.mkdir(exist_ok=True)
    (out / "verify-report.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    return 0 if all(r.ok for r in results) else 1


def cmd_stats(_a) -> int:
    _, specs = _load()
    kinds: dict[str, int] = {}
    for s in specs:
        kinds[s.kind] = kinds.get(s.kind, 0) + 1
    esc = kinds.get("sql", 0)
    for k, n in sorted(kinds.items()):
        print(f"{k:10s} {n}")
    print(f"逃げ道（kind: sql）の割合: {esc}/{len(specs)} = {esc / max(len(specs), 1):.0%}")
    return 0


def cmd_review(a) -> int:
    from .review import review

    return review(changed_base=a.changed)


def cmd_answer(a) -> int:
    from .review import answer, load_record, open_questions

    _, specs = _load()
    spec = next((s for s in specs if s.name == a.api), None)
    if spec is None:
        print(f"{a.api} という設計書はありません")
        return 1
    if a.list or not a.pairs:
        qs = open_questions(load_record(spec))
        for q in qs:
            print(f"{q['id']}（{q['severity']} / {q['about']}）{q['question']}")
            for i, o in enumerate(q["options"], 1):
                print(f"   {i}. {o}")
        if not qs:
            print("未回答の質問はありません")
        return 0
    for m in answer(spec, a.pairs):
        print(m)
    return 0


def cmd_new(a) -> int:
    from .scaffold import new_spec

    p = new_spec(a.kind, a.name, a.source, a.area)
    print(f"作りました: {p.relative_to(ROOT)}（TODO を埋めて python -m factory check）")
    return 0


def cmd_implement(a) -> int:
    from .implement import implement

    return implement(force=a.force)


def cmd_perf(a) -> int:
    from .perf import perf

    return perf(rows=a.rows, requests=a.requests, concurrency=a.concurrency, url=a.url)


def cmd_migrate(_a) -> int:
    import psycopg

    from .sqlbuild import schema_sql

    domain, _ = _load()
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(schema_sql(domain, _load()[1]))
    print("テーブルを作成しました（既にあるものはそのまま）")
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(ROOT))
    p = argparse.ArgumentParser(prog="factory", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").set_defaults(f=cmd_check)
    sub.add_parser("generate").set_defaults(f=cmd_generate)
    sub.add_parser("stale").set_defaults(f=cmd_stale)
    v = sub.add_parser("verify")
    v.add_argument("api", nargs="*")
    v.add_argument("--seeds", type=int, default=1)
    v.add_argument("--datasets", type=int, default=100, help="1シードあたりの準備データの数")
    v.add_argument("--per", type=int, default=5, help="準備データ1つあたりの入力の数")
    v.add_argument("--no-mutation", action="store_true")
    v.set_defaults(f=cmd_verify)
    r = sub.add_parser("review")
    r.add_argument("--changed", metavar="BASE", help="BASE（例: origin/main）から変わった設計書だけ")
    r.set_defaults(f=cmd_review)
    sub.add_parser("stats").set_defaults(f=cmd_stats)
    an = sub.add_parser("answer", help="AI 審査の質問に答える（例: answer ListX R1-F1=2 R1-F2=\"文\"）")
    an.add_argument("api")
    an.add_argument("pairs", nargs="*")
    an.add_argument("--list", action="store_true")
    an.set_defaults(f=cmd_answer)
    nw = sub.add_parser("new", help="設計書のひな形を作る")
    nw.add_argument("kind", choices=["list", "get", "aggregate", "create", "update", "delete"])
    nw.add_argument("name")
    nw.add_argument("--source", required=True)
    nw.add_argument("--area", default="ads")
    nw.set_defaults(f=cmd_new)
    im = sub.add_parser("implement", help="計算関数（computes）を AI に書かせ、ゲートと例で確かめる")
    im.add_argument("--force", action="store_true", help="既にあっても書き直す")
    im.set_defaults(f=cmd_implement)
    pf = sub.add_parser("perf", help="大量データでの速さ（p50/p95/p99）と SQL の実行計画を見る")
    pf.add_argument("--rows", type=int, default=200000)
    pf.add_argument("--requests", type=int, default=300)
    pf.add_argument("--concurrency", type=int, default=8)
    pf.add_argument("--url", help="起動中のサーバー（省略時はアプリを中で動かす）")
    pf.set_defaults(f=cmd_perf)
    sub.add_parser("migrate").set_defaults(f=cmd_migrate)
    a = p.parse_args(argv)
    return a.f(a)
