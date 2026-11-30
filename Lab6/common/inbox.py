"""Transactional Inbox.

Outbox дає доставку «щонайменше один раз» (at-least-once): та сама подія може прийти двічі
(повтор dispatcher-а, повторна доставка брокером після втраченого ack). Inbox робить обробку
ефективно «рівно один раз»: перед обробкою ідентифікатор повідомлення записується в таблицю
inbox у ТІЙ САМІЙ транзакції, що й зміна даних. Якщо такий запис уже є — це дублікат:
лічильник duplicates збільшується, а повторна обробка не виконується.
"""
INBOX_SQL = """
CREATE TABLE IF NOT EXISTS inbox (
    message_id UUID PRIMARY KEY,
    event_type TEXT NOT NULL,
    saga_id UUID,
    status TEXT NOT NULL DEFAULT 'processed',
    duplicates INT NOT NULL DEFAULT 0,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

async def inbox_register(conn, event: dict) -> bool:
    """True — повідомлення нове (обробляємо); False — дублікат. Викликати всередині транзакції обробки."""
    return await conn.fetchval(
        "INSERT INTO inbox(message_id, event_type, saga_id) VALUES($1,$2,$3) "
        "ON CONFLICT (message_id) DO UPDATE SET duplicates = inbox.duplicates + 1 "
        "RETURNING (xmax = 0)",
        event["event_id"], event["type"], event.get("saga_id"))
