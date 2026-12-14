"""DB への接続。接続プールを使い、参照は読み取り専用のトランザクション、登録・更新・削除は1つのトランザクションで行う。"""
from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import observe
from .apierr import ApiError

_DEFAULT = "postgresql://app@localhost:55432/factory"
_pools: dict[str, ConnectionPool] = {}
_lock = threading.Lock()


def url() -> str:
    return os.environ.get("DATABASE_URL", _DEFAULT)


def timeout_ms() -> int:
    return int(os.environ.get("DB_STATEMENT_TIMEOUT_MS", "5000"))


def pool() -> ConnectionPool:
    u = url()
    with _lock:
        p = _pools.get(u)
        if p is None:
            p = ConnectionPool(
                u,
                min_size=int(os.environ.get("DB_POOL_MIN", "1")),
                max_size=int(os.environ.get("DB_POOL_MAX", "10")),
                kwargs={"row_factory": dict_row, "autocommit": False},
                timeout=float(os.environ.get("DB_POOL_TIMEOUT_S", "5")),
                open=True,
            )
            _pools[u] = p
        return p


def close_all() -> None:
    with _lock:
        for p in _pools.values():
            p.close()
        _pools.clear()


def _map_db_error(e: Exception) -> ApiError:
    if isinstance(e, errors.QueryCanceled):
        return ApiError(503, "TIMEOUT", "時間内に終わりませんでした")
    if isinstance(e, errors.UniqueViolation):
        return ApiError(409, "DUPLICATE", "同じ値のデータが既にあります", extra=getattr(e.diag, "constraint_name", None))
    if isinstance(e, (errors.NumericValueOutOfRange,)):
        return ApiError(422, "OUT_OF_RANGE", "値が大きすぎます")
    if isinstance(e, (errors.NotNullViolation, errors.CheckViolation, psycopg.DataError)):
        return ApiError(422, "INVALID_VALUE", "保存できない値です")
    if isinstance(e, psycopg.OperationalError):
        return ApiError(503, "DB_UNAVAILABLE", "データベースにつながりません")
    raise e


def fetch_all(sql: str, params: dict[str, Any], api: str = "") -> list[dict[str, Any]]:
    t0 = time.perf_counter()
    try:
        with pool().connection() as conn:
            conn.read_only = True
            with conn.transaction(), conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {timeout_ms()}")
                cur.execute(sql, params)
                rows = cur.fetchall()
    except (psycopg.Error, TimeoutError) as e:
        if isinstance(e, TimeoutError):
            raise ApiError(503, "DB_BUSY", "接続が混み合っています") from e
        raise _map_db_error(e) from e
    finally:
        observe.db_span(api, time.perf_counter() - t0)
    observe.db_rows(api, len(rows))
    return rows


@contextmanager
def transaction(api: str = "") -> Iterator[psycopg.Cursor]:
    t0 = time.perf_counter()
    try:
        with pool().connection() as conn:
            conn.read_only = False
            with conn.transaction(), conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {timeout_ms()}")
                yield cur
    except (psycopg.Error, TimeoutError) as e:
        if isinstance(e, TimeoutError):
            raise ApiError(503, "DB_BUSY", "接続が混み合っています") from e
        raise _map_db_error(e) from e
    finally:
        observe.db_span(api, time.perf_counter() - t0)


def execute_one(cur: psycopg.Cursor, sql: str, params: dict[str, Any]) -> dict[str, Any]:
    cur.execute(sql, params)
    return cur.fetchone()  # type: ignore[return-value]
