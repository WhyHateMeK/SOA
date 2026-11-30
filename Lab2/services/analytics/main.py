"""Analytics Service — core-контекст Analytics & Goals.

Будує статистику лише з подій (хореографія): хвилини за категоріями, тижнева ціль,
серія днів, виконання плану, тижневі звіти. Споживач ідемпотентний (processed_events).
"""
import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import Depends
from pydantic import BaseModel, Field

from common import config
from common.app import create_app, ctx, user_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (user_id INT PRIMARY KEY, timezone TEXT NOT NULL, weekly_goal_min INT NOT NULL);
CREATE TABLE IF NOT EXISTS workout_log (
    session_id INT PRIMARY KEY, user_id INT NOT NULL, week TEXT NOT NULL, day DATE NOT NULL,
    active_sec INT NOT NULL, by_category JSONB NOT NULL);
CREATE TABLE IF NOT EXISTS category_stats (
    user_id INT, week TEXT, category TEXT, name TEXT, seconds INT NOT NULL CHECK (seconds >= 0),
    PRIMARY KEY (user_id, week, category));
CREATE TABLE IF NOT EXISTS weekly_stats (
    user_id INT, week TEXT, total_sec INT NOT NULL CHECK (total_sec >= 0), sessions INT NOT NULL CHECK (sessions >= 0),
    PRIMARY KEY (user_id, week));
CREATE TABLE IF NOT EXISTS goals (
    user_id INT, week TEXT, target_min INT NOT NULL, status TEXT NOT NULL DEFAULT 'Active',
    PRIMARY KEY (user_id, week));
CREATE TABLE IF NOT EXISTS streaks (
    user_id INT PRIMARY KEY, current_days INT NOT NULL, longest_days INT NOT NULL, last_date DATE NOT NULL);
CREATE TABLE IF NOT EXISTS adherence (
    user_id INT, week TEXT, planned INT NOT NULL DEFAULT 0, done INT NOT NULL DEFAULT 0, missed INT NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, week));
CREATE TABLE IF NOT EXISTS reports (
    user_id INT, week TEXT, data JSONB NOT NULL, created_at TIMESTAMPTZ DEFAULT now(), PRIMARY KEY (user_id, week));
CREATE TABLE IF NOT EXISTS processed_events (event_id TEXT PRIMARY KEY, processed_at TIMESTAMPTZ DEFAULT now());
"""

def iso_week(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"

async def user_tz(c, uid: int) -> tuple[ZoneInfo, int]:
    row = await c.fetchrow("SELECT timezone, weekly_goal_min FROM users WHERE user_id=$1", uid)
    return (ZoneInfo(row["timezone"]), row["weekly_goal_min"]) if row else (ZoneInfo("Europe/Kyiv"), 150)

async def ensure_goal(c, uid: int, week: str, default_min: int):
    await c.execute("INSERT INTO goals(user_id, week, target_min) VALUES($1,$2,$3) ON CONFLICT DO NOTHING", uid, week, default_min)

async def check_goal(c, uid: int, week: str, outbox: list):
    total = await c.fetchval("SELECT total_sec FROM weekly_stats WHERE user_id=$1 AND week=$2", uid, week) or 0
    goal = await c.fetchrow("SELECT * FROM goals WHERE user_id=$1 AND week=$2", uid, week)
    if goal and goal["status"] == "Active" and total / 60 >= goal["target_min"]:
        await c.execute("UPDATE goals SET status='Achieved' WHERE user_id=$1 AND week=$2", uid, week)
        outbox.append(("analytics.goal-reached", {"user_id": uid, "week": week, "target_min": goal["target_min"],
                                                  "total_min": round(total / 60, 1)}))

async def apply_workout(c, p: dict, sign: int, outbox: list):
    uid = p["user_id"]
    tz, goal_min = await user_tz(c, uid)
    day = datetime.fromisoformat(p["started_at"]).astimezone(tz).date()
    week = iso_week(day)
    if sign > 0:
        await c.execute("INSERT INTO workout_log VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING",
                        p["session_id"], uid, week, day, p["active_sec"], json.dumps(p["by_category"]))
    else:
        row = await c.fetchrow("DELETE FROM workout_log WHERE session_id=$1 RETURNING *", p["session_id"])
        if not row:
            return
        week, p = row["week"], {**p, "active_sec": row["active_sec"], "by_category": json.loads(row["by_category"])}
    if sign < 0:
        for cat in p["by_category"]:
            await c.execute("UPDATE category_stats SET seconds = seconds - $4 WHERE user_id=$1 AND week=$2 AND category=$3",
                            uid, week, cat["category"], cat["sec"])
        await c.execute("UPDATE weekly_stats SET total_sec = total_sec - $3, sessions = sessions - 1 WHERE user_id=$1 AND week=$2",
                        uid, week, p["active_sec"])
        return
    for cat in p["by_category"]:
        await c.execute(
            "INSERT INTO category_stats VALUES($1,$2,$3,$4,$5) ON CONFLICT (user_id, week, category) "
            "DO UPDATE SET seconds = category_stats.seconds + EXCLUDED.seconds",
            uid, week, cat["category"], cat["name"], cat["sec"])
    await c.execute(
        "INSERT INTO weekly_stats VALUES($1,$2,$3,1) ON CONFLICT (user_id, week) "
        "DO UPDATE SET total_sec = weekly_stats.total_sec + EXCLUDED.total_sec, sessions = weekly_stats.sessions + 1",
        uid, week, p["active_sec"])
    if sign > 0:
        await ensure_goal(c, uid, week, goal_min)
        await check_goal(c, uid, week, outbox)
        await update_streak(c, uid, day)

async def update_streak(c, uid: int, day: date):
    s = await c.fetchrow("SELECT * FROM streaks WHERE user_id=$1", uid)
    if not s:
        await c.execute("INSERT INTO streaks VALUES($1,1,1,$2)", uid, day)
    elif day == s["last_date"] + timedelta(days=1):
        cur = s["current_days"] + 1
        await c.execute("UPDATE streaks SET current_days=$2, longest_days=GREATEST(longest_days,$2), last_date=$3 WHERE user_id=$1", uid, cur, day)
    elif day > s["last_date"] + timedelta(days=1):
        await c.execute("UPDATE streaks SET current_days=1, last_date=$2 WHERE user_id=$1", uid, day)

async def adherence(c, uid: int, field: str):
    tz, _ = await user_tz(c, uid)
    week = iso_week(datetime.now(tz).date())
    await c.execute(f"INSERT INTO adherence(user_id, week, {field}) VALUES($1,$2,1) "
                    f"ON CONFLICT (user_id, week) DO UPDATE SET {field} = adherence.{field} + 1", uid, week)

async def build_report(c, uid: int, week: str):
    data = await dashboard_data(c, uid, week)
    await c.execute("INSERT INTO reports(user_id, week, data) VALUES($1,$2,$3) "
                    "ON CONFLICT (user_id, week) DO UPDATE SET data=EXCLUDED.data, created_at=now()", uid, week, json.dumps(data))

async def on_event(event_type: str, event: dict):
    p = event["payload"]
    outbox: list = []
    async with ctx.db.acquire() as c, c.transaction():
        if await c.execute("INSERT INTO processed_events(event_id) VALUES($1) ON CONFLICT DO NOTHING", event["event_id"]) == "INSERT 0 0":
            return
        if event_type == "user.registered":
            await c.execute("INSERT INTO users VALUES($1,$2,$3) ON CONFLICT DO NOTHING", p["id"], p["timezone"], p["weekly_goal_min"])
        elif event_type == "workout.completed":
            await apply_workout(c, p, +1, outbox)
        elif event_type == "workout.deleted":
            await apply_workout(c, p, -1, outbox)
        elif event_type == "plan.slot-scheduled":
            await adherence(c, p["user_id"], "planned")
        elif event_type == "plan.item-done":
            await adherence(c, p["user_id"], "done")
        elif event_type == "plan.item-missed":
            await adherence(c, p["user_id"], "missed")
        elif event_type == "scheduler.week-ended":
            for r in await c.fetch("SELECT DISTINCT user_id FROM weekly_stats WHERE week=$1", p["week"]):
                await build_report(c, r["user_id"], p["week"])
    for t, payload in outbox:
        await ctx.bus.publish(t, payload)

async def start_consumer():
    await ctx.bus.subscribe("analytics.q", ["user.registered", "workout.*", "plan.slot-scheduled", "plan.item-done", "plan.item-missed", "scheduler.week-ended"], on_event)

app = create_app(SCHEMA, on_start=start_consumer)

async def dashboard_data(c, uid: int, week: str | None = None) -> dict:
    tz, goal_min = await user_tz(c, uid)
    week = week or iso_week(datetime.now(tz).date())
    ws = await c.fetchrow("SELECT * FROM weekly_stats WHERE user_id=$1 AND week=$2", uid, week)
    cats = await c.fetch("SELECT name, seconds FROM category_stats WHERE user_id=$1 AND week=$2 AND seconds > 0 ORDER BY seconds DESC", uid, week)
    goal = await c.fetchrow("SELECT * FROM goals WHERE user_id=$1 AND week=$2", uid, week)
    st = await c.fetchrow("SELECT * FROM streaks WHERE user_id=$1", uid)
    ad = await c.fetchrow("SELECT * FROM adherence WHERE user_id=$1 AND week=$2", uid, week)
    total_min = round((ws["total_sec"] if ws else 0) / 60, 1)
    target = goal["target_min"] if goal else goal_min
    return {
        "week": week,
        "total_min": total_min,
        "sessions": ws["sessions"] if ws else 0,
        "minutes_by_category": {r["name"]: round(r["seconds"] / 60, 1) for r in cats},
        "goal": {"target_min": target, "progress_pct": round(min(100, 100 * total_min / target), 1),
                 "status": goal["status"] if goal else "Active"},
        "streak": {"current_days": st["current_days"], "longest_days": st["longest_days"]} if st else {"current_days": 0, "longest_days": 0},
        "plan_adherence": ({"planned": ad["planned"], "done": ad["done"], "missed": ad["missed"],
                            "percent": round(100 * ad["done"] / ad["planned"], 1) if ad["planned"] else 0} if ad else None),
    }

@app.get("/api/analytics/dashboard")
async def dashboard(uid: int = Depends(user_id)):
    async with ctx.db.acquire() as c:
        return {**await dashboard_data(c, uid), "instance": config.INSTANCE_ID}

class GoalIn(BaseModel):
    target_min: int = Field(ge=10, le=3000)

@app.put("/api/analytics/goal")
async def set_goal(body: GoalIn, uid: int = Depends(user_id)):
    outbox: list = []
    async with ctx.db.acquire() as c, c.transaction():
        tz, _ = await user_tz(c, uid)
        week = iso_week(datetime.now(tz).date())
        await c.execute("INSERT INTO goals(user_id, week, target_min) VALUES($1,$2,$3) "
                        "ON CONFLICT (user_id, week) DO UPDATE SET target_min=EXCLUDED.target_min, status='Active'",
                        uid, week, body.target_min)
        outbox.append(("analytics.goal-set", {"user_id": uid, "week": week, "target_min": body.target_min}))
        await check_goal(c, uid, week, outbox)
    for t, payload in outbox:
        await ctx.bus.publish(t, payload)
    return {"week": week, "target_min": body.target_min}

@app.get("/api/analytics/reports")
async def reports(uid: int = Depends(user_id)):
    rows = await ctx.db.fetch("SELECT week, data, created_at FROM reports WHERE user_id=$1 ORDER BY week DESC", uid)
    return [{"week": r["week"], "created_at": r["created_at"], **json.loads(r["data"])} for r in rows]
