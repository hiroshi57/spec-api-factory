"""AI 審査の周回の決まりを、偽のモデルで確かめる（本物のモデルは呼ばない）。"""
import shutil
from pathlib import Path

import pytest

from factory import review as rv
from factory.model import load_domain, load_spec

DOMAIN = load_domain()
SRC = Path(__file__).resolve().parent.parent / "design" / "ads" / "GetClient.yaml"


@pytest.fixture()
def spec(tmp_path):
    d = tmp_path / "design" / "ads"
    d.mkdir(parents=True)
    shutil.copy(SRC, d / "GetClient.yaml")
    return load_spec(d / "GetClient.yaml")


class Fake:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = 0
        self.prompts = []

    def __call__(self, prompt, model):
        self.calls += 1
        self.prompts.append(prompt)
        return {"questions": self.answers.pop(0) if self.answers else []}


Q1 = {"severity": "major", "about": "params.id", "question": "削除済みのクライアントも返しますか？", "options": ["返す", "返さない"]}


def test_質問があれば止まり_答えれば通る(spec):
    fake = Fake([Q1], [])
    st, rec = rv.review_one(spec, DOMAIN, fake, "m", 3)
    assert st == "blocked" and rec["rounds"][0]["questions"][0]["id"] == "R1-F1"
    rv.answer(spec, ["R1-F1=2"])
    st, rec = rv.review_one(spec, DOMAIN, fake, "m", 3)
    assert st == "passed" and rec["passed"]
    assert "R1-F1: 削除済みのクライアントも返しますか？ → 返さない" in fake.prompts[1]


def test_同じ質問は言い方を変えても捨てる(spec):
    fake = Fake([Q1], [{**Q1, "question": "削除済みの クライアントも 返しますか"}], [{**Q1, "question": "別の聞き方", "same_as": "R1-F1"}])
    rv.review_one(spec, DOMAIN, fake, "m", 3)
    rv.answer(spec, ["R1-F1=1"])
    st, rec = rv.review_one(spec, DOMAIN, fake, "m", 3)
    assert st == "passed" and rec["rounds"][1]["questions"] == []


def test_通った設計書は変わらなければモデルを呼ばない(spec):
    fake = Fake([])
    assert rv.review_one(spec, DOMAIN, fake, "m", 3)[0] == "passed"
    assert rv.review_one(spec, DOMAIN, fake, "m", 3)[0] == "skipped"
    assert fake.calls == 1
    Path(spec.path).write_text(Path(spec.path).read_text(encoding="utf-8").replace("1件返す", "1件だけ返す"), encoding="utf-8")
    assert rv.review_one(spec, DOMAIN, Fake([]), "m", 3)[0] == "passed"  # 変えたら審査し直す


def test_上限を超えた周の新しいmajorは止めない_blockerは止める(spec):
    qs = [[{**Q1, "question": f"質問{i}", "options": [str(i)]}] for i in range(4)]
    fake = Fake(*qs, [{**Q1, "question": "質問5", "options": ["5"]}], [{**Q1, "severity": "blocker", "question": "重大", "options": ["x"]}])
    for i in range(3):
        st, _ = rv.review_one(spec, DOMAIN, fake, "m", 3)
        assert st == "blocked"
        rv.answer(spec, [f"R{i + 1}-F1=1"])
    st, rec = rv.review_one(spec, DOMAIN, fake, "m", 3)  # 4周目: 3周続けて止まった後なので、新しい major は上限扱い
    assert st == "passed" and rec["rounds"][-1]["questions"][0].get("capped")
