"""観測: 1行JSONのログ・Prometheus のメトリクス・（入っていれば）OpenTelemetry のトレース。
- ログ: リクエストごとに request_id・API名・状態・時間（Cloud Logging がそのまま読める形）
- メトリクス: /metrics（リクエスト数・時間の分布・DB の時間・返した行数）
- トレース: OTEL_EXPORTER_OTLP_ENDPOINT があり、opentelemetry が入っていれば送る（Cloud Trace / Jaeger）
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
import time
from typing import Any

from prometheus_client import Counter, Histogram

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")

REQS = Counter("api_requests_total", "リクエスト数", ["api", "status"])
LAT = Histogram("api_request_seconds", "リクエストの時間", ["api"],
                buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5))
DB = Histogram("api_db_seconds", "DB の時間", ["api"], buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 5))
ROWS = Histogram("api_db_rows", "DB から返った行数", ["api"], buckets=(0, 1, 10, 100, 1000, 10000))

_log = logging.getLogger("api")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        d: dict[str, Any] = {
            "severity": record.levelname,
            "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "message": record.getMessage(),
            "request_id": request_id.get(),
        }
        d.update(getattr(record, "fields", {}))
        if record.exc_info:
            d["exception"] = self.formatException(record.exc_info)
        return json.dumps(d, ensure_ascii=False, default=str)


def setup_logging() -> None:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    _log.handlers[:] = [h]
    _log.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
    _log.propagate = False


def log(level: int, msg: str, **fields: Any) -> None:
    _log.log(level, msg, extra={"fields": fields})


def db_span(api: str, seconds: float) -> None:
    DB.labels(api or "-").observe(seconds)


def db_rows(api: str, n: int) -> None:
    ROWS.labels(api or "-").observe(n)


def setup_tracing(app) -> bool:
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        log(logging.WARNING, "opentelemetry が入っていないのでトレースは送りません（requirements-otel.txt）")
        return False
    tp = TracerProvider(resource=Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME", "spec-api")}))
    tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tp)
    FastAPIInstrumentor.instrument_app(app)
    PsycopgInstrumentor().instrument(enable_commenter=True)
    return True
