"""API サーバー本体。生成された API を全部つなぎ、エラーの形・ログ・メトリクス・健康確認をそろえる。
起動: uvicorn --factory app.main:create_app
"""
from __future__ import annotations

import logging
import os
import time
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.runtime import auth, db, observe
from app.runtime.apierr import ApiError

VERSION = os.environ.get("APP_VERSION", "dev")
MAX_BODY = int(os.environ.get("MAX_BODY_BYTES", "65536"))


def build_app(routers, *, title: str = "Spec API Factory") -> FastAPI:
    app = FastAPI(title=title, version=VERSION)
    for r in routers:
        app.include_router(r)

    @app.middleware("http")
    async def around(request: Request, call_next):
        rid = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        tok = observe.request_id.set(rid)
        t0 = time.perf_counter()
        api = request.url.path.removeprefix("/rpc/") if request.url.path.startswith("/rpc/") else ""
        try:
            if int(request.headers.get("content-length") or 0) > MAX_BODY:
                resp: Response = JSONResponse(ApiError(413, "TOO_LARGE", "本文が大きすぎます").body(rid), status_code=413)
            else:
                resp = await call_next(request)
        except Exception:  # noqa: BLE001
            observe.log(logging.ERROR, "unhandled", api=api, path=request.url.path, exc_info=True)
            resp = JSONResponse(ApiError(500, "INTERNAL", "内部エラー").body(rid), status_code=500)
        dt = time.perf_counter() - t0
        resp.headers["X-Request-Id"] = rid
        if api:
            observe.REQS.labels(api, str(resp.status_code)).inc()
            observe.LAT.labels(api).observe(dt)
            observe.log(logging.INFO, "request", api=api, status=resp.status_code, ms=round(dt * 1000, 1),
                        httpRequest={"requestMethod": request.method, "requestUrl": request.url.path,
                                     "status": resp.status_code, "latency": f"{dt:.4f}s"})
        observe.request_id.reset(tok)
        return resp

    @app.exception_handler(ApiError)
    async def api_error(_req: Request, e: ApiError):
        return JSONResponse(e.body(observe.request_id.get()), status_code=e.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_req: Request, e: RequestValidationError):
        fields = [{"field": ".".join(str(x) for x in err["loc"][1:]), "reason": err["type"], "message": err["msg"]}
                  for err in e.errors()]
        return JSONResponse(ApiError(422, "VALIDATION", "入力に誤りがあります", extra=fields).body(observe.request_id.get()),
                            status_code=422)

    @app.get("/healthz", include_in_schema=False)
    def healthz(response: Response) -> dict[str, str]:
        response.headers["X-App-Version"] = VERSION
        return {"status": "ok", "version": VERSION}

    @app.get("/readyz", include_in_schema=False)
    def readyz(response: Response):
        try:
            db.fetch_all("SELECT 1 AS ok", {}, "_readyz")
        except ApiError as e:
            return JSONResponse(e.body(), status_code=503)
        response.headers["X-App-Version"] = VERSION
        return {"status": "ready"}

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


def create_app() -> FastAPI:
    from app.generated import routers

    auth.mode()  # 未指定なら起動しない
    observe.setup_logging()
    app = build_app(routers())
    observe.setup_tracing(app)
    return app
