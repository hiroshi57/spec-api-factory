"""認証。AUTH_MODE を必ず指定する（書き忘れたら起動しない）。
- token: Bearer トークン。サーバーは SHA-256 だけを持つ（AUTH_TOKEN_SHA256 にカンマ区切りで複数可＝入れ替え用）
- none : 認証は基盤に任せる（Cloud Run の IAM で非公開にする場合）
"""
from __future__ import annotations

import hashlib
import hmac
import os

from fastapi import Header, HTTPException


def mode() -> str:
    m = os.environ.get("AUTH_MODE", "")
    if m not in ("token", "none"):
        raise RuntimeError("AUTH_MODE に token か none を指定してください")
    return m


def require(authorization: str | None = Header(default=None)) -> None:
    if mode() == "none":
        return
    hashes = [h.strip() for h in os.environ.get("AUTH_TOKEN_SHA256", "").split(",") if h.strip()]
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    got = hashlib.sha256(authorization[7:].encode()).hexdigest()
    if not any(hmac.compare_digest(got, h) for h in hashes):
        raise HTTPException(status_code=401, detail="invalid token")
