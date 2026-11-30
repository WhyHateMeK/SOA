"""Асинхронна взаємодія через RabbitMQ (AMQP).

* exchange `fittime.events` типу topic, routing key = назва події (workout.completed ...);
* кожен сервіс-споживач має власну durable-чергу і прив'язує її до потрібних ключів;
* повідомлення persistent, підтвердження (ack) лише після успішної обробки;
* якщо обробник впав — повідомлення відхиляється без повторної постановки і потрапляє
  в dead-letter exchange `fittime.dlx` -> черга `fittime.dead` для аналізу.
"""
import asyncio
import json
import time
import uuid
from typing import Awaitable, Callable

import aio_pika

from . import config
from .log import get_logger

log = get_logger()
Handler = Callable[[str, dict], Awaitable[None]]

class Bus:
    def __init__(self):
        self.conn = None
        self.channel = None
        self.exchange = None

    async def connect(self):
        for attempt in range(40):
            try:
                self.conn = await aio_pika.connect_robust(config.RABBIT_URL)
                break
            except Exception as e:
                log.warning("rabbitmq not ready (%s), retry %s", e.__class__.__name__, attempt + 1)
                await asyncio.sleep(2)
        self.channel = await self.conn.channel()
        await self.channel.set_qos(prefetch_count=10)
        self.exchange = await self.channel.declare_exchange(config.EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)
        dlx = await self.channel.declare_exchange(config.DLX, aio_pika.ExchangeType.FANOUT, durable=True)
        dead = await self.channel.declare_queue("fittime.dead", durable=True)
        await dead.bind(dlx)

    async def publish(self, event_type: str, payload: dict) -> str:
        event = {
            "event_id": str(uuid.uuid4()),
            "type": event_type,
            "occurred_at": time.time(),
            "producer": f"{config.SERVICE_NAME}/{config.INSTANCE_ID}",
            "payload": payload,
        }
        msg = aio_pika.Message(json.dumps(event, default=str).encode(), content_type="application/json",
                               delivery_mode=aio_pika.DeliveryMode.PERSISTENT, message_id=event["event_id"])
        await self.exchange.publish(msg, routing_key=event_type)
        log.info("PUBLISHED %s %s", event_type, json.dumps(payload, default=str, ensure_ascii=False)[:160])
        return event["event_id"]

    async def subscribe(self, queue_name: str, keys: list[str], handler: Handler):
        q = await self.channel.declare_queue(queue_name, durable=True, arguments={"x-dead-letter-exchange": config.DLX})
        for k in keys:
            await q.bind(self.exchange, routing_key=k)

        async def on_message(message: aio_pika.abc.AbstractIncomingMessage):
            event = json.loads(message.body)
            try:
                await handler(event["type"], event)
                await message.ack()
                log.info("CONSUMED %s (event %s)", event["type"], event["event_id"][:8])
            except Exception as e:
                log.exception("handler failed for %s: %s -> dead letter", event.get("type"), e)
                await message.reject(requeue=False)

        await q.consume(on_message)
        log.info("SUBSCRIBED queue %s to %s", queue_name, keys)

    async def close(self):
        if self.conn:
            await self.conn.close()
