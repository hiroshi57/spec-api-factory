"""AI 審査: 設計書を強いモデルに読ませ、あいまいな所を「質問」として返させる。

記録は design/<領域>/<API名>.review.yaml（PR に一緒にコミットする）:
  passed: 最後に通ったときの指紋（設計書＋参照する表の定義＋プロンプト＋モデル）
  rounds: 周回ごとの質問（ID は R<周回>-F<番号>）
  answers: 質問 ID → 回答

決まり:
- 指紋が前回通ったときと同じなら、モデルを呼ばない（再審査の省略。審査はぶれるので、通った設計書を蒸し返さない）
- 回答済みの質問は二度と聞かない（モデルに全回答を渡す ＋ 同じ文・同じ項目と選択肢の質問は機械的に捨てる ＋ same_as の指定）
- blocker / major の未回答があれば止める。ただし連続で max_rounds 周を超えたら、新しい major は「上限」扱いで止めない
- AI の判定は「質問があるか」だけに使い、コードの合否には使わない（合否は check・検収で決める）
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
import yaml

from .model import ROOT, Domain, Spec, load_domain, load_specs

API = "https://api.anthropic.com/v1/messages"
PROMPT_VERSION = "v2"

PROMPT = """あなたは API 設計書の審査役です。下の設計書を読み、このままコードにすると
「書いた人の意図と違う動き」になりうる、あいまいな点だけを質問してください。

聞かないこと（機械チェック済み・または工場が決める）:
- 列や型の存在、書式、ページングの上限、並びの決め手の有無、索引
- 性能（QPS・p99）、実装方法、テストの書き方
- 下の「これまでの回答」で答えが出ていること（言い方を変えても同じ内容なら聞かない）

聞くべきこと（例）:
- 期間の端を含むか、0件のとき、NULL の行の扱い、分母が0のとき、削除済み・無効な行の扱い
- 権限・誰が使うか（設計書の owner / background と矛盾していないか）
- 「例」が業務の大事なケースを押さえているか（足りない例があれば、入力と期待する出力を提案）
- 登録・更新・削除: 二重送信、同時更新、消してよいか、元に戻せるか

重さ（severity）:
- blocker: このままだと業務を誤る（お金・件数の数え方を間違える 等）
- major: 決めておかないと、あとで食い違う
- minor: 書いておくと親切

出力は JSON だけ:
{{"questions": [{{"severity": "blocker|major|minor", "about": "対象の項目（params.date_to など）",
  "question": "質問", "options": ["選択肢1", "選択肢2"], "same_as": null}}]}}
「これまでの回答」と同じ内容の質問は出さないこと。もし出すなら same_as にその ID を書く。
問題が無ければ {{"questions": []}}。

# 設計書
{spec}

# 参照しているテーブル
{tables}

# これまでの回答（ID: 質問 → 回答）
{answers}
"""


# ---------------- 設定・記録 ----------------
def settings() -> dict[str, Any]:
    p = ROOT / "factory.yaml"
    cfg = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
    r = (cfg or {}).get("review", {})
    return {"model": os.environ.get("FACTORY_REVIEW_MODEL", r.get("model", "claude-opus-5-5")),
            "max_rounds": int(r.get("max_rounds", 3))}


def record_path(spec: Spec) -> Path:
    p = Path(spec.path)  # type: ignore[arg-type]
    return p.with_name(p.stem + ".review.yaml")


def load_record(spec: Spec) -> dict[str, Any]:
    p = record_path(spec)
    rec = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else None
    return rec or {"passed": None, "rounds": [], "answers": {}}


def save_record(spec: Spec, rec: dict[str, Any]) -> None:
    record_path(spec).write_text(
        "# AI 審査の記録（factory review / factory answer が書く。PR に一緒にコミットする）\n"
        + yaml.safe_dump(rec, allow_unicode=True, sort_keys=False, width=200),
        encoding="utf-8",
    )


def tables_for(spec: Spec, domain: Domain) -> dict[str, Any]:
    """設計書が参照する表（source と lookup の先）だけ。関係ない表を変えても再審査しない。"""
    names = [spec.source]
    t = domain.tables.get(spec.source)
    for lk in spec.lookup.values():
        if t and t.columns.get(lk.via) and t.columns[lk.via].references:
            names.append(t.columns[lk.via].references.split(".")[0])  # type: ignore[union-attr]
    return {n: domain.tables[n].model_dump(exclude_defaults=True) for n in dict.fromkeys(names) if n in domain.tables}


def fingerprint(spec: Spec, domain: Domain, model: str) -> str:
    text = Path(spec.path).read_text(encoding="utf-8")  # type: ignore[arg-type]
    blob = json.dumps({"spec": yaml.safe_load(text), "tables": tables_for(spec, domain), "prompt": PROMPT_VERSION + PROMPT,
                       "model": model}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _norm(s: str) -> str:
    return re.sub(r"[\s、。,.?？「」（）()]", "", s or "").lower()


def all_questions(rec: dict[str, Any]) -> dict[str, dict]:
    return {q["id"]: q for r in rec["rounds"] for q in r["questions"]}


def open_questions(rec: dict[str, Any]) -> list[dict]:
    return [q for q in all_questions(rec).values() if q["id"] not in rec["answers"] and q["severity"] != "dropped"]


def blocking(rec: dict[str, Any]) -> list[dict]:
    return [q for q in open_questions(rec) if q["severity"] == "blocker" or (q["severity"] == "major" and not q.get("capped"))]


# ---------------- 1周 ----------------
Asker = Callable[[str, str], dict]


def ask_anthropic(prompt: str, model: str) -> dict:
    r = httpx.post(
        API,
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": model, "max_tokens": 4000, "messages": [{"role": "user", "content": prompt}]},
        timeout=180,
    )
    r.raise_for_status()
    text = "".join(b.get("text", "") for b in r.json()["content"])
    return json.loads(text[text.find("{"): text.rfind("}") + 1])


def review_one(spec: Spec, domain: Domain, ask: Asker, model: str, max_rounds: int, now: Optional[str] = None) -> tuple[str, dict]:
    """戻り値: (状態, 記録)。状態は skipped / passed / blocked。"""
    rec = load_record(spec)
    fp = fingerprint(spec, domain, model)
    if rec.get("passed") == fp:
        return "skipped", rec
    prev = all_questions(rec)
    answered_text = "\n".join(f"- {qid}: {prev[qid]['question']} → {a['answer']}" for qid, a in rec["answers"].items() if qid in prev)
    prompt = PROMPT.format(
        spec=Path(spec.path).read_text(encoding="utf-8"),  # type: ignore[arg-type]
        tables=yaml.safe_dump(tables_for(spec, domain), allow_unicode=True, sort_keys=False),
        answers=answered_text or "（なし）",
    )
    res = ask(prompt, model)
    n = len(rec["rounds"]) + 1
    failing_before = 0
    for r in reversed(rec["rounds"]):
        if r.get("result") == "blocked":
            failing_before += 1
        else:
            break
    seen_text = {_norm(q["question"]): q["id"] for q in prev.values()}
    seen_opt = {(_norm(q.get("about", "")), tuple(_norm(o) for o in q.get("options", []))): q["id"] for q in prev.values() if q.get("options")}
    kept = []
    for i, q in enumerate(res.get("questions", []), 1):
        q = {"id": f"R{n}-F{i}", "severity": q.get("severity", "minor"), "about": q.get("about", ""),
             "question": q.get("question", ""), "options": q.get("options") or [], "same_as": q.get("same_as")}
        dup = None
        if q["same_as"] and q["same_as"] in prev:
            dup = q["same_as"]
        dup = dup or seen_text.get(_norm(q["question"])) or seen_opt.get((_norm(q["about"]), tuple(_norm(o) for o in q["options"])))
        if dup:
            continue  # 重複した質問は捨てる（記録にも残さない）
        if q["severity"] == "major" and failing_before >= max_rounds:
            q["capped"] = True  # 上限を超えた周の新しい major は止めない
        q.pop("same_as")
        kept.append(q)
    rec["rounds"].append({"round": n, "at": now or datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                          "model": model, "fingerprint": fp, "questions": kept})
    state = "blocked" if blocking(rec) else "passed"
    rec["rounds"][-1]["result"] = state
    if state == "passed":
        rec["passed"] = fp
    save_record(spec, rec)
    return state, rec


def answer(spec: Spec, pairs: list[str], by: str = "") -> list[str]:
    """F の ID=回答。回答は 選択肢の番号 / "文" / keep:"いまの動き" のどれか。"""
    rec = load_record(spec)
    qs = all_questions(rec)
    msgs = []
    for pr in pairs:
        qid, _, val = pr.partition("=")
        if qid not in qs:
            msgs.append(f"{qid}: そんな質問はありません")
            continue
        q = qs[qid]
        if val.isdigit() and q.get("options") and 1 <= int(val) <= len(q["options"]):
            text = q["options"][int(val) - 1]
        elif val.startswith("keep:"):
            text = "いまの動きのまま: " + val[5:].strip('"')
        else:
            text = val.strip('"')
        rec["answers"][qid] = {"answer": text, "by": by or os.environ.get("USER", ""),
                               "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
        msgs.append(f"{qid}: {text}")
    save_record(spec, rec)
    return msgs


# ---------------- まとめ ----------------
def _changed(base: str) -> set[str]:
    out = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"], cwd=ROOT, capture_output=True, text=True)
    return {line.strip() for line in out.stdout.splitlines()}


def review(changed_base: str | None = None, ask: Optional[Asker] = None) -> int:
    cfg = settings()
    if ask is None:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print("ANTHROPIC_API_KEY が無いので AI 審査はとばします")
            return 0
        ask = ask_anthropic
    domain = load_domain()
    specs = load_specs()
    if changed_base:
        ch = _changed(changed_base)
        specs = [s for s in specs if Path(s.path).resolve().relative_to(ROOT).as_posix() in ch or any(c.startswith("domain/") for c in ch)]
    md = ["## AI 審査", ""]
    blocked = False
    for s in specs:
        state, rec = review_one(s, domain, ask, cfg["model"], cfg["max_rounds"])
        if state == "skipped":
            md.append(f"### {s.name} — 前回の審査から変わっていないので省略 ✅")
            continue
        opened = open_questions(rec)
        md.append(f"### {s.name} — {'通過 ✅' if state == 'passed' else '回答待ち ❌'}（{len(rec['rounds'])}周目）")
        for q in opened:
            tag = "上限超えのため止めない" if q.get("capped") else q["severity"]
            md.append(f"- **{q['id']}**（{tag} / {q['about']}）{q['question']}")
            for i, o in enumerate(q["options"], 1):
                md.append(f"  {i}. {o}")
        if opened:
            rel = record_path(s).relative_to(ROOT).as_posix()
            md.append(f"\n回答: `python -m factory answer {s.name} {opened[0]['id']}=1` のように答え、`{rel}` をコミットしてください。")
        md.append("")
        blocked = blocked or state == "blocked"
    out = ROOT / ".factory"
    out.mkdir(exist_ok=True)
    (out / "review.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))
    return 1 if blocked else 0
