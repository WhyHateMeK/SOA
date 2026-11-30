"""Спостережуваність: метрики Prometheus, трасування OpenTelemetry, JSON-логи з trace_id.

Усе підключається одним викликом instrument(app) у фабриці create_app, тому всі сервіси
інструментовані однаково.
"""
import asyncio
import os
import random
import time

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from . import config
from .log import get_logger

log = get_logger()
OTLP_ENDPOINT = os.getenv("OTLP_ENDPOINT", "http://jaeger:4318/v1/traces")
SKIP_PATHS = {"/metrics", "/health"}

REQUESTS = Counter("http_requests_total", "HTTP-запити", ["method", "handler", "status"])
DURATION = Histogram("http_request_duration_seconds", "Тривалість HTTP-запитів", ["method", "handler"],
                     buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10))
OUTBOX_LAG = Gauge("outbox_lag_seconds", "Вік найстарішої ще не відправленої події в outbox")
OUTBOX_PENDING = Gauge("outbox_pending_events", "Кількість подій в outbox, які ще не відправлено")

# штучні затримка й помилки для демонстрації алертів; керуються PUT <prefix>/_fault
fault = {"delay_ms": 0, "error_pct": 0}


def setup_tracing(app):
    provider = TracerProvider(resource=Resource.create({
        "service.name": config.SERVICE_NAME, "service.instance.id": config.INSTANCE_ID}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=OTLP_ENDPOINT)))
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,metrics")
    HTTPXClientInstrumentor().instrument()
    AsyncPGInstrumentor().instrument()


def instrument(app):

    @app.middleware("http")
    async def measure(request: Request, call_next):
        if request.url.path in SKIP_PATHS:
            return await call_next(request)
        started = time.perf_counter()
        status = 500
        try:
            if fault["delay_ms"]:
                await asyncio.sleep(fault["delay_ms"] / 1000)
            if fault["error_pct"] and random.random() * 100 < fault["error_pct"] and "_fault" not in request.url.path:
                response = JSONResponse({"detail": "injected failure"}, status_code=500)
            else:
                response = await call_next(request)
            status = response.status_code
            span = trace.get_current_span().get_span_context()
            if span.is_valid:
                response.headers["X-Trace-Id"] = format(span.trace_id, "032x")
            return response
        finally:
            elapsed = time.perf_counter() - started
            log.info("%s %s -> %s за %.0f мс", request.method, request.url.path, status, elapsed * 1000)
            route = request.scope.get("route")
            handler = getattr(route, "path", request.url.path)
            REQUESTS.labels(request.method, handler, str(status)).inc()
            DURATION.labels(request.method, handler).observe(elapsed)

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    if config.ROUTE_PREFIX:
        @app.put(f"{config.ROUTE_PREFIX}/_fault", include_in_schema=False)
        async def set_fault(delay_ms: int = 0, error_pct: int = 0):
            fault.update(delay_ms=max(0, delay_ms), error_pct=max(0, min(100, error_pct)))
            return fault

    setup_tracing(app)  # останнім: OTel-middleware має бути зовнішнім, щоб у measure був активний span


async def outbox_lag_loop(db):
    while True:
        try:
            age, pending = await db.fetchrow(
                "SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(created_at)), 0), count(*) "
                "FROM outbox WHERE status <> 'sent'")
            OUTBOX_LAG.set(float(age))
            OUTBOX_PENDING.set(pending)
        except Exception:
            pass
        await asyncio.sleep(5)
