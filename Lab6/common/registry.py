"""Service discovery на основі etcd.

Кожен інстанс сам реєструє себе (self-registration) через HTTP/JSON API etcd v3:
  1. отримує lease з TTL = 10 с;
  2. записує ключ /services/<service>/<instance_id> з адресою (прив'язаний до lease);
  3. записує свою адресу в динамічну конфігурацію Traefik (теж прив'язану до lease);
  4. кожні 3 с продовжує lease (heartbeat). Якщо інстанс «впав», lease спливає
     і etcd автоматично видаляє всі його ключі — він зникає з реєстру й з gateway;
  5. при коректній зупинці відкликає lease (deregistration).
"""
import asyncio
import base64
import json
import time

import httpx

from . import config
from .log import get_logger

log = get_logger()
LEASE_TTL = 10
HEARTBEAT = 3

def _b64(s: str) -> str:
    return base64.b64encode(s.encode()).decode()

def _unb64(s: str) -> str:
    return base64.b64decode(s).decode()

def _prefix_end(prefix: str) -> str:
    return prefix[:-1] + chr(ord(prefix[-1]) + 1)

class Etcd:
    def __init__(self, url: str = config.ETCD_URL):
        self.url = url.rstrip("/")
        self.http = httpx.AsyncClient(timeout=3.0)

    async def _post(self, path: str, body: dict) -> dict:
        r = await self.http.post(f"{self.url}/v3/{path}", json=body)
        r.raise_for_status()
        return r.json()

    async def grant(self, ttl: int) -> str:
        return (await self._post("lease/grant", {"TTL": ttl}))["ID"]

    async def keepalive(self, lease: str) -> int:
        res = (await self._post("lease/keepalive", {"ID": lease})).get("result", {})
        return int(res.get("TTL", 0))

    async def revoke(self, lease: str) -> None:
        await self._post("lease/revoke", {"ID": lease})

    async def put(self, key: str, value: str, lease: str | None = None) -> None:
        body = {"key": _b64(key), "value": _b64(value)}
        if lease:
            body["lease"] = lease
        await self._post("kv/put", body)

    async def put_if_absent(self, key: str, value: str, lease: str) -> bool:
        """Атомарна транзакція: записати ключ, лише якщо його ще не існує."""
        body = {
            "compare": [{"key": _b64(key), "result": "EQUAL", "target": "CREATE", "create_revision": "0"}],
            "success": [{"request_put": {"key": _b64(key), "value": _b64(value), "lease": lease}}],
        }
        return bool((await self._post("kv/txn", body)).get("succeeded"))

    async def get_prefix(self, prefix: str) -> dict[str, str]:
        res = await self._post("kv/range", {"key": _b64(prefix), "range_end": _b64(_prefix_end(prefix))})
        return {_unb64(kv["key"]): _unb64(kv.get("value", "")) for kv in res.get("kvs", [])}

class Registration:
    """Життєвий цикл реєстрації одного інстансу."""

    def __init__(self):
        self.etcd = Etcd()
        self.lease: str | None = None
        self.task: asyncio.Task | None = None
        self.url = f"http://{config.SERVICE_HOST}:{config.PORT}"
        self.lb_index: int | None = None

    async def _register(self):
        name = config.SERVICE_NAME
        self.lease = await self.etcd.grant(LEASE_TTL)
        info = {"service": name, "instance": config.INSTANCE_ID, "url": self.url, "registered_at": time.time()}
        await self.etcd.put(f"/services/{name}/{config.INSTANCE_ID}", json.dumps(info), self.lease)
        if config.ROUTE_PREFIX:
            await self._register_gateway(name)
        log.info("REGISTERED in etcd as %s -> %s (lease %s, ttl %ss)", name, self.url, self.lease, LEASE_TTL)

    async def _register_gateway(self, name: str):
        """Динамічна конфігурація Traefik (provider etcd, rootKey=traefik)."""
        base = f"traefik/http/routers/{name}"
        await self.etcd.put(f"{base}/rule", f"PathPrefix(`{config.ROUTE_PREFIX}`)")
        await self.etcd.put(f"{base}/service", name)
        await self.etcd.put(f"{base}/entryPoints/0", "web")
        if config.ROUTE_AUTH:
            await self.etcd.put(f"{base}/middlewares/0", "jwt-auth")
        if config.ROUTE_PUBLIC_RULE:
            pub = f"traefik/http/routers/{name}-public"
            await self.etcd.put(f"{pub}/rule", config.ROUTE_PUBLIC_RULE)
            await self.etcd.put(f"{pub}/service", name)
            await self.etcd.put(f"{pub}/entryPoints/0", "web")
            await self.etcd.put(f"{pub}/priority", "1000")
        svc = f"traefik/http/services/{name}/loadBalancer"
        await self.etcd.put(f"{svc}/healthCheck/path", "/health")
        await self.etcd.put(f"{svc}/healthCheck/interval", "5s")
        await self.etcd.put(f"{svc}/healthCheck/timeout", "2s")
        for i in range(64):
            if await self.etcd.put_if_absent(f"{svc}/servers/{i}/url", self.url, self.lease):
                self.lb_index = i
                break

    async def _heartbeat(self):
        while True:
            await asyncio.sleep(HEARTBEAT)
            try:
                ttl = await self.etcd.keepalive(self.lease)
                if ttl <= 0:
                    log.warning("lease expired, re-registering")
                    await self._register()
            except Exception as e:
                log.warning("heartbeat failed: %s", e)

    async def start(self):
        for attempt in range(30):
            try:
                await self._register()
                break
            except Exception as e:
                log.warning("etcd not ready (%s), retry %s", e, attempt + 1)
                await asyncio.sleep(2)
        self.task = asyncio.create_task(self._heartbeat())

    async def stop(self):
        if self.task:
            self.task.cancel()
        if self.lease:
            try:
                await self.etcd.revoke(self.lease)
                log.info("DEREGISTERED from etcd")
            except Exception:
                pass
