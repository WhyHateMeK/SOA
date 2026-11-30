"""Демонстрація ЛР3: Transactional Outbox / Inbox та SAGA «Завершення тренування».

    python demo_lab3.py success     # 1: успішні саги (ручний запис і таймер)
    python demo_lab3.py dlq         # 2: збій у консьюмері (Analytics) -> DLQ -> компенсація
    python demo_lab3.py timeout     # 3: Analytics зупинено -> таймаут -> компенсація (сам зупиняє/запускає сервіс)
    python demo_lab3.py outbox      # 4: RabbitMQ зупинено -> подія чекає в outbox -> відправлена після запуску
    python demo_lab3.py duplicate   # 5: повторна доставка тієї самої події -> Inbox відсікає дублікат
    python demo_lab3.py all         # усі сценарії по черзі

Потрібні Python 3.10+ і docker compose (скрипт запускати з цієї папки).
Змінні: GATEWAY (http://localhost:8000), RABBIT_API (http://localhost:15672).
"""
import base64
import sys as _s
for _st in (_s.stdout, _s.stderr):
    try: _st.reconfigure(encoding="utf-8", errors="replace")
    except Exception: pass
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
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
RABBIT = os.getenv("RABBIT_API", f"http://127.0.0.1:{os.getenv('RABBIT_PORT', '15672')}")
HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = None

def call(method, path, body=None, quiet=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(GW + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if TOKEN:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    payload = json.loads(raw) if raw else None
    if not quiet:
        print(f"    {method} {path} -> {status}")
    return status, payload

def step(t):
    print(f"\n=== {t}")

def show(obj, limit=300):
    s = json.dumps(obj, ensure_ascii=False, default=str)
    print("      " + (s if len(s) <= limit else s[:limit] + " ..."))

def compose(*args, quiet=False):
    if not quiet:
        print(f"    $ docker compose {' '.join(args)}")
    subprocess.run(["docker", "compose", *args], cwd=HERE, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def psql(db, sql):
    print(f"    $ psql {db}: {sql}")
    out = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "fittime", "-d", db, "-c", sql],
                         cwd=HERE, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    print("\n".join("      " + l for l in out.rstrip().splitlines()))

def wait_until(fn, timeout=20, every=1.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = fn()
        if r:
            return r
        time.sleep(every)
    return None

def login_new(prefix):
    global TOKEN
    TOKEN = None
    user = f"{prefix}-{int(time.time() * 1000) % 1000000}"
    call("POST", "/api/users/register", {"username": user, "password": "secret12", "weekly_goal_min": 60}, quiet=True)
    TOKEN = call("POST", "/api/users/login", {"username": user, "password": "secret12"}, quiet=True)[1]["access_token"]
    print(f"Користувач {user}")

def exercise(q):
    return call("GET", f"/api/catalog/exercises?query={q}", quiet=True)[1]["items"][0]["id"]

def saga(saga_id):
    return call("GET", f"/api/workouts/sagas/{saga_id}", quiet=True)[1]

def wait_saga(saga_id, timeout=20):
    return wait_until(lambda: (lambda s: s if s["state"] != "started" else None)(saga(saga_id)), timeout)

def print_saga(s):
    print(f"    >>> SAGA {s['saga_id'][:8]}  стан: {s['state']}  причина: {s['reason']}")
    t0 = datetime.fromisoformat(s["steps"][0]["at"])
    for st in s["steps"]:
        dt = (datetime.fromisoformat(st["at"]) - t0).total_seconds()
        print(f"        +{dt:5.1f}s  {st['step']}")
    for e in s["outbox"]:
        print(f"        outbox #{e['id']:<4} {e['event_type']:<30} {e['status']:<8} спроб: {e['attempts']}")

def manual(ex_id, minutes_ago, duration):
    start = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return call("POST", "/api/workouts/manual", {"started_at": start.isoformat(), "duration_min": duration, "exercise_id": ex_id})

def timer(ex_id, seconds=6):
    _, s = call("POST", "/api/workouts/start")
    call("POST", f"/api/workouts/{s['id']}/exercises", {"exercise_id": ex_id}, quiet=True)
    time.sleep(seconds)
    return s["id"], call("POST", f"/api/workouts/{s['id']}/finish")

def dashboard():
    _, d = call("GET", "/api/analytics/dashboard", quiet=True)
    return {k: d[k] for k in ("total_min", "sessions", "minutes_by_category", "goal")}

def success():
    print("\n################ Сценарій 1: успішні саги")
    login_new("saga-ok")
    stretch, running = exercise("stretch"), exercise("running")
    step("1.1 Ручний запис 40 хв -> 202 Accepted, тренування Pending, стартує SAGA")
    _, r = manual(stretch, 120, 40)
    show({"id": r["id"], "status": r["status"], "saga_id": r["saga_id"]})
    print_saga(wait_saga(r["saga_id"]))
    _, w = call("GET", "/api/workouts", quiet=True)
    print(f"    статус тренування #{r['id']}: {[x for x in w if x['id'] == r['id']][0]['status']}")
    step("1.2 Тренування з таймером: старт -> 6 с -> фініш -> Pending -> SAGA")
    sid, (_, r) = timer(running)
    show({"id": sid, "status": r["status"], "active_sec": r["active_sec"], "saga_id": r["saga_id"]})
    print_saga(wait_saga(r["saga_id"]))
    st, _ = call("GET", "/api/workouts/current", quiet=True)
    print(f"    GET /api/workouts/current -> {st} (активної сесії більше немає)")
    step("1.3 Дашборд Analytics (лише підтверджені тренування)")
    time.sleep(1)
    show(dashboard(), 500)

def dlq():
    print("\n################ Сценарій 2: збій у консьюмері -> DLQ -> компенсація")
    login_new("saga-dlq")
    stretch, running = exercise("stretch"), exercise("running")
    step("2.1 Вмикаємо fault injection: крок саги в Analytics кидає помилку")
    call("PUT", "/api/analytics/chaos", {"fail_saga_steps": True})
    step("2.2 Ручний запис 30 хв -> Analytics 3 спроби -> reject -> DLQ -> Workout відкочує")
    _, r = manual(stretch, 200, 30)
    print_saga(wait_saga(r["saga_id"]))
    _, w = call("GET", "/api/workouts", quiet=True)
    print(f"    статус ручного запису #{r['id']}: {[x for x in w if x['id'] == r['id']][0]['status']}")
    step("2.3 Таймер: фініш -> DLQ -> компенсація повертає тренування на паузу")
    sid, (_, r) = timer(running)
    print_saga(wait_saga(r["saga_id"]))
    _, cur = call("GET", "/api/workouts/current", quiet=True)
    print(f"    поточне тренування #{cur['id']}: {cur['status']}, active_sec={cur['active_sec']} (час збережено)")
    step("2.4 Вимикаємо збій і завершуємо те саме тренування ще раз -> нова SAGA успішна")
    call("PUT", "/api/analytics/chaos", {"fail_saga_steps": False})
    _, r = call("POST", f"/api/workouts/{sid}/finish")
    print_saga(wait_saga(r["saga_id"]))
    step("2.5 Дашборд: враховано лише підтверджене тренування з таймером")
    time.sleep(1)
    show(dashboard(), 500)

def timeout_():
    print("\n################ Сценарій 3: Analytics недоступний -> таймаут -> компенсація")
    login_new("saga-timeout")
    plank = exercise("plank")
    step("3.1 Зупиняємо analytics-service")
    compose("stop", "analytics-service")
    step("3.2 Ручний запис 25 хв -> SAGA стартує, але підтвердження немає")
    _, r = manual(plank, 300, 25)
    t0 = time.time()
    s = wait_saga(r["saga_id"], timeout=60)
    print(f"    (минуло {time.time() - t0:.0f} с)")
    print_saga(s)
    _, w = call("GET", "/api/workouts", quiet=True)
    print(f"    статус ручного запису #{r['id']}: {[x for x in w if x['id'] == r['id']][0]['status']}")
    step("3.3 Запускаємо analytics-service: пізній крок саги ігнорується або відкочується компенсацією")
    compose("start", "analytics-service")
    time.sleep(8)
    d = wait_until(lambda: (lambda x: x if x["sessions"] == 0 else None)(dashboard()), 30)
    show(d or dashboard(), 500)
    print_saga(saga(r["saga_id"]))
    psql("analytics_db", f"SELECT left(saga_id::text,8) AS saga, reason FROM cancelled_sagas WHERE saga_id='{r['saga_id']}'")

def outbox():
    print("\n################ Сценарій 4: брокер недоступний -> подія чекає в outbox")
    login_new("outbox")
    running = exercise("running")
    step("4.1 Зупиняємо RabbitMQ")
    compose("stop", "rabbitmq")
    step("4.2 Старт тренування працює без брокера: сесія + подія workout.started в одній транзакції")
    _, s = call("POST", "/api/workouts/start")
    show({"id": s["id"], "status": s["status"]})
    for i in range(2):
        time.sleep(4)
        _, ev = call("GET", "/api/workouts/outbox/recent?limit=1", quiet=True)
        e = ev[0]
        print(f"    outbox #{e['id']} {e['event_type']}: {e['status']}, спроб {e['attempts']}, помилка: {(e['last_error'] or '')[:60]}")
    step("4.3 Запускаємо RabbitMQ -> dispatcher сам відправляє накопичену подію")
    compose("start", "rabbitmq")
    e = wait_until(lambda: (lambda x: x if x["status"] == "sent" else None)(
        call("GET", "/api/workouts/outbox/recent?limit=1", quiet=True)[1][0]), 90, 2)
    print(f"    outbox #{e['id']} {e['event_type']}: {e['status']}, спроб {e['attempts']}")
    step("4.4 Після відновлення брокера SAGA працює як звичайно (споживачі перепідписались)")
    call("POST", f"/api/workouts/{s['id']}/exercises", {"exercise_id": running}, quiet=True)
    _, r = call("POST", f"/api/workouts/{s['id']}/finish")
    print_saga(wait_saga(r["saga_id"], 40))

def rabbit_publish(routing_key, body):
    auth = base64.b64encode(b"fittime:fittime").decode()
    req = urllib.request.Request(f"{RABBIT}/api/exchanges/%2F/fittime.events/publish", method="POST",
                                 data=json.dumps({"properties": {"content_type": "application/json"},
                                                  "routing_key": routing_key, "payload": json.dumps(body),
                                                  "payload_encoding": "string"}).encode())
    req.add_header("Authorization", f"Basic {auth}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())

def duplicate():
    print("\n################ Сценарій 5: дублікат повідомлення -> Inbox")
    login_new("inbox")
    stretch = exercise("stretch")
    _, r = manual(stretch, 400, 20)
    s = wait_saga(r["saga_id"])
    print_saga(s)
    before = dashboard()
    step("5.1 Публікуємо в RabbitMQ ту саму подію workout.completion-requested ще раз (той самий event_id)")
    ev = [e for e in s["outbox"] if e["event_type"] == "workout.completion-requested"][0]
    env = {"event_id": ev["event_id"], "type": ev["event_type"], "occurred_at": time.time(),
           "producer": "demo-redelivery", "saga_id": s["saga_id"], "payload": ev["payload"]}
    print(f"    routed: {rabbit_publish(ev['event_type'], env)['routed']}")
    time.sleep(2)
    after = dashboard()
    print(f"    хвилин до: {before['total_min']}, після: {after['total_min']} — повторно не враховано")
    psql("analytics_db", f"SELECT event_type, status, duplicates FROM inbox WHERE message_id='{ev['event_id']}'")

def wait_stack(timeout=240):
    """Чекає, поки gateway і сервіси підніметься (на повільних машинах / Windows старт довший)."""
    t0 = time.time(); shown = False
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(f"{GW}/api/catalog/categories", timeout=3) as r:
                if r.status == 200:
                    if shown: print(" готово")
                    time.sleep(3)
                    return
        except Exception:
            pass
        if not shown: print("Чекаю, поки стек стане готовим", end="", flush=True); shown = True
        print(".", end="", flush=True); time.sleep(3)
    sys.exit("Стек не піднявся за %d с: перевір `docker compose ps` і `docker compose logs`" % timeout)

if __name__ == "__main__":
    wait_stack()
    mode = sys.argv[1] if len(sys.argv) > 1 else "success"
    modes = {"success": success, "dlq": dlq, "timeout": timeout_, "outbox": outbox, "duplicate": duplicate}
    for m in (modes if mode == "all" else [mode]):
        modes[m]()
