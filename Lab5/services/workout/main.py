"""Workout Service — core-контекст Workout Tracking.

Агрегат WorkoutSession (корінь) + ActiveInterval + ExerciseEntry.
Синхронно викликає Catalog Service (через etcd discovery + round-robin + circuit breaker).
ЛР3: усі події — через Transactional Outbox; завершення тренування — SAGA (див. saga.py).
"""
import asyncio
import os
from datetime import datetime, timedelta, timezone

import redis.asyncio as aioredis
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from common import config
from common.app import create_app, ctx, user_id
from common.discovery import CircuitOpen, ServiceClient, ServiceUnavailable
from common.bus import SAGA_DLX
from common.outbox import outbox_add
import saga

MIN_WORKOUT_SEC = int(os.getenv("MIN_WORKOUT_SEC", "60"))
MAX_WORKOUT_SEC = 12 * 3600

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id SERIAL PRIMARY KEY,
    user_id INT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('Active','Paused','Pending','Completed','Cancelled')),
    source TEXT NOT NULL CHECK (source IN ('Timer','Manual')),
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ,
    active_sec INT NOT NULL DEFAULT 0 CHECK (active_sec >= 0)
);
CREATE TABLE IF NOT EXISTS intervals (
    id SERIAL PRIMARY KEY,
    session_id INT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS entries (
    id SERIAL PRIMARY KEY,
    session_id INT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    exercise_id INT NOT NULL,
    exercise_name TEXT NOT NULL,
    category_code TEXT NOT NULL,
    category_name TEXT NOT NULL,
    duration_sec INT CHECK (duration_sec IS NULL OR duration_sec > 0)
);
"""

redis = aioredis.from_url(config.REDIS_URL, decode_responses=True)
catalog = ServiceClient("catalog-service")
ctx.extra_health = lambda: {"catalog_breaker": catalog.breaker.snapshot()}

async def start_consumers():
    await ctx.bus.subscribe("workout.saga.q", ["analytics.workout-recorded"],
                            lambda t, e: saga.on_confirmation(t, e, completed_payload, redis))
    await ctx.bus.subscribe("workout.saga-dlq.q", ["workout.completion-failed"], saga.on_dead_letter, exchange=SAGA_DLX)
    asyncio.create_task(saga.timeout_watcher())

app = create_app(SCHEMA + saga.SAGA_SQL, on_start=start_consumers)

def now() -> datetime:
    return datetime.now(timezone.utc)

async def fetch_exercise(exercise_id: int) -> dict:
    """Синхронний виклик Catalog Service (Open Host Service)."""
    try:
        r = await catalog.request("GET", f"/api/catalog/exercises/{exercise_id}")
    except (CircuitOpen, ServiceUnavailable) as e:
        raise HTTPException(503, f"catalog unavailable: {e}")
    if r.status_code == 404:
        raise HTTPException(404, "exercise not found in catalog")
    return r.json()

async def load(session_id: int, uid: int):
    s = await ctx.db.fetchrow("SELECT * FROM sessions WHERE id=$1 AND user_id=$2", session_id, uid)
    if not s:
        raise HTTPException(404, "workout not found")
    return s

async def active_seconds(conn, session_id: int) -> int:
    return int(await conn.fetchval(
        "SELECT COALESCE(SUM(EXTRACT(EPOCH FROM COALESCE(ended_at, now()) - started_at)),0) "
        "FROM intervals WHERE session_id=$1", session_id))

async def view(session_id: int) -> dict:
    s = dict(await ctx.db.fetchrow("SELECT * FROM sessions WHERE id=$1", session_id))
    if s["status"] in ("Active", "Paused"):
        s["active_sec"] = await active_seconds(ctx.db, session_id)
    s["exercises"] = [dict(r) for r in await ctx.db.fetch(
        "SELECT exercise_id, exercise_name, category_name, duration_sec FROM entries WHERE session_id=$1 ORDER BY id", session_id)]
    last = await ctx.db.fetchrow("SELECT saga_id, state, reason FROM sagas WHERE session_id=$1 ORDER BY created_at DESC LIMIT 1", session_id)
    s["saga"] = dict(last) if last else None
    s["instance"] = config.INSTANCE_ID
    return s

async def overlaps(conn, uid: int, start: datetime, end: datetime, exclude: int | None = None) -> bool:
    return bool(await conn.fetchval(
        "SELECT 1 FROM sessions WHERE user_id=$1 AND status IN ('Active','Paused','Pending','Completed') AND id <> $4 "
        "AND tstzrange(started_at, COALESCE(ended_at, now())) && tstzrange($2, $3)",
        uid, start, end, exclude or 0))

def by_category(entries: list[dict], active_sec: int) -> list[dict]:
    """Розподіл активного часу за категоріями. Час, не закріплений за вправами з явною
    тривалістю, зараховується до категорії основної (першої) вправи, або «Інше»."""
    totals: dict[str, dict] = {}
    explicit = 0
    for e in entries:
        if e["duration_sec"]:
            explicit += e["duration_sec"]
            t = totals.setdefault(e["category_code"], {"category": e["category_code"], "name": e["category_name"], "sec": 0})
            t["sec"] += e["duration_sec"]
    rest = active_sec - explicit
    if rest > 0:
        main = entries[0] if entries else {"category_code": "other", "category_name": "Інше"}
        t = totals.setdefault(main["category_code"], {"category": main["category_code"], "name": main["category_name"], "sec": 0})
        t["sec"] += rest
    return list(totals.values())

async def completed_payload(conn, session_id: int) -> dict:
    s = await conn.fetchrow("SELECT * FROM sessions WHERE id=$1", session_id)
    entries = [dict(r) for r in await conn.fetch("SELECT * FROM entries WHERE session_id=$1 ORDER BY id", session_id)]
    return {"session_id": s["id"], "user_id": s["user_id"], "source": s["source"],
            "started_at": s["started_at"].isoformat(), "ended_at": s["ended_at"].isoformat(),
            "active_sec": s["active_sec"], "by_category": by_category(entries, s["active_sec"])}

@app.post("/api/workouts/start", status_code=201)
async def start(uid: int = Depends(user_id)):
    if not await redis.set(f"active:{uid}", "starting", nx=True):
        raise HTTPException(409, "active session already exists")
    try:
        async with ctx.db.acquire() as c, c.transaction():
            sid = await c.fetchval("INSERT INTO sessions(user_id,status,source,started_at) VALUES($1,'Active','Timer',now()) RETURNING id", uid)
            await c.execute("INSERT INTO intervals(session_id, started_at) VALUES($1, now())", sid)
            await outbox_add(c, "workout.started", {"session_id": sid, "user_id": uid})
    except Exception:
        await redis.delete(f"active:{uid}")
        raise
    await redis.set(f"active:{uid}", sid)
    return await view(sid)

@app.get("/api/workouts/current")
async def current(uid: int = Depends(user_id)):
    sid = await redis.get(f"active:{uid}")
    if not sid or sid == "starting":
        raise HTTPException(404, "no active session")
    return await view(int(sid))

class ExerciseIn(BaseModel):
    exercise_id: int
    duration_sec: int | None = Field(default=None, gt=0)

@app.post("/api/workouts/{session_id}/exercises")
async def add_exercise(session_id: int, body: ExerciseIn, uid: int = Depends(user_id)):
    s = await load(session_id, uid)
    if s["status"] not in ("Active", "Paused"):
        raise HTTPException(409, "exercises can be added only to a running workout")
    ex = await fetch_exercise(body.exercise_id)
    async with ctx.db.acquire() as c, c.transaction():
        if body.duration_sec:
            used = await c.fetchval("SELECT COALESCE(SUM(duration_sec),0) FROM entries WHERE session_id=$1", session_id)
            if used + body.duration_sec > await active_seconds(c, session_id):
                raise HTTPException(409, "sum of exercise durations exceeds active duration")
        await c.execute(
            "INSERT INTO entries(session_id, exercise_id, exercise_name, category_code, category_name, duration_sec) "
            "VALUES($1,$2,$3,$4,$5,$6)", session_id, ex["id"], ex["name"], ex["category_code"], ex["category_name"], body.duration_sec)
    result = await view(session_id)
    result["catalog_instance"] = ex["instance"]
    return result

async def transition(session_id: int, uid: int, allowed: tuple, new_status: str) -> str | None:
    async with ctx.db.acquire() as c, c.transaction():
        s = await c.fetchrow("SELECT * FROM sessions WHERE id=$1 AND user_id=$2 FOR UPDATE", session_id, uid)
        if not s:
            raise HTTPException(404, "workout not found")
        if s["status"] not in allowed:
            raise HTTPException(409, f"cannot {new_status.lower()} workout in status {s['status']}")
        if s["status"] == "Active":
            await c.execute("UPDATE intervals SET ended_at=now() WHERE session_id=$1 AND ended_at IS NULL", session_id)
        if new_status == "Active":
            await c.execute("INSERT INTO intervals(session_id, started_at) VALUES($1, now())", session_id)
        if new_status == "Pending":
            active = await active_seconds(c, session_id)
            if not MIN_WORKOUT_SEC <= active <= MAX_WORKOUT_SEC:
                raise HTTPException(409, f"workout duration must be between {MIN_WORKOUT_SEC}s and 12h (now {active}s)")
            await c.execute("UPDATE sessions SET status='Pending', ended_at=now(), active_sec=$2 WHERE id=$1", session_id, active)
            return await saga.start_saga(c, session_id, uid, await completed_payload(c, session_id))
        await c.execute("UPDATE sessions SET status=$2 WHERE id=$1", session_id, new_status)
        return None

@app.post("/api/workouts/{session_id}/pause")
async def pause(session_id: int, uid: int = Depends(user_id)):
    await transition(session_id, uid, ("Active",), "Paused")
    return await view(session_id)

@app.post("/api/workouts/{session_id}/resume")
async def resume(session_id: int, uid: int = Depends(user_id)):
    await transition(session_id, uid, ("Paused",), "Active")
    return await view(session_id)

@app.post("/api/workouts/{session_id}/finish", status_code=202)
async def finish(session_id: int, uid: int = Depends(user_id)):
    """Запускає SAGA: відповідь 202 Accepted — тренування в стані Pending до підтвердження Analytics."""
    saga_id = await transition(session_id, uid, ("Active", "Paused"), "Pending")
    return {**await view(session_id), "saga_id": saga_id}

class ManualIn(BaseModel):
    started_at: datetime
    duration_min: int = Field(ge=1, le=720)
    exercise_id: int

@app.post("/api/workouts/manual", status_code=202)
async def manual(body: ManualIn, uid: int = Depends(user_id)):
    start_at = body.started_at if body.started_at.tzinfo else body.started_at.replace(tzinfo=timezone.utc)
    end_at = start_at + timedelta(minutes=body.duration_min)
    if end_at > now():
        raise HTTPException(422, "manual workout cannot end in the future")
    ex = await fetch_exercise(body.exercise_id)
    async with ctx.db.acquire() as c, c.transaction():
        await c.execute("SELECT pg_advisory_xact_lock($1)", uid)
        if await overlaps(c, uid, start_at, end_at):
            raise HTTPException(409, "workout overlaps another session")
        sid = await c.fetchval(
            "INSERT INTO sessions(user_id,status,source,started_at,ended_at,active_sec) "
            "VALUES($1,'Pending','Manual',$2,$3,$4) RETURNING id", uid, start_at, end_at, body.duration_min * 60)
        await c.execute(
            "INSERT INTO entries(session_id, exercise_id, exercise_name, category_code, category_name) VALUES($1,$2,$3,$4,$5)",
            sid, ex["id"], ex["name"], ex["category_code"], ex["category_name"])
        saga_id = await saga.start_saga(c, sid, uid, await completed_payload(c, sid))
    return {**await view(sid), "saga_id": saga_id}

@app.get("/api/workouts")
async def history(uid: int = Depends(user_id)):
    ids = await ctx.db.fetch("SELECT id FROM sessions WHERE user_id=$1 ORDER BY started_at DESC LIMIT 50", uid)
    return [await view(r["id"]) for r in ids]

@app.delete("/api/workouts/{session_id}")
async def delete(session_id: int, uid: int = Depends(user_id)):
    s = await load(session_id, uid)
    if s["status"] != "Completed":
        raise HTTPException(409, "only completed workouts can be deleted")
    async with ctx.db.acquire() as c, c.transaction():
        await outbox_add(c, "workout.deleted", await completed_payload(c, session_id))
        await c.execute("DELETE FROM sessions WHERE id=$1", session_id)
    return {"deleted": session_id}

@app.get("/api/workouts/sagas/{saga_id}")
async def get_saga(saga_id: str, uid: int = Depends(user_id)):
    """Журнал саги: стан, кроки та події outbox, що належать саме цій сазі."""
    v = await saga.saga_view(saga_id)
    if not v or v["user_id"] != uid:
        raise HTTPException(404, "saga not found")
    return v

@app.get("/api/workouts/outbox/recent")
async def recent_outbox(limit: int = 10, uid: int = Depends(user_id)):
    """Останні події outbox Workout Service, що стосуються користувача (для демонстрації)."""
    rows = await ctx.db.fetch(
        "SELECT id, event_type, status, attempts, saga_id, last_error, created_at, sent_at FROM outbox "
        "WHERE (payload->>'user_id')::int = $1 ORDER BY id DESC LIMIT $2", uid, limit)
    return [dict(r) for r in rows]
