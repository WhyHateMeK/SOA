import time

import httpx

GATEWAY = "http://localhost:8000"
PREFIX = {
    "auth": "/api/auth", "user": "/api/users", "catalog": "/api/catalog", "workout": "/api/workouts",
    "planning": "/api/planning", "analytics": "/api/analytics", "notification": "/api/notifications",
}


def token(name: str = "loadgen") -> str:
    httpx.post(f"{GATEWAY}/api/users/register", json={"username": name, "password": "secret12"}, timeout=10)
    r = httpx.post(f"{GATEWAY}/api/users/login", json={"username": name, "password": "secret12"}, timeout=10)
    r.raise_for_status()
    return r.json()["access_token"]
