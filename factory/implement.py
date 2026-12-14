"""AI に計算関数（computes）を書かせる。

AI が書くのは「引数だけで答えが決まる純粋関数」だけ。書いたものは
  ① 経路のゲート（import・ファイル・ネットワーク・状態を使っていないか、AST で検査）
  ② 設計書の例 ＋ どんな入力でも落ちないか ＋ 関数の変異テスト
を通ったときだけ保存する。AI の「できました」は使わない。通らなければ、失敗の内容を渡して書き直させる（最大3回）。
"""
from __future__ import annotations

import os

import httpx

from .check import guard_compute
from .generate import compute_fn, compute_path
from .model import ROOT, load_domain, load_specs, output_fields
from .verify import check_compute

API = "https://api.anthropic.com/v1/messages"
def _model() -> str:
    import yaml

    p = ROOT / "factory.yaml"
    cfg = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    return os.environ.get("FACTORY_IMPLEMENT_MODEL", cfg.get("implement", {}).get("model", "claude-sonnet-5-5"))


MODEL = _model()
PY = {"int": "int", "decimal": "decimal.Decimal", "text": "str", "date": "datetime.date", "bool": "bool"}

PROMPT = """Python の関数を1つだけ書いてください。コードだけを ```python で囲んで返します。

関数名: {fn}
引数: {args}
返り値: {ret}（または None）
決まり（設計書の言葉のまま）:
{rule}

例（引数 → 返り値）:
{examples}

守ること:
- 引数だけで答えが決まる純粋関数にする（DB・ファイル・ネットワーク・時刻・乱数・グローバル変数を使わない）
- import してよいのは decimal / datetime / math だけ
- どの引数も None になりうる。None でも、どんな値でも例外を出さない
- クラス・try・while・lambda は使わない
- モジュールの直下には import と関数だけを書く
{feedback}"""


def _ask(prompt: str) -> str:
    r = httpx.post(
        API,
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": MODEL, "max_tokens": 2000, "messages": [{"role": "user", "content": prompt}]},
        timeout=120,
    )
    r.raise_for_status()
    text = "".join(b.get("text", "") for b in r.json()["content"])
    if "```" in text:
        text = text.split("```python", 1)[-1] if "```python" in text else text.split("```", 1)[1]
        text = text.split("```", 1)[0]
    return text.strip() + "\n"


def implement(force: bool = False) -> int:
    domain = load_domain()
    todo = [(s, n) for s in load_specs() for n in s.computes if force or not compute_path(s, n).exists()]
    if not todo:
        print("書く計算関数はありません")
        return 0
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY が無いので書けません。対象:", ", ".join(compute_fn(s, n) for s, n in todo))
        return 1
    bad = 0
    for spec, name in todo:
        c = spec.computes[name]
        of = output_fields(spec, domain)
        fn = compute_fn(spec, name)
        args = ", ".join(f"{a}: {PY[of[a].type]} | None" for a in c.args)
        examples = "\n".join(f"- {ex.args!r} → {ex.expect!r}" for ex in c.examples)
        feedback = ""
        for attempt in range(1, 4):
            src = _ask(PROMPT.format(fn=fn, args=args, ret=PY[c.returns], rule=c.rule, examples=examples, feedback=feedback))
            src = f"# AI が実装（{MODEL}）。手で直さず、直すときは設計書の rule と例を変えて python -m factory implement --force\n" + src
            errs = guard_compute(src, fn)
            if not errs:
                errs = check_compute(spec, domain, name, src)[0]
            if not errs:
                p = compute_path(spec, name)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(src, encoding="utf-8")
                print(f"✅ {fn}（{attempt}回目で合格）→ {p.relative_to(ROOT)}")
                break
            print(f"   {fn} {attempt}回目: 不合格 {errs[:3]}")
            feedback = "\n前の答えは次の理由で不合格でした。直してください:\n" + "\n".join(f"- {e}" for e in errs[:10])
        else:
            print(f"❌ {fn}: 3回とも不合格。rule と例を見直してください")
            bad += 1
    return 1 if bad else 0
