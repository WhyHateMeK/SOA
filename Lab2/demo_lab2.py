"""Сценарій демонстрації FitTime (лише стандартна бібліотека Python 3.10+).

    python demo_lab2.py            # повний бізнес-сценарій + перевірка балансування
    python demo_lab2.py balance    # лише балансування (після --scale)
    python demo_lab2.py breaker    # перевірка circuit breaker (після docker compose stop catalog-service)

Змінні: GATEWAY (http://localhost:8000), TRAEFIK_API (http://localhost:8080).
"""
import sys as _s
for _st in (_s.stdout, _s.stderr):
    try: _st.reconfigure(encoding="utf-8", errors="replace")
    except Exception: pass
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone

_dl = os.getenv("DEMO_LOG")
if _dl:
    class _Tee:
        """Дублює вивід у файл (потрібно лише для знімків екрана під час прогону)."""
        def __init__(self, a, f): self.a, self.f = a, f
        def write(self, x): self.a.write(x); self.f.write(x); self.f.flush()
        def flush(self): self.a.flush(); self.f.flush()
        def __getattr__(self, n): return getattr(self.a, n)
    sys.stdout = _Tee(sys.stdout, open(_dl, "w", encoding="utf-8"))

GW = os.getenv("GATEWAY", f"http://127.0.0.1:{os.getenv('GATEWAY_PORT', '8000')}")
TRAEFIK = os.getenv("TRAEFIK_API", f"http://127.0.0.1:{os.getenv('TRAEFIK_PORT', '8080')}")
TOKEN = None

def call(method, path, body=None, auth=True, quiet=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(GW + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if auth and TOKEN:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            status, raw, inst = r.status, r.read(), r.headers.get("X-Instance")
    except urllib.error.HTTPError as e:
        status, raw, inst = e.code, e.read(), e.headers.get("X-Instance")
    try:
        payload = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        payload = raw.decode(errors="replace")
    if not quiet:
        print(f"    {method} {path} -> {status}  [instance: {inst}]")
    return status, payload, inst

def show(obj, limit=420):
    s = json.dumps(obj, ensure_ascii=False, default=str)
    print("      " + (s if len(s) <= limit else s[:limit] + " ..."))

def step(title):
    print(f"\n=== {title}")

def registry():
    """Поточний стан реєстру очима gateway: сервери кожного сервісу з etcd."""
    try:
        with urllib.request.urlopen(f"{TRAEFIK}/api/http/services", timeout=5) as r:
            services = json.loads(r.read())
    except Exception as e:
        print(f"  (Traefik API недоступний: {e})")
        return
    print("Сервіси в реєстрі (etcd -> Traefik):")
    for s in sorted(services, key=lambda x: x["name"]):
        if s.get("provider") != "etcd":
            continue
        servers = s.get("serverStatus", {})
        print(f"  {s['name'].split('@')[0]:<22} {len(servers)} інстанс(ів) {list(servers.items())}")

def wait_until(fn, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        res = fn()
        if res:
            return res
        time.sleep(1)
    return None

def balance(n=12):
    step(f"Балансування: {n} запитів до catalog-service через gateway")
    c = Counter(call("GET", "/api/catalog/categories", auth=False, quiet=True)[2] for _ in range(n))
    for inst, k in sorted(c.items()):
        print(f"    інстанс {inst}: {k} запитів")
    if len(c) == 1:
        print("    (запусти з --scale catalog-service=3, щоб побачити розподіл між інстансами)")
        return
    global TOKEN
    step("Клієнтське балансування: Workout -> Catalog (etcd discovery + round-robin), 6 викликів")
    user = f"lb-{int(time.time()) % 100000}"
    call("POST", "/api/users/register", {"username": user, "password": "secret12"}, auth=False, quiet=True)
    TOKEN = call("POST", "/api/users/login", {"username": user, "password": "secret12"}, auth=False, quiet=True)[1]["access_token"]
    sid = call("POST", "/api/workouts/start", quiet=True)[1]["id"]
    c = Counter()
    for _ in range(6):
        _, r, w = call("POST", f"/api/workouts/{sid}/exercises", {"exercise_id": 1}, quiet=True)
        c[r["catalog_instance"]] += 1
    for inst, k in sorted(c.items()):
        print(f"    catalog-інстанс {inst}: {k} викликів від workout-service")
    call("POST", f"/api/workouts/{sid}/pause", quiet=True)

def full():
    global TOKEN
    registry()
    user = f"athlete-{int(time.time()) % 100000}"

    step("1. Реєстрація (sync) + подія user.registered (async)")
    _, u, _ = call("POST", "/api/users/register", {"username": user, "password": "secret12", "weekly_goal_min": 45}, auth=False)
    show(u)

    step("2. Логін -> JWT")
    _, t, _ = call("POST", "/api/users/login", {"username": user, "password": "secret12"}, auth=False)
    TOKEN = t["access_token"]
    show({"access_token": TOKEN[:40] + "...", "token_type": t["token_type"]})

    step("3. Запит без токена (очікуємо 401 від gateway)")
    saved, TOKEN = TOKEN, None
    _, r, _ = call("POST", "/api/workouts/start")
    show(r)
    TOKEN = saved

    step("4. Пошук вправ у каталозі (Catalog -> wger через Anti-Corruption Layer)")
    _, r, _ = call("GET", "/api/catalog/exercises?query=running", auth=False)
    show({"source": r["source"], "items": [(i["id"], i["name"], i["category_name"]) for i in r["items"]]})
    running = r["items"][0]["id"]
    _, r, _ = call("GET", "/api/catalog/exercises?query=stretch", auth=False)
    show({"source": r["source"], "items": [(i["id"], i["name"], i["category_name"]) for i in r["items"]]})
    stretch = r["items"][0]["id"]
    _, r, _ = call("GET", "/api/catalog/exercises?query=plank", auth=False)
    plank = r["items"][0]["id"]

    step("5. План: слоти на зараз, через 20 хв і 6 год тому (Planning -> Catalog синхронно) -> plan.slot-scheduled")
    now = datetime.now(timezone.utc)
    _, r, _ = call("POST", "/api/planning/slots", {"starts_at": now.isoformat(), "duration_min": 30, "exercise_id": running})
    show(r)
    call("POST", "/api/planning/slots", {"starts_at": (now + timedelta(minutes=20)).isoformat(), "duration_min": 45, "exercise_id": plank})
    call("POST", "/api/planning/slots", {"starts_at": (now - timedelta(hours=6)).isoformat(), "duration_min": 30})

    step("6. Старт тренування (таймер) -> workout.started; повторний старт -> 409")
    _, s, _ = call("POST", "/api/workouts/start")
    sid = s["id"]
    show({"id": sid, "status": s["status"]})
    _, r, _ = call("POST", "/api/workouts/start")
    show(r)

    step("7. Додати вправу (Workout -> Catalog синхронно через etcd discovery)")
    _, r, _ = call("POST", f"/api/workouts/{sid}/exercises", {"exercise_id": running})
    show({"exercises": r["exercises"], "catalog_instance": r["catalog_instance"], "workout_instance": r["instance"]})

    step("8. Пауза -> відновлення -> фініш (час паузи не рахується) -> workout.completed")
    time.sleep(3)
    _, r, _ = call("POST", f"/api/workouts/{sid}/pause")
    show({"status": r["status"], "active_sec": r["active_sec"]})
    time.sleep(3)
    _, r, _ = call("POST", f"/api/workouts/{sid}/resume")
    show({"status": r["status"], "active_sec": r["active_sec"]})
    time.sleep(3)
    _, r, _ = call("POST", f"/api/workouts/{sid}/finish")
    show({"status": r["status"], "active_sec": r["active_sec"], "started_at": r["started_at"], "ended_at": r["ended_at"]})

    step("9. Ручні записи: 40 хв розтяжки і 25 хв планки; перетин у часі -> 409")
    base = now - timedelta(minutes=150)
    _, r, _ = call("POST", "/api/workouts/manual", {"started_at": base.isoformat(), "duration_min": 40, "exercise_id": stretch})
    show({"id": r["id"], "source": r["source"], "active_sec": r["active_sec"], "exercises": r["exercises"]})
    _, r, _ = call("POST", "/api/workouts/manual", {"started_at": (base + timedelta(minutes=20)).isoformat(), "duration_min": 30, "exercise_id": plank})
    show(r)
    _, r, _ = call("POST", "/api/workouts/manual", {"started_at": (base + timedelta(minutes=50)).isoformat(), "duration_min": 25, "exercise_id": plank})
    show({"id": r["id"], "active_sec": r["active_sec"], "exercises": r["exercises"]})

    step("10. Слоти плану (Planning споживає workout.completed і scheduler.tick) — чекаємо тік планувальника")

    def slots_settled():
        sl = call("GET", "/api/planning/slots", quiet=True)[1]
        return sl if any(s["status"] == "Missed" for s in sl) and any(s["reminded"] for s in sl) else None
    wait_until(slots_settled, 45)
    _, r, _ = call("GET", "/api/planning/slots")
    show([(s["id"], s["starts_at"][:16], s["status"], s["exercise_name"], "reminded" if s["reminded"] else "") for s in r])

    step("11. Дашборд (зібраний Analytics лише з подій) — eventual consistency")
    wait_until(lambda: (lambda d: d if d["sessions"] >= 3 and (d["plan_adherence"] or {}).get("missed") else None)(
        call("GET", "/api/analytics/dashboard", quiet=True)[1]))
    _, dash, _ = call("GET", "/api/analytics/dashboard")
    show(dash, 800)

    step("12. Сповіщення (Notification Service споживає analytics.goal-reached і plan.reminder-due)")
    wait_until(lambda: len(call("GET", "/api/notifications", quiet=True)[1]) >= 2, 30)
    _, notes, _ = call("GET", "/api/notifications")
    show(notes, 600)

    step("13. Видалення тренування -> workout.deleted -> перерахунок статистики")
    _, r, _ = call("DELETE", f"/api/workouts/{sid}")
    show(r)
    wait_until(lambda: call("GET", "/api/analytics/dashboard", quiet=True)[1]["sessions"] < 3)
    _, d, _ = call("GET", "/api/analytics/dashboard")
    show({"sessions": d["sessions"], "total_min": d["total_min"], "minutes_by_category": d["minutes_by_category"]})

    balance()

def breaker():
    global TOKEN
    user = f"breaker-{int(time.time()) % 100000}"
    call("POST", "/api/users/register", {"username": user, "password": "secret12"}, auth=False, quiet=True)
    TOKEN = call("POST", "/api/users/login", {"username": user, "password": "secret12"}, auth=False, quiet=True)[1]["access_token"]
    _, s, _ = call("POST", "/api/workouts/start", quiet=True)
    step("Circuit breaker: 5 спроб додати вправу (Workout -> Catalog)")
    for i in range(1, 6):
        status, r, _ = call("POST", f"/api/workouts/{s['id']}/exercises", {"exercise_id": 1}, quiet=True)
        info = r.get("detail") if status != 200 else f"OK, вправу додано (catalog_instance={r['catalog_instance']})"
        print(f"    спроба {i}: {status} {info}")
    call("POST", f"/api/workouts/{s['id']}/pause", quiet=True)

def wait_stack(timeout=240, probe="/api/catalog/categories"):
    """Чекає, поки gateway і сервіси підніметься (на повільних машинах / Windows старт довший)."""
    t0 = time.time(); shown = False
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(f"{GW}{probe}", timeout=3) as r:
                if r.status == 200:
                    if shown: print(" готово")
                    time.sleep(3)
                    return
        except urllib.error.HTTPError as e:
            if probe != "/api/catalog/categories" and e.code in (401, 405, 422):
                if shown: print(" готово")
                return
        except Exception:
            pass
        if not shown: print("Чекаю, поки стек стане готовим", end="", flush=True); shown = True
        print(".", end="", flush=True); time.sleep(3)
    sys.exit("Стек не піднявся за %d с: перевір `docker compose ps` і `docker compose logs`" % timeout)

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "full"
    wait_stack(probe="/api/users/register" if mode == "breaker" else "/api/catalog/categories")
    {"full": full, "balance": balance, "breaker": breaker, "registry": registry}[mode]()
