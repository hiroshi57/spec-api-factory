"""冪等な登録（Idempotency-Key）。同じキー＋同じ内容なら、前と同じ結果を返す（二重登録しない）。"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from psycopg.types.json import Json

from .apierr import ApiError

CLAIM = 'INSERT INTO "_idempotency" ("key", "api", "request_hash") VALUES (%s, %s, %s) ON CONFLICT ("key") DO NOTHING RETURNING "key"'
GET = 'SELECT "api", "request_hash", "status", "body" FROM "_idempotency" WHERE "key" = %s'
SAVE = 'UPDATE "_idempotency" SET "status" = %s, "body" = %s WHERE "key" = %s'


def _hash(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def claim(cur, key: str, api: str, body: dict[str, Any]) -> Optional[tuple[int, Any]]:
    """初めてのキーなら None（このまま処理する）。使い済みなら (status, body)。
    同じキーの同時リクエストは、先の方が終わるまで INSERT が待つ（一意索引の働き）。"""
    h = _hash(body)
    cur.execute(CLAIM, (key, api, h))
    if cur.fetchone() is not None:
        return None
    cur.execute(GET, (key,))
    row = cur.fetchone()
    if row["api"] != api or row["request_hash"] != h:
        raise ApiError(422, "IDEMPOTENCY_KEY_REUSED", "同じ Idempotency-Key が別の内容で使われています")
    return row["status"], row["body"]


def save(cur, key: str, status: int, body: Any) -> None:
    cur.execute(SAVE, (status, Json(body), key))
