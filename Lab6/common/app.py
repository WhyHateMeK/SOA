"""Фабрика FastAPI-застосунку: реєстрація в etcd, підключення до БД і брокера, /health."""
import asyncio
from contextlib import asynccontextmanager
from typing import Awaitable, Callable

import asyncpg
from fastapi import FastAPI, Header, HTTPException, Request

from . import config
from .bus import Bus
from .inbox import INBOX_SQL
from .outbox import OUTBOX_SQL, Dispatcher
from .log import get_logger
from .observability import instrument, outbox_lag_loop
from .registry import Registration

log = get_logger()

class Ctx:
    db: asyncpg.Pool | None = None
    bus: Bus | None = None
    reg: Registration | None = None
    dispatcher: Dispatcher | None = None
    extra_health: Callable[[], dict] | None = None
    lag_task: asyncio.Task | None = None

ctx = Ctx()

async def _connect_db(schema_sql: str) -> asyncpg.Pool:
    for attempt in range(40):
        try:
            pool = await asyncpg.create_pool(config.DB_DSN, min_size=1, max_size=5)
            async with pool.acquire() as c:
                await c.execute("SELECT pg_advisory_lock(42)")
                try:
                    await c.execute(schema_sql)
                finally:
                    await c.execute("SELECT pg_advisory_unlock(42)")
            return pool
        except Exception as e:
            log.warning("database not ready (%s), retry %s", e.__class__.__name__, attempt + 1)
            await asyncio.sleep(2)
    raise RuntimeError("database unavailable")

def create_app(schema_sql: str = "", on_start: Callable[[], Awaitable[None]] | None = None,
               use_bus: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if config.DB_DSN:
            ctx.db = await _connect_db(schema_sql + OUTBOX_SQL + INBOX_SQL)
        if use_bus:
            ctx.bus = Bus()
            await ctx.bus.connect()
            if ctx.db:
                ctx.dispatcher = Dispatcher(ctx.db, ctx.bus)
                ctx.dispatcher.start()
                ctx.lag_task = asyncio.create_task(outbox_lag_loop(ctx.db))
        if on_start:
            await on_start()
        ctx.reg = Registration()
        await ctx.reg.start()
        yield
        await ctx.reg.stop()
        if ctx.lag_task:
            ctx.lag_task.cancel()
        if ctx.dispatcher:
            await ctx.dispatcher.stop()
        if ctx.bus:
            await ctx.bus.close()
        if ctx.db:
            await ctx.db.close()

    app = FastAPI(title=config.SERVICE_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def instance_header(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Instance"] = config.INSTANCE_ID
        return resp

    instrument(app)

    @app.get("/health")
    async def health():
        body = {"status": "ok", "service": config.SERVICE_NAME, "instance": config.INSTANCE_ID}
        if ctx.extra_health:
            body.update(ctx.extra_health())
        return body

    return app

def user_id(x_user_id: str | None = Header(default=None)) -> int:
    """Ідентифікатор користувача, який gateway додає після перевірки JWT (ForwardAuth)."""
    if not x_user_id:
        raise HTTPException(401, "missing X-User-Id (request must go through the gateway)")
    return int(x_user_id)
