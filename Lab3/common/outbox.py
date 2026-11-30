"""Transactional Outbox.

Проблема «подвійного запису»: зміну в БД і публікацію в брокер не можна зробити однією
транзакцією. Тому подія записується в таблицю outbox ТІЄЮ САМОЮ транзакцією, що й зміна
даних (outbox_add), а окремий фоновий dispatcher відправляє її в RabbitMQ:

    new --claim--> sending --publish ok--> sent
                     |
                     +--publish failed--> new (attempts+1, next_attempt_at = now + backoff)

* кілька реплік сервісу не беруть ту саму подію: SELECT ... FOR UPDATE SKIP LOCKED;
* подія, що «зависла» в sending (dispatcher упав після claim), через 30 с повертається в роботу;
* при повторі відправляється той самий event_id — дублікати відсікає Inbox отримувача;
* backoff: 1, 2, 4, 8, 16, 30, 30 ... с — без ліміту спроб: після повернення брокера
  усі накопичені події підуть самі;
* події відправляються в порядку id; на першій помилці пакет зупиняється, щоб не порушити порядок.
"""
import asyncio
import json
import time
import uuid

from . import config
from .log import get_logger

log = get_logger()

OUTBOX_SQL = """
CREATE TABLE IF NOT EXISTS outbox (
    id BIGSERIAL PRIMARY KEY,
    event_id UUID UNIQUE NOT NULL,
    event_type TEXT NOT NULL,
    payload JSONB NOT NULL,
    saga_id UUID,
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new','sending','sent')),
    attempts INT NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at TIMESTAMPTZ,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS outbox_pending_idx ON outbox (id) WHERE status <> 'sent';
"""
BATCH = 50
STUCK_SEC = 30
MAX_BACKOFF = 30

async def outbox_add(conn, event_type: str, payload: dict, saga_id: str | None = None) -> str:
    """Викликається ВСЕРЕДИНІ транзакції бізнес-операції."""
    event_id = str(uuid.uuid4())
    await conn.execute(
        "INSERT INTO outbox(event_id, event_type, payload, saga_id) VALUES($1,$2,$3,$4)",
        event_id, event_type, json.dumps(payload, default=str, ensure_ascii=False), saga_id)
    return event_id

def envelope(row) -> dict:
    return {
        "event_id": str(row["event_id"]),
        "type": row["event_type"],
        "occurred_at": row["created_at"].timestamp(),
        "producer": config.SERVICE_NAME,
        "saga_id": str(row["saga_id"]) if row["saga_id"] else None,
        "payload": json.loads(row["payload"]),
    }

CLAIM_SQL = f"""
UPDATE outbox SET status='sending', locked_at=now(), attempts=attempts+1
WHERE id IN (
    SELECT id FROM outbox
    WHERE (status='new' AND next_attempt_at <= now())
       OR (status='sending' AND locked_at < now() - interval '{STUCK_SEC} seconds')
    ORDER BY id LIMIT {BATCH}
    FOR UPDATE SKIP LOCKED)
RETURNING *"""

class Dispatcher:
    def __init__(self, db, bus, interval: float = 0.3):
        self.db, self.bus, self.interval = db, bus, interval
        self.task: asyncio.Task | None = None

    async def run_once(self) -> int:
        rows = sorted(await self.db.fetch(CLAIM_SQL), key=lambda r: r["id"])
        for i, row in enumerate(rows):
            try:
                await self.bus.publish_event(envelope(row))
                await self.db.execute("UPDATE outbox SET status='sent', sent_at=now(), last_error=NULL WHERE id=$1", row["id"])
                log.info("PUBLISHED %s #%s (outbox, attempt %s)", row["event_type"], row["id"], row["attempts"])
            except Exception as e:
                for r in rows[i:]:
                    delay = min(2 ** (r["attempts"] - 1), MAX_BACKOFF)
                    await self.db.execute(
                        "UPDATE outbox SET status='new', next_attempt_at=now() + make_interval(secs => $2), last_error=$3 WHERE id=$1",
                        r["id"], float(delay), f"{e.__class__.__name__}: {e}"[:300])
                log.warning("outbox publish failed for #%s %s (attempt %s): %s -> retry in %ss",
                            row["id"], row["event_type"], row["attempts"], e.__class__.__name__, min(2 ** (row["attempts"] - 1), MAX_BACKOFF))
                break
        return len(rows)

    async def _loop(self):
        while True:
            try:
                if await self.run_once() == BATCH:
                    continue
            except Exception as e:
                log.warning("dispatcher error: %s", e)
            await asyncio.sleep(self.interval)

    def start(self):
        self.task = asyncio.create_task(self._loop())

    async def stop(self):
        if self.task:
            self.task.cancel()
