"""③ 検収。合否はここの結果だけで決める（AI の自己申告は使わない）。

1. 例          設計書の「この入力ならこの出力（と、実行後のテーブル）」
2. 型テスト     型・範囲・桁数・長さから自動で作る不正な入力が 422 / 413 になるか
3. 差分テスト   ランダムな準備データと入力で、生成 API と参照実装（設計書の意味を Python で直接計算）を突き合わせる
               登録・更新・削除は、返り値に加えて実行後のテーブル全体も比べる
4. 同時アクセス 楽観ロック（1人だけ成功）・冪等キー（1件だけ登録）・一意制約・参照の並行の一貫性
5. 計算関数     AI が書いた関数を、例・どんな入力でも落ちないか・関数の変異テストで確かめる
6. 変異テスト   生成コード（SQL と Python）を1か所ずつ壊し、上のテストが気づくか（気づかなければテスト不足）
"""
from __future__ import annotations

import ast
import datetime
import decimal
import importlib
import json
import logging
import os
import random
import re
import sys
import threading
import time
import types
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import psycopg
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from . import datagen, reference
from .generate import compute_fn, compute_path, snake
from .model import Column, Domain, Spec, output_fields, resolve
from .sqlbuild import q, schema_sql


# ================= DB の準備 =================
def test_db_url() -> str:
    url = os.environ.get("FACTORY_TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or "postgresql://app@localhost:55432/factory"
    host = urlparse(url).hostname or ""
    if host not in ("localhost", "127.0.0.1", "postgres", "db") and os.environ.get("FACTORY_ALLOW_RESET") != "1":
        raise SystemExit(f"検収はテーブルを作り直します。ローカル以外（{host}）では FACTORY_ALLOW_RESET=1 が必要です")
    return url


def icu_db(url: str) -> str:
    """照合順序が C の DB だと「文字コード順の指定（COLLATE "C"）」が抜けても気づけない。
    本番に近い日本語の照合順序（ICU ja-JP）の検収用 DB を隣に作って、そちらを使う。"""
    with psycopg.connect(url, autocommit=True) as c:
        coll, prov, name = c.execute(
            "SELECT datcollate, datlocprovider, current_database() FROM pg_database WHERE datname = current_database()").fetchone()
        if prov == "i" or coll not in ("C", "POSIX", "C.UTF-8", "C.utf8"):
            return url
        ja = f"{name}_ja"
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (ja,)).fetchone():
            c.execute(f"CREATE DATABASE {q(ja)} TEMPLATE template0 ENCODING 'UTF8' LOCALE_PROVIDER icu ICU_LOCALE 'ja-JP' LOCALE 'C.UTF-8'")
    u = urlparse(url)
    return u._replace(path="/" + ja).geturl()


class TestDB:
    def __init__(self, domain: Domain, specs: list[Spec] | None = None):
        self.domain = domain
        self.url = icu_db(test_db_url())
        os.environ["DATABASE_URL"] = self.url
        logging.getLogger("api").disabled = True  # 変異で起きる 500 のログを出さない
        self.conn = psycopg.connect(self.url, autocommit=True, row_factory=dict_row)
        with self.conn.cursor() as cur:
            for t in list(domain.tables) + ["_idempotency"]:
                cur.execute(f"DROP TABLE IF EXISTS {q(t)} CASCADE")
            cur.execute(schema_sql(domain, specs))

    def fill(self, rows_by_table: dict[str, list[dict]]) -> dict[str, list[dict]]:
        """行を入れる。書いていない列は型の既定値で埋める。入れた行（完全な形）を返す。"""
        full: dict[str, list[dict]] = {}
        with self.conn.cursor() as cur:
            cur.execute("TRUNCATE " + ", ".join(q(t) for t in list(self.domain.tables) + ["_idempotency"]))
            for tname, t in self.domain.tables.items():
                rows = rows_by_table.get(tname, [])
                cols = list(t.columns)
                done = [{c: _coerce(r[c], t.columns[c]) if c in r else _default(t.columns[c], c, t.primary_key, i)
                         for c in cols} for i, r in enumerate(rows, 1)]
                if done:
                    ph = ", ".join(f"%({c})s" for c in cols)
                    cur.executemany(f"INSERT INTO {q(tname)} ({', '.join(q(c) for c in cols)}) OVERRIDING SYSTEM VALUE VALUES ({ph})", done)
                full[tname] = done
        self.sync_sequences()
        return full

    def sync_sequences(self) -> None:
        """自動採番を「いまの最大値＋1」にそろえる（参照実装と同じ番号になるように）。"""
        with self.conn.cursor() as cur:
            for tname, t in self.domain.tables.items():
                for cname, c in t.columns.items():
                    if c.generated:
                        cur.execute(f"SELECT setval(pg_get_serial_sequence(%s, %s), COALESCE((SELECT MAX({q(cname)}) FROM {q(tname)}), 0) + 1, false)",
                                    (q(tname), cname))

    def state(self) -> dict[str, list[dict]]:
        out = {}
        with self.conn.cursor() as cur:
            for tname, t in self.domain.tables.items():
                cur.execute(f"SELECT * FROM {q(tname)}")
                out[tname] = cur.fetchall()
        return out

    def close(self) -> None:
        self.conn.close()


def _default(c: Column, cname: str, pk: list[str], i: int) -> Any:
    if c.nullable:
        return None
    if cname in pk and c.type == "int":
        return i
    if c.min is not None and c.type == "int":
        return int(c.min)
    return {"int": 0, "decimal": decimal.Decimal(0), "text": "", "date": datetime.date(2000, 1, 1), "bool": False}[c.type]


def _coerce(v: Any, c: Column) -> Any:
    if v is None:
        return None
    if c.type == "decimal":
        return decimal.Decimal(str(v))
    if c.type == "date" and not isinstance(v, datetime.date):
        return datetime.date.fromisoformat(str(v))
    return v


def norm_state(state: dict[str, list[dict]], domain: Domain, only: Optional[list[str]] = None) -> dict:
    out = {}
    for tname, t in domain.tables.items():
        if only and tname not in only:
            continue
        rows = []
        for r in state.get(tname, []):
            rows.append({c: reference._json(r.get(c), col.type, col.scale) for c, col in t.columns.items()})
        rows.sort(key=lambda r: tuple(str(r[k]) for k in t.primary_key))
        out[tname] = rows
    return out


# ================= 呼び出し =================
def load_module(spec: Spec):
    mod = importlib.import_module(f"app.generated.{snake(spec.name)}")
    return importlib.reload(mod)


def variant(spec: Spec, source: str):
    """変異させたソースから、別のモジュールとして作る。"""
    name = f"app.generated._mut_{snake(spec.name)}"
    mod = types.ModuleType(name)
    mod.__file__ = f"<mutant {spec.name}>"
    sys.modules[name] = mod
    exec(compile(source, mod.__file__, "exec"), mod.__dict__)
    return mod


def client_for(mod) -> TestClient:
    from app.main import build_app

    os.environ["AUTH_MODE"] = "none"
    return TestClient(build_app([mod.router]), raise_server_exceptions=False)


def call(client: TestClient, spec: Spec, body: Any, headers: dict | None = None, raw: bytes | None = None) -> tuple[int, Any]:
    if raw is not None:
        r = client.post(f"/rpc/{spec.name}", content=raw, headers={"content-type": "application/json", **(headers or {})})
    else:
        r = client.post(f"/rpc/{spec.name}", json=datagen.to_json(body), headers=headers or {})
    try:
        js = r.json()
    except Exception:  # noqa: BLE001
        js = r.text
    return r.status_code, js


def norm(v: Any) -> Any:
    return json.loads(json.dumps(datagen.to_json(v), ensure_ascii=False, default=str))


def same_body(status: int, got: Any, exp: Any) -> bool:
    """成功は本文全体、エラーは error.code だけを比べる。"""
    if status >= 400:
        return isinstance(got, dict) and isinstance(exp, dict) and got.get("error", {}).get("code") == exp.get("error", {}).get("code")
    return norm(got) == norm(exp)


# ================= 結果 =================
@dataclass
class Result:
    api: str
    kind: str
    examples: tuple[int, int] = (0, 0)
    typed: tuple[int, int] = (0, 0)
    diff_cases: int = 0
    diff_fail: int = 0
    concurrency: list[str] = field(default_factory=list)
    computes: list[str] = field(default_factory=list)
    mutants: int = 0
    killed: int = 0
    survivors: list[str] = field(default_factory=list)
    guarded: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        # 逃げ道（kind: sql）は例だけが頼りなので、見逃した変異は警告にとどめる（例を足すと強くなる）
        return not self.failures and (self.kind == "sql" or not self.survivors)


# ================= 1. 例 =================
def run_example(spec: Spec, domain: Domain, db: TestDB, client: TestClient, ex) -> Optional[str]:
    db.fill(ex.data)
    for i, st in enumerate([ex] + list(ex.steps)):
        db.sync_sequences()
        status, body = call(client, spec, st.input, st.headers)
        label = "" if i == 0 else f"（手順{i + 1}）"
        if status != st.expect_status:
            return f"例「{ex.name}」{label}: 期待 {st.expect_status} / 実際 {status} {json.dumps(body, ensure_ascii=False, default=str)[:400]}"
        if st.expect is not None:
            exp = st.expect
            if status >= 400:
                if not same_body(status, body, {"error": exp.get("error", exp)}):
                    return f"例「{ex.name}」{label}: エラーコードが違う 期待 {exp} / 実際 {body}"
            elif norm(body) != norm(exp):
                return (f"例「{ex.name}」{label}: 期待 {json.dumps(norm(exp), ensure_ascii=False)[:400]} / "
                        f"実際 {json.dumps(body, ensure_ascii=False, default=str)[:400]}")
        if st.expect_state is not None:
            got = norm_state(db.state(), domain, list(st.expect_state))
            exp_full = {t: [_complete(r, domain.tables[t]) for r in rows] for t, rows in st.expect_state.items()}
            exp_n = norm_state(exp_full, domain, list(st.expect_state))
            if got != exp_n:
                return f"例「{ex.name}」{label}: 実行後のテーブルが違う 期待 {json.dumps(exp_n, ensure_ascii=False)[:500]} / 実際 {json.dumps(got, ensure_ascii=False)[:500]}"
    return None


def _complete(r: dict, t) -> dict:
    return {c: _coerce(r[c], col) if c in r else _default(col, c, t.primary_key, 0) for c, col in t.columns.items()}


def run_examples(spec: Spec, domain: Domain, db: TestDB, client: TestClient, res: Result) -> None:
    ok = 0
    for ex in spec.examples:
        err = run_example(spec, domain, db, client, ex)
        if err:
            res.failures.append(err)
        else:
            ok += 1
    res.examples = (ok, len(spec.examples))


# ================= 2. 型テスト =================
def typed_cases(spec: Spec, domain: Domain) -> list[tuple[str, Any, int, Optional[bytes]]]:
    """(説明, 本文, 期待するステータス, 生の本文)。"""
    good = next((ex for ex in spec.examples if ex.expect_status < 400), spec.examples[0] if spec.examples else None)
    base = datagen.to_json(good.input) if good else {}
    cases: list[tuple[str, Any, int, Optional[bytes]]] = [
        ("知らない入力", {**base, "__unknown": 1}, 422, None),
        ("本文が配列", [base], 422, None),
        ("本文が JSON でない", None, 422, b"{not json"),
        ("本文が大きすぎる", None, 413, b'{"x":"' + b"a" * 70000 + b'"}'),
    ]
    for name, p in spec.params.items():
        f = resolve(spec, domain, p.column)
        assert f
        c = f.col

        def put(v):
            return {**base, name: [v] if p.filter == "in" else v}

        if p.required:
            cases.append((f"必須の {name} がない", {k: v for k, v in base.items() if k != name}, 422, None))
        if p.required and not (c.nullable and spec.is_command):
            cases.append((f"必須の {name} が null", {**base, name: None}, 422, None))
        if spec.kind == "update" and not p.required and not c.nullable:
            cases.append((f"NULL にできない {name} に null", {**base, name: None}, 422, None))
        wrong = {"int": "1", "decimal": "abc", "date": "2026-13-45", "bool": "true", "text": 123}[p.type]
        cases.append((f"{name} の型が違う（{wrong!r}）", put(wrong), 422, None))
        if p.type == "int":
            cases.append((f"{name} が bigint を超える", put(2**63), 422, None))
            cases.append((f"{name} に真偽値", put(True), 422, None))
            if c.min is not None:
                cases.append((f"{name} が下限 {c.min} 未満", put(int(c.min) - 1), 422, None))
        if p.type == "decimal":
            cases.append((f"{name} の小数が {c.scale} 桁を超える", put("1." + "1" * (c.scale + 1)), 422, None))
            cases.append((f"{name} の桁が {c.precision} を超える", put("9" * (c.precision - c.scale + 1)), 422, None))
            cases.append((f"{name} が NaN", put("NaN"), 422, None))
            if c.min is not None:
                cases.append((f"{name} が下限 {c.min} 未満", put(str(decimal.Decimal(str(c.min)) - 1)), 422, None))
        if p.type == "text" and not c.enum:
            cases.append((f"{name} が長すぎる", put("x" * ((c.max_length or 1000) + 1)), 422, None))
            cases.append((f"{name} に NUL 文字", put("a\x00b"), 422, None))
        if c.enum and p.type == "text":
            cases.append((f"{name} が選択肢にない", put("__x"), 422, None))
        if p.filter == "in":
            one = base.get(name, [None])[0]
            cases.append((f"{name} が上限 {p.max_items} 個を超える", {**base, name: [one] * ((p.max_items or 1) + 1)}, 422, None))
            cases.append((f"{name} が空", {**base, name: []}, 422, None))
    if spec.kind == "list" and spec.paging:
        cases.append(("page_size が最大を超える", {**base, "page_size": spec.paging.max + 1}, 422, None))
        cases.append(("page_size が 0", {**base, "page_size": 0}, 422, None))
        cases.append(("page が 0", {**base, "page": 0}, 422, None))
    return cases


def run_typed(spec: Spec, domain: Domain, db: TestDB, client: TestClient, res: Result) -> None:
    db.fill({})
    cases = typed_cases(spec, domain)
    ok = 0
    headers = {"Idempotency-Key": "typed"} if spec.idempotent else {}
    for label, body, want, raw in cases:
        st, js = call(client, spec, body, headers, raw=raw)
        if st == want and isinstance(js, dict) and "error" in js:
            ok += 1
        else:
            res.failures.append(f"型テスト「{label}」: {want} になるはずが {st} {str(js)[:200]}")
    res.typed = (ok, len(cases))


# ================= 3. 差分テスト =================
class Invalid(Exception):
    """入力が型の検査で断られる（API は 422 を返すはず）。"""


def _typed_req(mod, body: dict) -> tuple[dict, set[str]]:
    from pydantic import ValidationError

    try:
        m = mod.Request.model_validate(datagen.to_json(body))
    except ValidationError as e:
        raise Invalid(str(e)) from e
    return m.model_dump(), set(m.model_fields_set)


INVALID = (422, {"error": {"code": "VALIDATION"}})


def run_diff(spec, domain, db, client, mod, seed, datasets, per, stop_first=False) -> tuple[int, int, str]:
    rng = random.Random(f"{spec.name}:{seed}")
    n = fails = 0
    first = ""

    def fail(msg: str) -> bool:
        nonlocal fails, first
        fails += 1
        first = first or msg
        return stop_first

    for _ in range(datasets):
        data = datagen.dataset(rng, domain)
        if not spec.is_command:
            full = db.fill(data)
            for _ in range(per):
                body = datagen.request(rng, spec, domain, full)
                n += 1
                st, got = call(client, spec, body)
                try:
                    est, exp = reference.answer(spec, domain, full, _typed_req(mod, body)[0])
                except Invalid:
                    est, exp = INVALID
                if st != est or not same_body(st, got, exp):
                    if fail(f"入力 {json.dumps(datagen.to_json(body), ensure_ascii=False)} → API {st} "
                            f"{json.dumps(got, ensure_ascii=False, default=str)[:300]} / 参照 {est} {json.dumps(norm(exp), ensure_ascii=False)[:300]}"):
                        return n, fails, first
            continue
        # 登録・更新・削除: 冪等なら同じデータの上で続けて呼ぶ（キーの使い回しを試す）。それ以外は毎回まっさら
        full = db.fill(data)
        ref_state = full
        store: dict = {}
        prev: Optional[tuple[str, dict]] = None
        for _ in range(per):
            if not spec.idempotent:
                full = db.fill(data)
                ref_state = full
            body, sent = datagen.command_request(rng, spec, domain, ref_state)
            headers: dict[str, str] = {}
            key = None
            if spec.idempotent:
                if prev and rng.random() < 0.5:
                    key = prev[0]
                    if rng.random() < 0.7:
                        body, sent = prev[1], set(prev[1])
                else:
                    key = rng.choice(["k1", "k2", "k3", "k4"]) if rng.random() < 0.9 else None
                if key:
                    headers["Idempotency-Key"] = key
                    prev = (key, body)
            db.sync_sequences()
            n += 1
            st, got = call(client, spec, {k: body[k] for k in body if k in sent}, headers)
            try:
                typed, fset = _typed_req(mod, {k: body[k] for k in body if k in sent})
                est, exp, new_state = reference.command(spec, domain, ref_state, typed, fset, key, store)
            except Invalid:
                (est, exp), new_state = INVALID, ref_state
            got_state = norm_state(db.state(), domain)
            want_state = norm_state(new_state, domain)
            if st != est or not same_body(st, got, exp) or got_state != want_state:
                why = "返り値" if (st != est or not same_body(st, got, exp)) else "実行後のテーブル"
                if fail(f"{why}が違う。入力 {json.dumps(datagen.to_json({k: body[k] for k in body if k in sent}), ensure_ascii=False)} "
                        f"キー {key} → API {st} {json.dumps(got, ensure_ascii=False, default=str)[:250]} / 参照 {est} "
                        f"{json.dumps(norm(exp), ensure_ascii=False)[:250]}"):
                    return n, fails, first
                full = db.fill(data)  # ずれたら次はまっさらから
                ref_state, store, prev = full, {}, None
                continue
            ref_state = new_state
    return n, fails, first


# ================= 4. 同時アクセス =================
def _parallel(fn: Callable[[int], Any], n: int) -> list[Any]:
    out: list[Any] = [None] * n
    barrier = threading.Barrier(n)

    def run(i):
        barrier.wait()
        out[i] = fn(i)

    ts = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return out


def run_concurrency(spec: Spec, domain: Domain, db: TestDB, mod, res: Result, n: int = 8) -> None:
    t = domain.tables[spec.source]
    clients = [client_for(mod) for _ in range(n)]
    rng = random.Random(f"conc:{spec.name}")

    if not spec.is_command:
        data = datagen.dataset(rng, domain, n_max=40)
        full = db.fill(data)
        bodies = [datagen.request(rng, spec, domain) for _ in range(n * 3)]
        exp = []
        for b in bodies:
            try:
                exp.append(reference.answer(spec, domain, full, _typed_req(mod, b)[0]))
            except Invalid:
                exp.append(INVALID)
        got = _parallel(lambda i: [call(clients[i], spec, b) for b in bodies[i::n]], n)
        bad = 0
        for i in range(n):
            for (st, js), (est, ejs) in zip(got[i], exp[i::n]):
                if st != est or not same_body(st, js, ejs):
                    bad += 1
        if bad:
            res.failures.append(f"同時アクセス: 並行に呼ぶと {bad}/{len(bodies)} 件で答えがずれる")
        else:
            res.concurrency.append(f"並行 {n} 本で {len(bodies)} 件一致")
        return

    if spec.kind in ("update", "delete") and spec.lock:
        seed_rows = datagen.dataset(rng, domain)
        seed_rows[spec.source] = seed_rows[spec.source][:1] or [{}]
        full = db.fill(seed_rows)
        row = full[spec.source][0]
        body, _ = datagen.command_request(random.Random(1), spec, domain, full)
        for pn, p in spec.params.items():
            if p.column in t.primary_key or p.column == spec.lock:
                body[pn] = row[p.column]
        if spec.kind == "delete":  # 参照されていると消せないので、子の行を空にする
            for tname in domain.tables:
                if tname != spec.source:
                    with db.conn.cursor() as cur:
                        cur.execute(f"TRUNCATE {q(tname)}")
        sts = [s for s, _ in _parallel(lambda i: call(clients[i], spec, body), n)]
        ok = sts.count(200)
        if ok != 1 or any(s not in (200, 409, 404) for s in sts):
            res.failures.append(f"同時アクセス（楽観ロック）: 同じ版で {n} 本同時に送ると成功は1本のはずが {ok} 本（{sts}）")
        else:
            res.concurrency.append(f"楽観ロック: 同じ版で {n} 本同時 → 成功1本・残りは {sorted(set(sts) - {200})}")
        if spec.kind == "update":
            v = [r for r in db.state()[spec.source] if r[t.primary_key[0]] == row[t.primary_key[0]]][0][spec.lock]
            if v != row[spec.lock] + 1:
                res.failures.append(f"同時アクセス（楽観ロック）: 版が {row[spec.lock]}→{v}（+1 のはず）")

    if spec.kind == "create":
        db.fill(datagen.dataset(rng, domain))
        body, sent = datagen.command_request(random.Random(2), spec, domain, {})
        for pn, p in spec.params.items():  # 参照先がある値・一意な値にそろえる
            c = t.columns[p.column]
            if c.references:
                ptab, pcol = c.references.split(".")
                rows = db.state()[ptab]
                body[pn] = rows[0][pcol] if rows else None
        uniq_cols = {c for u in t.unique for c in u}
        for pn, p in spec.params.items():
            if p.column in uniq_cols:
                body[pn] = "並行テスト"
        before = len(db.state()[spec.source])
        if spec.idempotent:
            rs = _parallel(lambda i: call(clients[i], spec, body, {"Idempotency-Key": "same-key"}), n)
            after = len(db.state()[spec.source])
            bodies = {json.dumps(b, sort_keys=True, ensure_ascii=False) for _, b in rs}
            sts = [s for s, _ in rs]
            if after - before != 1 or len(bodies) != 1 or len(set(sts)) != 1:
                res.failures.append(f"同時アクセス（冪等キー）: 同じキーで {n} 本 → 登録 {after - before} 件・結果 {len(bodies)} 種類・状態 {sts}（1件・1種類のはず）")
            else:
                res.concurrency.append(f"冪等キー: 同じキーで {n} 本同時 → 登録1件・全員同じ結果（{sts[0]}）")
        elif uniq_cols:
            sts = [s for s, _ in _parallel(lambda i: call(clients[i], spec, body), n)]
            after = len(db.state()[spec.source])
            if sts.count(201) != 1 or after - before != 1:
                res.failures.append(f"同時アクセス（一意制約）: 同じ値で {n} 本 → 成功 {sts.count(201)} 本・登録 {after - before} 件（1のはず）")
            else:
                res.concurrency.append(f"一意制約: 同じ値で {n} 本同時 → 成功1本・残りは 409")


# ================= 5. 計算関数 =================
def _arg_types(spec: Spec, domain: Domain, c) -> list[Column]:
    of = output_fields(spec, domain)
    return [of[a] for a in c.args]


def _to_py(v: Any, col: Column) -> Any:
    return _coerce(v, col)


def _random_arg(rng: random.Random, col: Column) -> Any:
    if rng.random() < 0.2:
        return None
    if col.type == "int":
        return rng.choice([0, 1, -1, 7, 10**6, 2**53])
    if col.type == "decimal":
        return decimal.Decimal(rng.choice(["0", "0.01", "-1", "2999.99", "3000", "10000", "123456789.12"]))
    if col.type == "text":
        return rng.choice(["", "a", "広告", "😀"])
    if col.type == "date":
        return rng.choice(datagen.DATE_EDGE)
    return rng.choice([True, False])


def _ret_ok(v: Any, typ: str) -> bool:
    if v is None:
        return True
    return {"int": isinstance(v, int) and not isinstance(v, bool), "decimal": isinstance(v, (decimal.Decimal, int)),
            "text": isinstance(v, str), "date": isinstance(v, datetime.date), "bool": isinstance(v, bool)}[typ]


def _same_ret(got: Any, exp: Any, typ: str) -> bool:
    if typ == "decimal" and got is not None and exp is not None:
        return decimal.Decimal(str(got)) == decimal.Decimal(str(exp))
    if typ == "date" and isinstance(exp, str):
        exp = datetime.date.fromisoformat(exp)
    return got == exp


def check_compute(spec: Spec, domain: Domain, name: str, src: Optional[str] = None) -> tuple[list[str], int]:
    """(問題の一覧, 例の数)。src を渡すとそのソースで確かめる（変異テスト用）。"""
    c = spec.computes[name]
    fn_name = compute_fn(spec, name)
    p = compute_path(spec, name)
    if src is None:
        if not p.exists():
            return [f"計算関数 {fn_name} がまだありません（python -m factory implement で AI に書かせる）"], 0
        src = p.read_text(encoding="utf-8")
    ns: dict[str, Any] = {}
    try:
        exec(compile(src, str(p), "exec"), ns)
        fn = ns[fn_name]
    except Exception as e:  # noqa: BLE001
        return [f"{fn_name} を読み込めません: {e}"], 0
    types_ = _arg_types(spec, domain, c)
    errs = []
    for ex in c.examples:
        args = [_to_py(a, t) for a, t in zip(ex.args, types_)]
        try:
            got = fn(*args)
        except Exception as e:  # noqa: BLE001
            errs.append(f"例 {ex.args}: 例外 {type(e).__name__}: {e}")
            continue
        if not _same_ret(got, ex.expect, c.returns):
            errs.append(f"例 {ex.args}: 期待 {ex.expect!r} / 実際 {got!r}")
    rng = random.Random(fn_name)
    for _ in range(300):
        args = [_random_arg(rng, t) for t in types_]
        try:
            got = fn(*args)
        except Exception as e:  # noqa: BLE001
            errs.append(f"入力 {args} で例外 {type(e).__name__}: {e}（どんな入力でも落ちないこと）")
            break
        if not _ret_ok(got, c.returns):
            errs.append(f"入力 {args} で返り値の型が {c.returns} ではない: {got!r}")
            break
        if fn(*args) != got:
            errs.append(f"入力 {args} で呼ぶたびに結果が変わる（純粋関数ではない）")
            break
    return errs, len(c.examples)


def run_computes(spec: Spec, domain: Domain, res: Result) -> None:
    from .check import guard_compute

    for name in spec.computes:
        p = compute_path(spec, name)
        if p.exists():
            g = guard_compute(p.read_text(encoding="utf-8"), compute_fn(spec, name))
            if g:
                res.failures += [f"計算関数 {name}（経路のゲート）: {e}" for e in g]
                continue
        errs, n_ex = check_compute(spec, domain, name)
        if errs:
            res.failures += [f"計算関数 {name}: {e}" for e in errs]
            continue
        src = p.read_text(encoding="utf-8")
        ms = py_mutants(src, None)
        survived = [label for label, msrc in ms if not check_compute(spec, domain, name, msrc)[0]]
        res.mutants += len(ms)
        res.killed += len(ms) - len(survived)
        res.survivors += [f"計算関数 {name}: {s}（例を足してください）" for s in survived]
        res.computes.append(f"{name}: 例 {n_ex} 件・どんな入力でも落ちない・変異 {len(ms) - len(survived)}/{len(ms)} 検出")


# ================= 6. 変異テスト =================
_CMP_SWAP = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
             ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.In: ast.NotIn, ast.NotIn: ast.In}


def py_mutants(src: str, funcs: Optional[set[str]] = {"handle", "_compute"}) -> list[tuple[str, str]]:  # noqa: B006
    """Python の比較・論理・数の定数を1か所ずつ変える。funcs=None なら全関数。"""
    tree = ast.parse(src)
    limit_lines = {i for i, line in enumerate(src.splitlines(), 1) if 'params["_limit"]' in line}
    sites: list[tuple[ast.AST, str, Any]] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or (funcs is not None and fn.name not in funcs):
            continue
        for node in (n for stmt in fn.body for n in ast.walk(stmt)):  # デコレーター（説明用の数字）は対象外
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CMP_SWAP:
                sites.append((node, "cmp", type(node.ops[0])))
            elif isinstance(node, ast.BoolOp):
                sites.append((node, "bool", type(node.op)))
            elif isinstance(node, ast.Constant) and type(node.value) in (int, float) and not isinstance(node.value, bool):
                if node.lineno in limit_lines:
                    continue  # 1件多めに読むのは「次のページがあるか」を見るためだけ。+2 でも結果は同じ
                sites.append((node, "num", node.value))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and fn.name != "handle" and node.value:
                sites.append((node, "str", node.value))
    out = []
    for i, (node, kind, orig) in enumerate(sites):
        line = getattr(node, "lineno", 0)
        if kind == "cmp":
            node.ops = [_CMP_SWAP[orig]()]
            label = f"比較を {orig.__name__}→{_CMP_SWAP[orig].__name__}（{line}行目）"
        elif kind == "bool":
            node.op = ast.Or() if orig is ast.And else ast.And()
            label = f"and/or を入れ替え（{line}行目）"
        elif kind == "num":
            node.value = orig + 1
            label = f"数 {orig}→{orig + 1}（{line}行目）"
        else:
            node.value = orig + "_"
            label = f"文字 {orig!r} を変える（{line}行目）"
        try:
            out.append((label, ast.unparse(tree)))
        finally:
            if kind == "cmp":
                node.ops = [orig()]
            elif kind == "bool":
                node.op = orig()
            else:
                node.value = orig
    return out


def _nullable_term(term: str, spec: Spec, domain: Domain) -> bool:
    if "CASE" in term or "j_" in term:
        return True
    for ident in re.findall(r'"([^"]+)"', term):
        f = resolve(spec, domain, ident)
        if f and f.col.nullable:
            return True
    m = re.match(r"\s*(SUM|MIN|MAX)\(", term)
    return bool(m) and not spec.group_by


def _split_top(s: str) -> list[str]:
    """かっこの外の「, 」で分ける。"""
    out, depth, cur, i = [], 0, "", 0
    while i < len(s):
        ch = s[i]
        depth += ch == "("
        depth -= ch == ")"
        if depth == 0 and s.startswith(", ", i):
            out.append(cur)
            cur, i = "", i + 2
            continue
        cur += ch
        i += 1
    return out + [cur]


def sql_mutants(src: str, spec: Spec, domain: Domain) -> list[tuple[str, str]]:
    """生成モジュールのソース（SQL を含む）を1か所だけ小さく壊す。"""
    out: list[tuple[str, str]] = []

    def each(pattern: str, repl, label: str, flags=0):
        for m in re.finditer(pattern, src, flags):
            r = repl(m) if callable(repl) else repl
            if r is None:
                continue
            line = src.count("\n", 0, m.start()) + 1
            out.append((f"{label}（{line}行目）", src[: m.start()] + r + src[m.end():]))

    each(r" >= ", " > ", "以上→より大きい")
    each(r" <= ", " < ", "以下→より小さい")
    each(r'("[^"]+"|t\."[^"]+"|"j_\w+"\."[^"]+") = (%\(|ANY|t\.)', lambda m: f"{m.group(1)} <> {m.group(2)}", "等しい→等しくない")
    each(r"\n  AND [^\n]+", "", "条件を1つ外す")
    each(r"\(%\(\w+\)s::\w+(\[\])? IS NULL OR ", "(FALSE OR ", "省略時の扱いを壊す")
    each(r"starts_with\(([^,]+), ", lambda m: f"starts_with(lower({m.group(1)}), ", "前方一致で大小文字を無視")
    each(r"LEFT JOIN", "JOIN", "LEFT JOIN→JOIN（親の無い行が消える）")
    for ob in re.finditer(r"ORDER BY (.+)", src):
        body = ob.group(1)
        if src[max(0, ob.start() - 6):ob.start()] == "OVER (":  # RANK() OVER (ORDER BY ...) はかっこの中だけ
            depth = 0
            for j, ch in enumerate(body):
                depth += ch == "("
                depth -= ch == ")"
                if depth < 0:
                    body = body[:j]
                    break
        terms = _split_top(body)
        pos = ob.start(1)
        for i, t in enumerate(terms):
            s, e = pos, pos + len(t)
            flip = t.replace("ASC NULLS LAST", "@@").replace("DESC NULLS FIRST", "ASC NULLS LAST").replace("@@", "DESC NULLS FIRST")
            out.append((f"並び{i + 1}を逆に", src[:s] + flip + src[e:]))
            if _nullable_term(t, spec, domain):
                nt = t.replace("NULLS LAST", "NULLS @").replace("NULLS FIRST", "NULLS LAST").replace("NULLS @", "NULLS FIRST")
                out.append((f"並び{i + 1}の NULL の位置", src[:s] + nt + src[e:]))
            pos = e + 2
        if len(terms) > 1:
            out.append(("並びの最後の決め手を外す", src[: ob.start(1)] + ", ".join(terms[:-1]) + src[ob.start(1) + len(body):]))
    def _collate(m):
        # 英小文字・数字だけの選択肢（google / meta など）は、どの照合順序でも並びが同じなので変えても同じ
        ident = re.search(r'"([^"]+)"$', src[max(0, m.start() - 80):m.start()])  # COLLATE の直前の列名
        f = resolve(spec, domain, ident.group(1)) if ident else None
        if f and f.col.enum and all(re.fullmatch(r"[a-z0-9_]+", v) for v in f.col.enum):
            return None
        return ""

    each(r' COLLATE "C"', _collate, "文字コード順をやめる")
    each(r"SUM\(", lambda m: None if src[max(0, m.start() - 10):m.start()] == "CASE WHEN " else "MAX(", "合計→最大")
    each(r"MIN\(", "MAX(", "最小→最大")
    each(r"COUNT\(\*\)", "COUNT(*) + 1", "件数を1ずらす")
    each(r"COUNT\(DISTINCT ", "COUNT(", "種類数→件数")
    each(r"RANK\(\)", "ROW_NUMBER()", "順位（同点は同じ）→連番")
    each(r"factory_round_div\((.+?), (\d+)\) END", lambda m: f"factory_round_div({m.group(1)}, {int(m.group(2)) - 1}) END", "丸めの桁を変える")
    each(r"CASE WHEN (.+?) = 0 THEN NULL ELSE", lambda m: f"CASE WHEN {m.group(1)} = 0 THEN 0 ELSE", "分母0のときを0に")
    each(r"factory_round_div\(", "factory_round_div(1 + ", "分子を1ずらす")
    each(r"date_trunc\('month'", "date_trunc('week'", "月の区切り→週")
    each(r"date_trunc\('week'", "date_trunc('month'", "週の区切り→月")
    each(r"LIMIT %\(_limit\)s", "LIMIT %(_limit)s - 1", "取得件数を1減らす")
    each(r"OFFSET %\(_offset\)s", "OFFSET 0", "ページ送りを無視")
    if spec.kind != "get":  # get の LIMIT 1 は主キーで1件に決まるので変えても同じ
        each(r"\nLIMIT (\d+)\n", lambda m: f"\nLIMIT {int(m.group(1)) + 1}\n", "上位の件数を1増やす")
    each(r"THEN %\((\w+)\)s::(\w+) ELSE", lambda m: f"THEN NULL::{m.group(2)} ELSE", "更新で値を入れない")
    each(r'= "(\w+)" \+ 1', lambda m: f'= "{m.group(1)}"', "版を上げない")
    each(r"VALUES \((.*?), 1\)", lambda m: f"VALUES ({m.group(1)}, 0)", "版の初期値を変える")
    each(r"\nFOR UPDATE", "", "行のロックをやめる")
    seen, uniq = set(), []
    for label, m in out:
        if m != src and m not in seen:
            seen.add(m)
            uniq.append((label, m))
    return uniq


# この変異を含む設計書はゲートを通らない（並びに主キー / group_by の列が必須）ので、見逃しても穴にならない
GATE_GUARDED = {"並びの最後の決め手を外す"}
# 同時アクセスのテストでだけ分かる変異
CONCURRENCY_ONLY = ("行のロックをやめる",)


def run_mutation(spec, domain, db, mod, seeds, datasets, per, res: Result) -> None:
    src = open(mod.__file__, encoding="utf-8").read()
    ms = sql_mutants(src, spec, domain) + py_mutants(src)
    res.mutants += len(ms)
    for label, msrc in ms:
        try:
            m = variant(spec, msrc)
        except Exception:  # noqa: BLE001  壊れて読み込めない＝検出
            res.killed += 1
            continue
        client = client_for(m)
        killed = any(run_example(spec, domain, db, client, ex) for ex in spec.examples)
        if not killed:
            tr = Result(spec.name, spec.kind)
            run_typed(spec, domain, db, client, tr)
            killed = bool(tr.failures)
        if not killed and spec.kind != "sql":
            for seed in seeds:
                if run_diff(spec, domain, db, client, m, seed, datasets, per, stop_first=True)[1]:
                    killed = True
                    break
        if not killed and (spec.is_command or label.startswith(CONCURRENCY_ONLY)):
            tr = Result(spec.name, spec.kind)
            for _ in range(3):
                run_concurrency(spec, domain, db, m, tr)
                if tr.failures:
                    killed = True
                    break
        if killed:
            res.killed += 1
        elif label in GATE_GUARDED:
            res.guarded.append(label)
        else:
            res.survivors.append(label)


# ================= まとめ =================
def verify_spec(spec: Spec, domain: Domain, db: TestDB, seeds=(1,), datasets=100, per=5, mutation=True) -> Result:
    t0 = time.time()
    res = Result(api=spec.name, kind=spec.kind)
    run_computes(spec, domain, res)
    if res.failures:
        res.seconds = round(time.time() - t0, 1)
        return res
    mod = load_module(spec)
    client = client_for(mod)
    run_examples(spec, domain, db, client, res)
    run_typed(spec, domain, db, client, res)
    if spec.kind != "sql":
        for seed in seeds:
            n, f, first = run_diff(spec, domain, db, client, mod, seed, datasets, per)
            res.diff_cases += n
            res.diff_fail += f
            if f:
                res.failures.append(f"差分テスト（シード{seed}）: {f}/{n} 件で参照実装と違う。最初の例: {first}")
        run_concurrency(spec, domain, db, mod, res)
    if mutation and not res.failures:
        run_mutation(spec, domain, db, mod, seeds, max(20, datasets // 2), per, res)
    res.seconds = round(time.time() - t0, 1)
    return res


def report_md(results: list[Result]) -> str:
    lines = ["## 検収の結果", "",
             "| API | 種類 | 例 | 型テスト | 差分テスト | 同時アクセス | 変異テスト | 時間 | 判定 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        mut = (f"{r.killed}/{r.mutants} 検出" + (f"＋{len(r.guarded)} ゲートで防止" if r.guarded else "")) if r.mutants else "—"
        diff = f"{r.diff_cases - r.diff_fail}/{r.diff_cases}" if r.diff_cases else "—（逃げ道）"
        conc = "✅" if r.concurrency else "—"
        lines.append(f"| {r.api} | {r.kind} | {r.examples[0]}/{r.examples[1]} | {r.typed[0]}/{r.typed[1]} | {diff} | {conc} | {mut} | {r.seconds}s | {'✅' if r.ok else '❌'} |")
    details = []
    for r in results:
        sub = [f"- 同時アクセス: {c}" for c in r.concurrency] + [f"- 計算関数: {c}" for c in r.computes]
        sub += [f"- ❌ {f}" for f in r.failures]
        hint = "（逃げ道なので警告。例を足すと検出できる）" if r.kind == "sql" else "（テストが足りない）"
        sub += [f"- ⚠️ 見逃した変異{hint}: {s}" for s in r.survivors]
        if sub:
            details += ["", f"### {r.api}"] + sub
    return "\n".join(lines + details) + "\n"
