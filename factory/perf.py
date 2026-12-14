"""性能の確認: 大量のデータを入れ、参照系 API を並行に呼んで p50 / p95 / p99 を測る。
あわせて SQL の実行計画（EXPLAIN）を見て、大きな表を全部読んでいないか（Seq Scan）を確かめる。
目標は perf.yaml（API 名ごと、または default）。検収では分からない「データが増えたときの遅さ」を見る。
"""
from __future__ import annotations

import datetime
import decimal
import json
import os
import random
import statistics
import threading
import time
from pathlib import Path

import psycopg
import yaml

from . import datagen
from .generate import snake
from .model import ROOT, load_domain, load_specs
from .sqlbuild import q
from .verify import TestDB, client_for, load_module


def _bulk(db: TestDB, rows: int) -> None:
    """ad_daily_stats に rows 行、clients に 2,000 行を入れる（COPY で速く）。"""
    rng = random.Random(7)
    medias = ["google", "yahoo", "meta", "line", "tiktok"]
    with db.conn.cursor() as cur:
        cur.execute("TRUNCATE " + ", ".join(q(t) for t in db.domain.tables))
        with cur.copy('COPY "clients" ("id","client_code","client_name","industry","is_active","version") FROM STDIN') as cp:
            for i in range(1, 2001):
                cp.write_row((i, f"C{i:05d}", f"クライアント{i}", rng.choice(["小売", "金融", None]), rng.random() < 0.9, 1))
        start = datetime.date(2025, 1, 1)
        with cur.copy('COPY "ad_daily_stats" ("id","client_id","stat_date","media","campaign_name","impressions","clicks","cost","conversions","revenue","is_deleted") FROM STDIN') as cp:
            for i in range(1, rows + 1):
                imp = rng.randint(0, 50000)
                clk = rng.randint(0, max(1, imp // 20))
                cp.write_row((i, rng.randint(1, 2000), start + datetime.timedelta(days=rng.randint(0, 700)), rng.choice(medias),
                              f"キャンペーン{rng.randint(1, 50)}", imp, clk, decimal.Decimal(rng.randint(0, 10**7)) / 100,
                              rng.randint(0, 50), None if rng.random() < 0.3 else decimal.Decimal(rng.randint(0, 10**8)) / 100,
                              rng.random() < 0.02))
        cur.execute("ANALYZE")
        db.sync_sequences()


def _pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def perf(rows: int = 200000, requests: int = 300, concurrency: int = 8, url: str | None = None) -> int:
    domain = load_domain()
    specs = [s for s in load_specs() if s.kind in ("list", "get", "aggregate")]
    goals = yaml.safe_load((ROOT / "perf.yaml").read_text(encoding="utf-8")) if (ROOT / "perf.yaml").exists() else {}
    default = goals.get("default", {"p95_ms": 200, "p99_ms": 500})
    db = TestDB(domain, load_specs())
    t0 = time.time()
    _bulk(db, rows)
    print(f"データ: ad_daily_stats {rows:,} 行・clients 2,000 行（{time.time() - t0:.1f}s）")
    os.environ["DB_POOL_MAX"] = str(max(concurrency, 4))
    rng = random.Random(3)
    fails = 0
    lines = ["## 性能", "", f"ad_daily_stats {rows:,} 行・並行 {concurrency}・各 {requests} 回", "",
             "| API | p50 | p95 | p99 | 目標 p95/p99 | エラー | 実行計画 | 判定 |", "|---|---|---|---|---|---|---|---|"]
    for spec in specs:
        mod = load_module(spec)
        bodies = []
        for _ in range(requests):
            b = datagen.request(rng, spec, domain)
            for n, p in spec.params.items():  # 大量データに合う値にする
                if p.column == "client_id" or (p.column == "id" and spec.source == "clients"):
                    b[n] = rng.randint(1, 2000)
                if p.column == "stat_date":
                    b[n] = datetime.date(2025, 6, 1) if p.filter in ("gte", "gt") else datetime.date(2025, 8, 31)
            bodies.append(datagen.to_json(b))
        # 実行計画
        typed = mod.Request.model_validate(bodies[0]).model_dump()
        typed.update({"_limit": typed.get("page_size", 1) + 1, "_offset": 0})
        with psycopg.connect(db.url) as c:
            plan = "\n".join(r[0] for r in c.execute("EXPLAIN " + mod.SQL, typed).fetchall())
        with psycopg.connect(db.url) as c:
            n_src = c.execute(f"SELECT count(*) FROM {q(spec.source)}").fetchone()[0]
        seq = f"Seq Scan on {spec.source}" in plan and n_src > 10000  # 小さな表は全部読む方が速いので問わない
        # 並行に呼ぶ
        lat: list[float] = []
        errs = 0
        lock = threading.Lock()

        def worker(chunk):
            nonlocal errs
            if url:
                import httpx

                cl = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {os.environ.get('PERF_TOKEN', '')}"})
            else:
                cl = client_for(mod)
            for b in chunk:
                s = time.perf_counter()
                r = cl.post(f"/rpc/{spec.name}", json=b)
                d = (time.perf_counter() - s) * 1000
                with lock:
                    lat.append(d)
                    if r.status_code >= 500 or r.status_code == 422:
                        errs += 1

        ts = [threading.Thread(target=worker, args=(bodies[i::concurrency],)) for i in range(concurrency)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        g = {**default, **goals.get(spec.name, {})}
        p50, p95, p99 = statistics.median(lat), _pct(lat, 95), _pct(lat, 99)
        ok = p95 <= g["p95_ms"] and p99 <= g["p99_ms"] and errs == 0 and not (seq and g.get("no_seq_scan", True))
        fails += 0 if ok else 1
        lines.append(f"| {spec.name} | {p50:.1f}ms | {p95:.1f}ms | {p99:.1f}ms | {g['p95_ms']}/{g['p99_ms']}ms | {errs} | "
                     f"{'全件読み（Seq Scan）' if seq else '索引'} | {'✅' if ok else '❌'} |")
        print(lines[-1], flush=True)
    db.close()
    from app.runtime import db as rdb

    rdb.close_all()
    out = ROOT / ".factory"
    out.mkdir(exist_ok=True)
    (out / "perf-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if fails else 0
