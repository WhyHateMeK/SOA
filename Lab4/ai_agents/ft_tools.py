import functools
import re
from datetime import datetime, timedelta, timezone

from ft_client import ApiError, FitTimeClient

client = FitTimeClient()

CATEGORIES = {"cardio", "strength", "stretching", "sports", "other"}
FORBIDDEN = re.compile(r"[<>;`$\\]|--|/\*")


def _int(value, name, lo, hi):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} має бути цілим числом")
    if not lo <= n <= hi:
        raise ValueError(f"{name} має бути від {lo} до {hi}")
    return n


def _text(value, name, max_len=80, allow_empty=False):
    s = str(value or "").strip()
    if not s and not allow_empty:
        raise ValueError(f"{name} не може бути порожнім")
    if len(s) > max_len:
        raise ValueError(f"{name} задовгий (максимум {max_len} символів)")
    if FORBIDDEN.search(s):
        raise ValueError(f"{name} містить заборонені символи")
    return s


def _safe(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ValueError as e:
            return {"error": f"некоректний аргумент: {e}"}
        except ApiError as e:
            return {"error": f"API {e.status}: {e.detail}"}
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}
    return wrapper


@_safe
def list_categories() -> dict:
    """Повертає список категорій вправ (code і назва). Коди потрібні для створення власної вправи."""
    return {"categories": client.get("/api/catalog/categories")}


@_safe
def search_exercises(query: str, category: str = "") -> dict:
    """Шукає вправи в каталозі за частиною назви (англійською, наприклад 'plank'). category - необов'язковий код категорії."""
    q = _text(query, "query", 60)
    params = {"query": q}
    if category:
        cat = _text(category, "category", 20).lower()
        if cat not in CATEGORIES:
            raise ValueError(f"category має бути одним із {sorted(CATEGORIES)}")
        params["category"] = cat
    data = client.get("/api/catalog/exercises", **params)
    items = [{"id": e["id"], "name": e["name"], "category": e["category_code"]} for e in data["items"][:10]]
    return {"count": len(data["items"]), "items": items}


@_safe
def create_exercise(name: str, category_code: str) -> dict:
    """Створює власну вправу користувача в каталозі. category_code: cardio, strength, stretching, sports або other."""
    n = _text(name, "name", 80)
    cat = _text(category_code, "category_code", 20).lower()
    if cat not in CATEGORIES:
        raise ValueError(f"category_code має бути одним із {sorted(CATEGORIES)}")
    e = client.post("/api/catalog/exercises", {"name": n, "category_code": cat})
    return {"id": e["id"], "name": e["name"], "category": e["category_code"]}


@_safe
def log_manual_workout(exercise_id: int, duration_min: int, minutes_ago: int = 60) -> dict:
    """Записує вже виконане тренування вручну: id вправи, тривалість у хвилинах (1-720) і скільки хвилин тому воно почалося. Якщо час зайнятий іншим тренуванням, зсувається в минуле."""
    ex = _int(exercise_id, "exercise_id", 1, 10**7)
    dur = _int(duration_min, "duration_min", 1, 720)
    ago = _int(minutes_ago, "minutes_ago", dur, 60 * 24 * 14)
    for attempt in range(12):
        started = (datetime.now(timezone.utc) - timedelta(minutes=ago)).isoformat()
        try:
            r = client.post("/api/workouts/manual", {"started_at": started, "duration_min": dur, "exercise_id": ex})
            break
        except ApiError as e:
            if e.status != 409 or attempt == 11:
                raise
            ago = min(int(ago * 1.6) + dur, 60 * 24 * 14)
    return {"session_id": r.get("id"), "status": r.get("status"), "saga_id": r.get("saga_id")}


@_safe
def start_workout() -> dict:
    """Починає тренування з таймером. Повертає session_id."""
    r = client.post("/api/workouts/start")
    return {"session_id": r["id"], "status": r["status"]}


@_safe
def add_exercise_to_workout(session_id: int, exercise_id: int) -> dict:
    """Додає вправу до активного тренування (потрібні session_id і exercise_id із попередніх викликів)."""
    sid = _int(session_id, "session_id", 1, 10**9)
    ex = _int(exercise_id, "exercise_id", 1, 10**7)
    r = client.post(f"/api/workouts/{sid}/exercises", {"exercise_id": ex})
    return {"session_id": sid, "exercises": [e["exercise_name"] for e in r.get("exercises", [])]}


@_safe
def finish_workout(session_id: int) -> dict:
    """Завершує тренування. Відповідь 202: підтвердження приходить через сагу, тому статус спершу Pending."""
    sid = _int(session_id, "session_id", 1, 10**9)
    r = client.post(f"/api/workouts/{sid}/finish")
    return {"session_id": sid, "status": r.get("status"), "saga_id": r.get("saga_id")}


@_safe
def list_workouts() -> dict:
    """Повертає останні тренування користувача зі статусом і тривалістю."""
    items = client.get("/api/workouts")
    return {"workouts": [{"id": w["id"], "status": w["status"], "active_sec": w.get("active_sec")} for w in items[:10]]}


@_safe
def get_dashboard() -> dict:
    """Повертає дашборд аналітики: хвилини за поточний тиждень, за категоріями, ціль і серію днів."""
    return client.get("/api/analytics/dashboard")


@_safe
def get_reports() -> dict:
    """Повертає тижневі звіти аналітики (за останні тижні): хвилини, виконання цілі."""
    return {"reports": client.get("/api/analytics/reports")}


@_safe
def set_weekly_goal(target_min: int) -> dict:
    """Встановлює ціль на поточний тиждень у хвилинах (10-3000)."""
    n = _int(target_min, "target_min", 10, 3000)
    return client.put("/api/analytics/goal", {"target_min": n})


@_safe
def plan_slot(starts_at: str, duration_min: int, exercise_id: int = 0) -> dict:
    """Планує слот тренування. starts_at у форматі ISO 8601, наприклад 2026-12-01T18:00:00+02:00."""
    try:
        when = datetime.fromisoformat(_text(starts_at, "starts_at", 40))
    except ValueError:
        raise ValueError("starts_at має бути датою ISO 8601")
    dur = _int(duration_min, "duration_min", 5, 720)
    body = {"starts_at": when.isoformat(), "duration_min": dur}
    if exercise_id:
        body["exercise_id"] = _int(exercise_id, "exercise_id", 1, 10**7)
    return client.post("/api/planning/slots", body)


TOOLS = [list_categories, search_exercises, create_exercise, log_manual_workout, start_workout,
         add_exercise_to_workout, finish_workout, list_workouts, get_dashboard, get_reports, set_weekly_goal, plan_slot]
BY_NAME = {t.__name__: t for t in TOOLS}
