"""Генератор навантаження: імітує користувачів, які ходять через gateway.

python loadgen\\loadgen.py [секунд] [паралельних клієнтів]
"""
import asyncio
import random
import sys
import time

import httpx

from common import GATEWAY, token


async def client(n: int, deadline: float, auth: dict, stats: dict, ids: list):
    async with httpx.AsyncClient(base_url=GATEWAY, headers=auth, timeout=15) as http:
        while time.time() < deadline:
            ago = random.randint(30, 20000)
            calls = [
                ("GET", "/api/catalog/categories", None),
                ("GET", "/api/catalog/exercises?query=plank", None),
                ("GET", "/api/workouts", None),
                ("GET", "/api/analytics/dashboard", None),
                ("GET", "/api/planning/slots", None),
                ("POST", "/api/workouts/manual", {"started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago * 60)),
                                                   "duration_min": 20, "exercise_id": random.choice(ids)}),
            ]
            method, path, body = random.choice(calls)
            try:
                r = await http.request(method, path, json=body)
                stats[r.status_code // 100] = stats.get(r.status_code // 100, 0) + 1
            except httpx.HTTPError:
                stats["err"] = stats.get("err", 0) + 1
            await asyncio.sleep(random.uniform(0.05, 0.25))


async def main(seconds: int, clients: int):
    auth = {"Authorization": f"Bearer {token()}"}
    stats: dict = {}
    ids: list = []
    for q in ("plank", "squat"):
        found = httpx.get(f"{GATEWAY}/api/catalog/exercises", params={"query": q}, timeout=30).json()
        ids += [e["id"] for e in found["items"][:5]]
    deadline = time.time() + seconds
    await asyncio.gather(*(client(i, deadline, auth, stats, ids) for i in range(clients)))
    print("відповіді за класами статусів:", stats)


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 60, int(sys.argv[2]) if len(sys.argv) > 2 else 4))
