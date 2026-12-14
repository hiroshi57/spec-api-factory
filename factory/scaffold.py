"""設計書のひな形を作る（python -m factory new <種類> <API名> --source <表>）。"""
from __future__ import annotations

from pathlib import Path

from .model import ROOT, load_domain

HEAD = """name: {name}
summary: TODO 1行で、何を返す（する）API か
background: TODO 誰が・どの画面や業務で使うか。期間の端・削除済みの扱いなど、決まりごとも書く
owner: TODO 担当チーム
kind: {kind}
source: {source}
"""

BODY = {
    "list": """
params:
  # 名前: {{type: int|decimal|text|date|bool, required: true|false, filter: eq|in|gte|lte|gt|lt|prefix, column: 列}}
  TODO: {{type: int, required: true, filter: eq, column: {pk}}}

# fixed:              # いつも付ける条件
#   - {{column: is_deleted, op: eq, value: false}}
# lookup:             # 多対一の関連テーブルから付け足す
#   client_name: {{via: client_id, column: client_name}}

output: [{cols}]

order:
  - {{field: {pk}, dir: asc}}   # 最後は主キー（ページ送りで行が飛ばないように）

paging: {{default: 50, max: 500}}
""",
    "get": """
params:
  {pk}: {{type: int, required: true, filter: eq, column: {pk}}}

output: [{cols}]
""",
    "aggregate": """
params:
  TODO: {{type: date, required: true, filter: gte, column: TODO}}

group_by: [TODO]
measures:
  # 名前: {{fn: sum|count|min|max|count_distinct, column: 列}}
  rows: {{fn: count}}
# derived:            # 率（分母0なら null）
#   ctr: {{ratio: [clicks, impressions], scale: 4}}
# rank: {{name: rank, by: [{{field: cost, dir: desc}}]}}
# limit: 10
order:
  - {{field: TODO, dir: asc}}   # group_by の列はすべて入れる
""",
    "create": """
# idempotent: true    # Idempotency-Key で二重登録を防ぐ
# lock: version       # 版の列（1 から始まる）
params:
  # NULL にできない列は required: true
  TODO: {{type: text, required: true, column: TODO}}
output: [{cols}]
""",
    "update": """
lock: TODO            # 版の列。無ければこの行を消す（同時更新は後勝ちになる）
params:
  {pk}: {{type: int, required: true, column: {pk}}}
  version: {{type: int, required: true, column: version, description: 読んだときの版}}
  TODO: {{type: text, required: false, column: TODO}}   # 送らなければそのまま
output: [{cols}]
""",
    "delete": """
lock: TODO
params:
  {pk}: {{type: int, required: true, column: {pk}}}
  version: {{type: int, required: true, column: version}}
""",
}

EXAMPLES = """
examples:
  - name: TODO 普通のとき
    data:
      {source}:
        - {{TODO: 1}}
    input: {{}}
    expect_status: {status}
    expect: TODO
  - name: TODO 0件・見つからない・分母0 など、端のとき
    data: {{}}
    input: {{}}
    expect: TODO
"""


def new_spec(kind: str, name: str, source: str, area: str) -> Path:
    domain = load_domain()
    if source not in domain.tables:
        raise SystemExit(f"表 {source} はドメインにありません（{', '.join(domain.tables)}）")
    t = domain.tables[source]
    p = ROOT / "design" / area / f"{name}.yaml"
    if p.exists():
        raise SystemExit(f"{p} は既にあります")
    p.parent.mkdir(parents=True, exist_ok=True)
    text = HEAD.format(name=name, kind=kind, source=source) + BODY[kind].format(pk=t.primary_key[0], cols=", ".join(t.columns)) \
        + EXAMPLES.format(source=source, status=201 if kind == "create" else 200)
    p.write_text(text, encoding="utf-8")
    return p
