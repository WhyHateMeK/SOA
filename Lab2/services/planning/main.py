"""Planning Service — контекст Training Planning: слоти тренувань, нагадування, виконано/пропущено."""
import os
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from common import config
from common.app import create_app, ctx, user_id
from common.discovery import CircuitOpen, ServiceClient, ServiceUnavailable

REMIND_BEFORE_MIN = int(os.getenv("REMIND_BEFORE_MIN", "30"))
MATCH_WINDOW_MIN = 60
MISSED_GRACE_MIN = int(os.getenv("MISSED_GRACE_MIN", "60"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS slots (
    id SERIAL PRIMARY KEY,
    user_id INT NOT NULL,
    starts_at TIMESTAMPTZ NOT NULL,
    duration_min INT NOT NULL CHECK (duration_min BETWEEN 5 AND 720),
    exercise_id INT,
    exercise_name TEXT,
    status TEXT NOT NULL DEFAULT 'Planned' CHECK (status IN ('Planned','Done','Missed')),
    reminded BOOLEAN NOT NULL DEFAULT false,
    session_id INT
);
CREATE TABLE IF NOT EXISTS processed_events (event_id TEXT PRIMARY KEY, processed_at TIMESTAMPTZ DEFAULT now());
"""

catalog = ServiceClient("catalog-service")
ctx.extra_health = lambda: {"catalog_breaker": catalog.breaker.snapshot()}

async def on_event(event_type: str, event: dict):
    p = event["payload"]
    outbox = []
    async with ctx.db.acquire() as c, c.transaction():
        if await c.execute("INSERT INTO processed_events(event_id) VALUES($1) ON CONFLICT DO NOTHING", event["event_id"]) == "INSERT 0 0":
            return
        if event_type == "workout.completed":
            started = datetime.fromisoformat(p["started_at"])
            slot = await c.fetchrow(
                "SELECT * FROM slots WHERE user_id=$1 AND status='Planned' AND starts_at BETWEEN $2 AND $3 "
                "ORDER BY abs(EXTRACT(EPOCH FROM starts_at - $4)) LIMIT 1",
                p["user_id"], started - timedelta(minutes=MATCH_WINDOW_MIN), started + timedelta(minutes=MATCH_WINDOW_MIN), started)
            if slot:
                await c.execute("UPDATE slots SET status='Done', session_id=$2 WHERE id=$1", slot["id"], p["session_id"])
                outbox.append(("plan.item-done", {"slot_id": slot["id"], "user_id": p["user_id"], "session_id": p["session_id"]}))
        elif event_type == "scheduler.tick":
            now = datetime.now(timezone.utc)
            for s in await c.fetch(
                    "UPDATE slots SET reminded=true WHERE status='Planned' AND NOT reminded AND starts_at BETWEEN $1 AND $2 RETURNING *",
                    now, now + timedelta(minutes=REMIND_BEFORE_MIN)):
                outbox.append(("plan.reminder-due", {"slot_id": s["id"], "user_id": s["user_id"],
                                                     "starts_at": s["starts_at"].isoformat(), "exercise": s["exercise_name"]}))
            for s in await c.fetch(
                    "UPDATE slots SET status='Missed' WHERE status='Planned' "
                    "AND starts_at + make_interval(mins => duration_min + $1) < $2 RETURNING *", MISSED_GRACE_MIN, now):
                outbox.append(("plan.item-missed", {"slot_id": s["id"], "user_id": s["user_id"]}))
    for t, payload in outbox:
        await ctx.bus.publish(t, payload)

async def start_consumer():
    await ctx.bus.subscribe("planning.q", ["workout.completed", "scheduler.tick"], on_event)

app = create_app(SCHEMA, on_start=start_consumer)

class SlotIn(BaseModel):
    starts_at: datetime
    duration_min: int = Field(ge=5, le=720)
    exercise_id: int | None = None

@app.post("/api/planning/slots", status_code=201)
async def create_slot(body: SlotIn, uid: int = Depends(user_id)):
    name = None
    if body.exercise_id:
        try:
            r = await catalog.request("GET", f"/api/catalog/exercises/{body.exercise_id}")
        except (CircuitOpen, ServiceUnavailable) as e:
            raise HTTPException(503, f"catalog unavailable: {e}")
        if r.status_code == 404:
            raise HTTPException(404, "exercise not found in catalog")
        name = r.json()["name"]
    starts = body.starts_at if body.starts_at.tzinfo else body.starts_at.replace(tzinfo=timezone.utc)
    row = await ctx.db.fetchrow(
        "INSERT INTO slots(user_id, starts_at, duration_min, exercise_id, exercise_name) VALUES($1,$2,$3,$4,$5) RETURNING *",
        uid, starts, body.duration_min, body.exercise_id, name)
    slot = dict(row)
    await ctx.bus.publish("plan.slot-scheduled", {"slot_id": slot["id"], "user_id": uid, "starts_at": starts.isoformat()})
    return {**slot, "instance": config.INSTANCE_ID}

@app.get("/api/planning/slots")
async def list_slots(uid: int = Depends(user_id)):
    return [dict(r) for r in await ctx.db.fetch("SELECT * FROM slots WHERE user_id=$1 ORDER BY starts_at", uid)]
