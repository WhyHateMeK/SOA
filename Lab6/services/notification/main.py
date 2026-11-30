"""Notification Service — технічний сервіс-споживач push-сповіщень.

Реальна доставка через Firebase Cloud Messaging у лабораторній замінена журналом:
сповіщення записується в БД і в лог з позначкою PUSH (інтеграцію з FCM можна
додати в одному місці — функції deliver)."""
from fastapi import Depends

from common.app import create_app, ctx, user_id
from common.inbox import inbox_register
from common.log import get_logger

log = get_logger()
SCHEMA = """
CREATE TABLE IF NOT EXISTS notifications (
    id SERIAL PRIMARY KEY, event_id TEXT NOT NULL, user_id INT NOT NULL,
    kind TEXT NOT NULL, text TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT now());
"""

def render(event_type: str, p: dict) -> str:
    if event_type == "plan.reminder-due":
        what = f" ({p['exercise']})" if p.get("exercise") else ""
        return f"Нагадування: тренування{what} о {p['starts_at'][11:16]} UTC"
    if event_type == "analytics.goal-reached":
        return f"Ціль тижня {p['week']} досягнуто: {p['total_min']} з {p['target_min']} хв!"
    return event_type

async def deliver(uid: int, text: str):
    log.info("PUSH -> user %s: %s", uid, text)

async def on_event(event_type: str, event: dict):
    p = event["payload"]
    text = render(event_type, p)
    async with ctx.db.acquire() as c, c.transaction():
        if not await inbox_register(c, event):
            return
        await c.execute("INSERT INTO notifications(event_id, user_id, kind, text) VALUES($1,$2,$3,$4)",
                        event["event_id"], p["user_id"], event_type, text)
    await deliver(p["user_id"], text)

async def start_consumer():
    await ctx.bus.subscribe("notification.q", ["plan.reminder-due", "analytics.goal-reached"], on_event)

app = create_app(SCHEMA, on_start=start_consumer)

@app.get("/api/notifications")
async def list_notifications(uid: int = Depends(user_id)):
    rows = await ctx.db.fetch("SELECT kind, text, created_at FROM notifications WHERE user_id=$1 ORDER BY id DESC", uid)
    return [dict(r) for r in rows]
