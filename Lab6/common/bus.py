"""Асинхронна взаємодія через RabbitMQ (AMQP).

* exchange `fittime.events` (topic), routing key = назва події;
* кожен сервіс-споживач має власну durable-чергу;
* публікація з підтвердженням брокера (publisher confirms) — використовує лише outbox dispatcher;
* споживач: кілька спроб обробки, ack лише після успіху, після останньої невдачі —
  reject без повернення в чергу -> dead-letter exchange (DLX) черги.
"""
import asyncio
import json
from typing import Awaitable, Callable

import aio_pika

from . import config
from .log import get_logger

log = get_logger()
Handler = Callable[[str, dict], Awaitable[None]]

SAGA_DLX = "fittime.saga.dlx"

class Bus:
    def __init__(self):
        self.conn = None
        self.channel = None
        self.exchange = None

    async def connect(self):
        for attempt in range(60):
            try:
                self.conn = await aio_pika.connect_robust(config.RABBIT_URL)
                break
            except Exception as e:
                log.warning("rabbitmq not ready (%s), retry %s", e.__class__.__name__, attempt + 1)
                await asyncio.sleep(2)
        self.channel = await self.conn.channel(publisher_confirms=True)
        await self.channel.set_qos(prefetch_count=10)
        self.exchange = await self.channel.declare_exchange(config.EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)
        dlx = await self.channel.declare_exchange(config.DLX, aio_pika.ExchangeType.FANOUT, durable=True)
        dead = await self.channel.declare_queue("fittime.dead", durable=True)
        await dead.bind(dlx)
        await self.channel.declare_exchange(SAGA_DLX, aio_pika.ExchangeType.DIRECT, durable=True)

    async def publish_event(self, event: dict):
        """Публікує готовий конверт події (event_id береться з outbox — потрібен для inbox)."""
        msg = aio_pika.Message(json.dumps(event, default=str, ensure_ascii=False).encode(),
                               content_type="application/json", message_id=event["event_id"],
                               delivery_mode=aio_pika.DeliveryMode.PERSISTENT)
        await self.exchange.publish(msg, routing_key=event["type"], timeout=5)

    async def publish(self, event_type: str, payload: dict):
        """Пряма публікація — лише для Scheduler: у нього немає БД і стану, з яким подію
        треба зберегти атомарно, тож outbox йому не потрібен."""
        import time, uuid
        await self.publish_event({"event_id": str(uuid.uuid4()), "type": event_type, "occurred_at": time.time(),
                                  "producer": config.SERVICE_NAME, "saga_id": None, "payload": payload})
        log.info("PUBLISHED %s %s", event_type, json.dumps(payload, ensure_ascii=False)[:120])

    async def subscribe(self, queue_name: str, keys: list[str], handler: Handler, *, exchange: str | None = None,
                        dlx: str = config.DLX, dlx_key: str | None = None, ttl_ms: int | None = None, retries: int = 1):
        args = {"x-dead-letter-exchange": dlx}
        if dlx_key:
            args["x-dead-letter-routing-key"] = dlx_key
        if ttl_ms:
            args["x-message-ttl"] = ttl_ms
        q = await self.channel.declare_queue(queue_name, durable=True, arguments=args)
        ex = self.exchange if exchange is None else await self.channel.get_exchange(exchange)
        for k in keys:
            await q.bind(ex, routing_key=k)

        async def on_message(message: aio_pika.abc.AbstractIncomingMessage):
            event = json.loads(message.body)
            for attempt in range(1, retries + 1):
                try:
                    await handler(event["type"], event)
                    await message.ack()
                    log.info("CONSUMED %s (event %s)", event["type"], event["event_id"][:8])
                    return
                except Exception as e:
                    log.warning("handler failed for %s (attempt %s/%s): %s", event["type"], attempt, retries, e)
                    if attempt < retries:
                        await asyncio.sleep(1)
            log.error("REJECTED %s (event %s) -> dead letter %s", event["type"], event["event_id"][:8], dlx)
            await message.reject(requeue=False)

        await q.consume(on_message)
        log.info("SUBSCRIBED queue %s to %s", queue_name, keys)

    async def close(self):
        if self.conn:
            await self.conn.close()
