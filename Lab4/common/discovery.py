"""Клієнтський service discovery + балансування + Circuit Breaker для синхронних викликів.

Використовується, коли один сервіс викликає інший напряму (Workout -> Catalog,
Planning -> Catalog), без проходження через gateway:
  * список живих інстансів береться з etcd (/services/<name>/...);
  * інстанс обирається round-robin (client-side load balancing);
  * якщо інстанс не відповів — запит повторюється на наступному (failover);
  * виклик захищено запобіжником (CLOSED -> OPEN -> HALF_OPEN).
"""
import itertools
import json
import time

import httpx

from . import config
from .log import get_logger
from .registry import Etcd

log = get_logger()

class CircuitOpen(Exception):
    pass

class ServiceUnavailable(Exception):
    pass

class CircuitBreaker:
    def __init__(self, name: str, failure_threshold: int = 3, reset_timeout: float = 15.0):
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self.failures = 0
        self.state = "CLOSED"
        self.opened_at = 0.0

    def before_call(self):
        if self.state == "OPEN":
            if time.monotonic() - self.opened_at >= self.reset_timeout:
                self.state = "HALF_OPEN"
                log.info("circuit %s -> HALF_OPEN", self.name)
            else:
                raise CircuitOpen(f"circuit breaker OPEN for {self.name}")

    def on_success(self):
        if self.state != "CLOSED":
            log.info("circuit %s -> CLOSED", self.name)
        self.state, self.failures = "CLOSED", 0

    def on_failure(self):
        self.failures += 1
        if self.state == "HALF_OPEN" or self.failures >= self.failure_threshold:
            if self.state != "OPEN":
                log.warning("circuit %s -> OPEN after %s failures", self.name, self.failures)
            self.state, self.opened_at = "OPEN", time.monotonic()

    def snapshot(self) -> dict:
        state = self.state
        if state == "OPEN" and time.monotonic() - self.opened_at >= self.reset_timeout:
            state = "HALF_OPEN"
        return {"state": state, "failures": self.failures}

class ServiceClient:
    def __init__(self, service: str):
        self.service = service
        self.etcd = Etcd()
        self.http = httpx.AsyncClient(timeout=2.5)
        self.breaker = CircuitBreaker(service)
        self._rr = itertools.count()

    async def instances(self) -> list[dict]:
        kv = await self.etcd.get_prefix(f"/services/{self.service}/")
        return sorted((json.loads(v) for v in kv.values()), key=lambda i: i["instance"])

    async def request(self, method: str, path: str, **kw) -> httpx.Response:
        self.breaker.before_call()
        try:
            insts = await self.instances()
        except Exception as e:
            self.breaker.on_failure()
            raise ServiceUnavailable(f"registry unavailable: {e}")
        if not insts:
            self.breaker.on_failure()
            raise ServiceUnavailable(f"no healthy instances of {self.service}")
        start = next(self._rr)
        last_err = None
        for k in range(len(insts)):
            inst = insts[(start + k) % len(insts)]
            try:
                r = await self.http.request(method, inst["url"] + path, **kw)
                if r.status_code >= 500:
                    raise httpx.HTTPStatusError("server error", request=r.request, response=r)
                self.breaker.on_success()
                return r
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                last_err = e
                log.warning("call %s %s failed (%s), trying next instance", inst["instance"], path, e)
        self.breaker.on_failure()
        raise ServiceUnavailable(f"all instances of {self.service} failed: {last_err}")
