"""Перевірка ЛР5: CORS, Authorization Code Flow з Keycloak, 401/403/200 за скоупами."""
import base64
import json
import random
import re
import time
from html import unescape
from urllib.parse import parse_qs, urlparse

import httpx

GATEWAY = "http://localhost:8000"
ORIGIN = "https://cad.kpi.ua"


def show(title: str):
    print(f"\n--- {title}")


def cors(origin: str):
    r = httpx.options(f"{GATEWAY}/api/workouts", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization"})
    print(f"Origin: {origin}  ->  {r.status_code}")
    for h in ("access-control-allow-origin", "access-control-allow-headers", "access-control-allow-methods"):
        print(f"  {h}: {r.headers.get(h, '(немає)')}")


def code_flow(user: str, password: str, scope: str) -> dict:
    """Те саме, що робить браузер: /login -> форма Keycloak -> redirect з code -> /callback."""
    with httpx.Client(follow_redirects=False, timeout=15) as c:
        r = c.get(f"{GATEWAY}/api/auth/login", params={"scope": scope})
        auth_url = r.headers["location"]
        page = c.get(auth_url)
        action = unescape(re.search(r'action="([^"]+)"', page.text).group(1))
        r = c.post(action, data={"username": user, "password": password})
        back = r.headers["location"]
        q = parse_qs(urlparse(back).query)
        print(f"Keycloak повернув браузер на {back.split('?')[0]} з code і state")
        r = c.get(f"{GATEWAY}/api/auth/callback", params={"code": q["code"][0], "state": q["state"][0]})
        r.raise_for_status()
        return r.json()


def claims(token: str) -> dict:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def call(token: str | None, method: str, path: str, **kw):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = httpx.request(method, f"{GATEWAY}{path}", headers=headers, timeout=15, **kw)
    body = r.text[:90].replace("\n", " ")
    print(f"{method:5} {path:28} -> {r.status_code}  {body}")
    return r


if __name__ == "__main__":
    show("1. CORS preflight (OPTIONS)")
    cors(ORIGIN)
    cors("https://evil.example")

    show("2. Запит без токена")
    call(None, "GET", "/api/workouts")

    show("3. Вхід athlete: усі скоупи")
    full = code_flow("athlete", "athlete123", "workouts:read workouts:write analytics:read")
    print(f"користувач: {full['user']}, scope: {full['scope']}")
    c = claims(full["access_token"])
    for k in ("iss", "azp", "preferred_username", "scope"):
        print(f"  {k}: {c[k]}")

    show("4. Вхід viewer: лише читання")
    ro = code_flow("viewer", "viewer123", "workouts:read analytics:read")
    print(f"користувач: {ro['user']}, scope: {ro['scope']}")

    show("5. Скоупи на ресурсах")
    call(ro["access_token"], "GET", "/api/workouts")
    items = []
    for q in ("plank", "squat", "push", ""):
        found = httpx.get(f"{GATEWAY}/api/catalog/exercises", params={"query": q}, timeout=15).json()
        items = found["items"] if isinstance(found, dict) else found
        if items:
            break
    session = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - random.randint(3600, 90000))),
               "duration_min": 20, "exercise_id": items[0]["id"]}
    call(ro["access_token"], "POST", "/api/workouts/manual", json=session)
    call(full["access_token"], "POST", "/api/workouts/manual", json=session)
    call(full["access_token"], "GET", "/api/workouts")
    call(ro["access_token"], "GET", "/api/analytics/dashboard")
    call(ro["access_token"], "GET", "/api/planning/slots")
    call("not.a.token", "GET", "/api/workouts")

    show("6. Токен user-service з ЛР2-4 (HS256) досі приймається")
    name = f"legacy{int(time.time()) % 100000}"
    httpx.post(f"{GATEWAY}/api/users/register", json={"username": name, "password": "secret12"})
    legacy = httpx.post(f"{GATEWAY}/api/users/login", json={"username": name, "password": "secret12"}).json()
    call(legacy["access_token"], "GET", "/api/workouts")
