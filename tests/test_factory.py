"""工場そのもののテスト（設計書ではなく、ゲート・生成・参照実装が正しく動くか）。"""
import datetime
import decimal
import os
import random

import psycopg
import pytest

from factory.check import check_spec, guard_compute
from factory.generate import stale
from factory.model import Spec, load_domain, load_specs
from factory.reference import _ratio, _rank, answer
from factory.sqlbuild import ROUND_DIV_FN

DOMAIN = load_domain()
DB = os.environ.get("FACTORY_TEST_DATABASE_URL", "postgresql://app@localhost:55432/factory")


def spec(**kw) -> Spec:
    base = dict(name="X", summary="s", kind="list", source="ad_daily_stats", output=["id"],
                order=[{"field": "id"}], paging={"default": 10, "max": 100},
                examples=[{"name": "e", "input": {}, "expect": {"items": []}}])
    base.update(kw)
    return Spec.model_validate(base)


def test_正しい設計書はゲートを通る():
    assert check_spec(spec(), DOMAIN) == []


@pytest.mark.parametrize("kw, word", [
    ({"order": [{"field": "stat_date"}]}, "主キー"),
    ({"paging": None}, "paging"),
    ({"output": ["nothing"]}, "nothing"),
    ({"source": "nope"}, "nope"),
    ({"params": {"m": {"type": "text", "filter": "in", "column": "media"}}}, "max_items"),
    ({"params": {"m": {"type": "int", "filter": "eq", "column": "media"}}}, "型"),
    ({"params": {"m": {"type": "int", "filter": "prefix", "column": "clicks"}}}, "prefix"),
    ({"examples": []}, "examples"),
    ({"lookup": {"x": {"via": "media", "column": "client_name"}}}, "references"),
    ({"kind": "aggregate", "output": [], "paging": None, "group_by": ["media"], "measures": {"c": {"fn": "count"}},
      "order": [{"field": "c"}]}, "group_by"),
    ({"kind": "aggregate", "output": [], "paging": None, "measures": {"c": {"fn": "count"}}, "limit": 3}, "order"),
])
def test_まちがった設計書はゲートで止まる(kw, word):
    errs = check_spec(spec(**kw), DOMAIN)
    assert any(word in e for e in errs), errs


@pytest.mark.parametrize("kind, kw, word", [
    ("create", {"params": {"client_name": {"type": "text", "required": True, "column": "client_name"}}}, "client_code"),
    ("update", {"params": {"client_name": {"type": "text", "column": "client_name"}}}, "主キー"),
    ("update", {"lock": "version", "params": {"id": {"type": "int", "required": True, "column": "id"},
                                              "client_name": {"type": "text", "column": "client_name"}}}, "版"),
    ("create", {"idempotent": True, "params": {"id": {"type": "int", "required": True, "column": "id"}}}, "自動採番"),
])
def test_登録更新削除のゲート(kind, kw, word):
    s = Spec.model_validate(dict(name="X", summary="s", kind=kind, source="clients",
                                 examples=[{"name": "e", "input": {}, "expect": {}}], **kw))
    assert any(word in e for e in check_spec(s, DOMAIN)), check_spec(s, DOMAIN)


@pytest.mark.parametrize("src, word", [
    ("import os\ndef f(x):\n    return os.getcwd()\n", "os"),
    ("def f(x):\n    return open('a').read()\n", "open"),
    ("import socket\ndef f(x):\n    return 1\n", "socket"),
    ("X = []\ndef f(x):\n    X.append(x)\n    return x\n", "直下"),
    ("def f(x):\n    global Y\n    return x\n", "global"),
    ("def f(x):\n    return x.__class__\n", "__class__"),
    ("def f(x):\n    while True:\n        pass\n", "While"),
])
def test_計算関数のゲートは純粋でない関数を落とす(src, word):
    errs = guard_compute(src, "f")
    assert any(word in e for e in errs), errs


def test_計算関数のゲートは純粋な関数を通す():
    assert guard_compute("import decimal\n\ndef f(x):\n    return None if x is None else decimal.Decimal(x) * 2\n", "f") == []


def test_生成物は設計書と一致している():
    assert stale(load_specs(), DOMAIN) == []


def test_順位は同点が同じで次は飛ぶ():
    from factory.model import Order

    rows = [{"c": 5}, {"c": 9}, {"c": 5}, {"c": None}, {"c": 1}]
    assert _rank(rows, [Order(field="c", dir="desc")]) == [3, 2, 3, 1, 5]  # 降順は null が最初


def test_参照実装_分母0はnull_NULLは合計しない():
    s = spec(kind="aggregate", output=[], paging=None, group_by=["media"],
             measures={"c": {"fn": "sum", "column": "conversions"}, "r": {"fn": "sum", "column": "revenue"},
                       "cost": {"fn": "sum", "column": "cost"}},
             derived={"cpa": {"ratio": ["cost", "c"], "scale": 0}},
             order=[{"field": "media"}])
    rows = [dict(id=1, client_id=1, stat_date=datetime.date(2026, 1, 1), media="google", campaign_name="",
                 impressions=0, clicks=0, cost=decimal.Decimal("10.00"), conversions=0, revenue=None, is_deleted=False)]
    st, body = answer(s, DOMAIN, {"ad_daily_stats": rows}, {})
    assert st == 200
    assert body["items"] == [{"media": "google", "c": 0, "r": None, "cost": "10.00", "cpa": None}]


@pytest.fixture(scope="module")
def pg():
    try:
        c = psycopg.connect(DB, autocommit=True)
    except psycopg.OperationalError:
        pytest.skip("Postgres が無い")
    c.execute(ROUND_DIV_FN)
    yield c
    c.close()


def test_率の丸めはSQLとPythonで一致する(pg):
    rng = random.Random(0)
    cases = []
    for _ in range(2000):
        n = rng.choice([rng.randint(0, 10**6), rng.randint(0, 10**19), decimal.Decimal(rng.randint(0, 10**9)) / 100, -rng.randint(0, 999)])
        d = rng.choice([rng.randint(1, 10**4), rng.randint(1, 10**12), decimal.Decimal(rng.randint(1, 10**6)) / 100, -rng.randint(1, 99)])
        s = rng.randint(0, 8)
        cases.append((decimal.Decimal(n), decimal.Decimal(d), s))
    cases += [(decimal.Decimal(1), decimal.Decimal(8), 2), (decimal.Decimal(-1), decimal.Decimal(8), 2),
              (decimal.Decimal(5), decimal.Decimal(2), 0), (decimal.Decimal(9241386435364257793), decimal.Decimal(6), 4)]
    got = pg.execute("SELECT factory_round_div(n, d, s) FROM unnest(%s::numeric[], %s::numeric[], %s::int[]) AS x(n, d, s)",
                     ([c[0] for c in cases], [c[1] for c in cases], [c[2] for c in cases])).fetchall()
    for (n, d, s), (g,) in zip(cases, got):
        assert g == _ratio(n, d, s), (n, d, s, g, _ratio(n, d, s))
