"""Налаштування сервісу зі змінних середовища (однакові для всіх мікросервісів)."""
import os
import socket
import uuid

SERVICE_NAME = os.getenv("SERVICE_NAME", "unknown-service")
PORT = int(os.getenv("PORT", "8000"))

SERVICE_HOST = os.getenv("SERVICE_HOST") or socket.gethostbyname(socket.gethostname())

INSTANCE_ID = f"{socket.gethostname()[:12]}-{uuid.uuid4().hex[:4]}"

ETCD_URL = os.getenv("ETCD_URL", "http://etcd:2379")
RABBIT_URL = os.getenv("RABBIT_URL", "amqp://guest:guest@rabbitmq:5672/")
DB_DSN = os.getenv("DB_DSN", "")
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
JWT_SECRET = os.getenv("JWT_SECRET", "fittime-dev-secret")

ROUTE_PREFIX = os.getenv("ROUTE_PREFIX", "")
ROUTE_AUTH = os.getenv("ROUTE_AUTH", "true").lower() == "true"
ROUTE_PUBLIC_RULE = os.getenv("ROUTE_PUBLIC_RULE", "")

EXCHANGE = "fittime.events"
DLX = "fittime.dlx"
