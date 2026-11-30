"""SAGA «Завершення тренування» (хореографія, стан саги веде продюсер — Workout Service).

Кроки:
  T1 (Workout, локальна транзакція): сесія -> Pending, сага -> started,
     outbox: workout.completion-requested
  T2 (Analytics, локальна транзакція): записати хвилини за категоріями,
     outbox: analytics.workout-recorded
  T3 (Workout): сесія Pending -> Completed, сага -> confirmed, outbox: workout.completed

Компенсація C1 (Workout) — якщо T2 не вдався:
  * повідомлення з DLQ (Analytics 3 рази впав -> reject -> fittime.saga.dlx -> workout.saga-dlq.q), або
  * таймаут: сага в стані started довше SAGA_TIMEOUT секунд;
  сесія Pending -> Paused (таймер) / Cancelled (ручний запис), сага -> compensated,
  outbox: workout.completion-cancelled (Analytics прибирає свій запис, якщо він устиг з'явитися).

Переходи стану саги — умовні (WHERE state='started'), тому повтор, пізня відповідь
або одночасні DLQ і таймаут не зіпсують результат: перший переможе, решта — no-op.
"""
import asyncio
import json
import os
import uuid

from common.app import ctx
from common.inbox import inbox_register
from common.log import get_logger
from common.outbox import outbox_add

log = get_logger()
SAGA_TIMEOUT = int(os.getenv("SAGA_TIMEOUT", "30"))

SAGA_SQL = """
CREATE TABLE IF NOT EXISTS sagas (
    saga_id UUID PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'workout-completion',
    session_id INT NOT NULL,
    user_id INT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('started','confirmed','compensated')),
    reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS saga_steps (
    id BIGSERIAL PRIMARY KEY,
    saga_id UUID NOT NULL REFERENCES sagas(saga_id),
    step TEXT NOT NULL,
    at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

async def step(c, saga_id, text: str):
    await c.execute("INSERT INTO saga_steps(saga_id, step) VALUES($1,$2)", saga_id, text)
    log.info("[SAGA %s] %s", str(saga_id)[:8], text)

async def start_saga(c, session_id: int, user_id: int, payload: dict) -> str:
    """T1: викликається всередині транзакції, що перевела сесію в Pending."""
    saga_id = str(uuid.uuid4())
    await c.execute("INSERT INTO sagas(saga_id, session_id, user_id, state) VALUES($1,$2,$3,'started')",
                    saga_id, session_id, user_id)
    await step(c, saga_id, "started: session -> Pending, workout.completion-requested -> outbox")
    await outbox_add(c, "workout.completion-requested", {**payload, "saga_id": saga_id}, saga_id)
    return saga_id

async def confirm(c, saga_id: str, completed_payload) -> int | None:
    """T3. Повертає session_id, якщо сагу підтверджено, або None (пізня відповідь)."""
    saga = await c.fetchrow("SELECT * FROM sagas WHERE saga_id=$1 FOR UPDATE", saga_id)
    if not saga or saga["state"] != "started":
        if saga:
            await step(c, saga_id, f"late confirmation ignored (state={saga['state']})")
        return None
    await c.execute("UPDATE sagas SET state='confirmed', updated_at=now() WHERE saga_id=$1", saga_id)
    await c.execute("UPDATE sessions SET status='Completed' WHERE id=$1 AND status='Pending'", saga["session_id"])
    await step(c, saga_id, "confirmed by Analytics: session -> Completed, workout.completed -> outbox")
    await outbox_add(c, "workout.completed", await completed_payload(c, saga["session_id"]), saga_id)
    return saga["session_id"]

async def compensate(saga_id: str, reason: str) -> bool:
    """C1 — компенсуюча транзакція. Ідемпотентна: діє лише на сагу в стані started."""
    async with ctx.db.acquire() as c, c.transaction():
        saga = await c.fetchrow("SELECT * FROM sagas WHERE saga_id=$1 FOR UPDATE", saga_id)
        if not saga or saga["state"] != "started":
            if saga:
                await step(c, saga_id, f"compensation skipped: {reason} (state={saga['state']})")
            return False
        s = await c.fetchrow("SELECT * FROM sessions WHERE id=$1 FOR UPDATE", saga["session_id"])
        new_status = "Paused" if s["source"] == "Timer" else "Cancelled"
        await c.execute("UPDATE sessions SET status=$2, ended_at=CASE WHEN $2='Paused' THEN NULL ELSE ended_at END "
                        "WHERE id=$1", s["id"], new_status)
        await c.execute("UPDATE sagas SET state='compensated', reason=$2, updated_at=now() WHERE saga_id=$1", saga_id, reason)
        await step(c, saga_id, f"COMPENSATED ({reason}): session Pending -> {new_status}, workout.completion-cancelled -> outbox")
        await outbox_add(c, "workout.completion-cancelled",
                         {"saga_id": saga_id, "session_id": s["id"], "user_id": s["user_id"], "reason": reason}, saga_id)
    return True

async def on_confirmation(event_type: str, event: dict, completed_payload, redis):
    p = event["payload"]
    async with ctx.db.acquire() as c, c.transaction():
        if not await inbox_register(c, event):
            return
        sid = await confirm(c, p["saga_id"], completed_payload)
    if sid is not None:
        user = p["user_id"]
        if await redis.get(f"active:{user}") == str(sid):
            await redis.delete(f"active:{user}")

async def on_dead_letter(event_type: str, event: dict):
    """Повідомлення з DLQ: Analytics не змогла виконати крок -> компенсація."""
    saga_id = event["payload"].get("saga_id")
    x_reason = "DLQ"
    log.warning("[SAGA %s] dead letter received for %s", str(saga_id)[:8], event_type)
    await compensate(saga_id, x_reason)

async def timeout_watcher():
    """Якщо підтвердження немає SAGA_TIMEOUT секунд — компенсація з причиною TIMEOUT."""
    while True:
        await asyncio.sleep(3)
        try:
            async with ctx.db.acquire() as c, c.transaction():
                rows = await c.fetch(
                    "SELECT saga_id FROM sagas WHERE state='started' AND created_at < now() - make_interval(secs => $1) "
                    "ORDER BY created_at LIMIT 20 FOR UPDATE SKIP LOCKED", float(SAGA_TIMEOUT))
                ids = [str(r["saga_id"]) for r in rows]
            for sid in ids:
                log.warning("[SAGA %s] TIMEOUT after %ss", sid[:8], SAGA_TIMEOUT)
                await compensate(sid, "TIMEOUT")
        except Exception as e:
            log.warning("saga watcher error: %s", e)

async def saga_view(saga_id: str) -> dict | None:
    saga = await ctx.db.fetchrow("SELECT * FROM sagas WHERE saga_id=$1", saga_id)
    if not saga:
        return None
    steps = await ctx.db.fetch("SELECT step, at FROM saga_steps WHERE saga_id=$1 ORDER BY id", saga_id)
    events = await ctx.db.fetch("SELECT id, event_id, event_type, status, attempts, payload, created_at FROM outbox "
                                "WHERE saga_id=$1 ORDER BY id", saga_id)
    return {**dict(saga), "steps": [dict(s) for s in steps],
            "outbox": [{**dict(e), "payload": json.loads(e["payload"])} for e in events]}
