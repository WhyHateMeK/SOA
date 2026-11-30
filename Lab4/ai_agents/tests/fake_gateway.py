from datetime import datetime, timezone

from fastapi import FastAPI, Header, HTTPException, Request

app = FastAPI()
STATE = {"ex": [{"id": 1, "name": "Plank", "category_code": "strength"}], "workouts": [], "total": 0, "goal": 60}


def auth(a):
    if a != "Bearer tok":
        raise HTTPException(401, "bad token")


@app.post("/api/users/register", status_code=201)
def register():
    return {"id": 1}


@app.post("/api/users/login")
def login():
    return {"access_token": "tok"}


@app.get("/api/catalog/categories")
def cats(authorization: str = Header(None)):
    auth(authorization)
    return [{"code": "cardio", "name": "Кардіо"}, {"code": "strength", "name": "Силові"}]


@app.get("/api/catalog/exercises")
def search(query: str = "", category: str = "", authorization: str = Header(None)):
    auth(authorization)
    return {"items": [e for e in STATE["ex"] if query.lower() in e["name"].lower()]}


@app.post("/api/catalog/exercises", status_code=201)
async def create(req: Request, authorization: str = Header(None)):
    auth(authorization)
    b = await req.json()
    e = {"id": len(STATE["ex"]) + 1, "name": b["name"], "category_code": b["category_code"]}
    STATE["ex"].append(e)
    return e


@app.post("/api/workouts/manual", status_code=202)
async def manual(req: Request, authorization: str = Header(None)):
    auth(authorization)
    b = await req.json()
    STATE["workouts"].append({"id": len(STATE["workouts"]) + 1, "status": "Pending", "active_sec": b["duration_min"] * 60})
    STATE["total"] += b["duration_min"]
    return {"id": len(STATE["workouts"]), "status": "Pending", "saga_id": "s-1"}


@app.get("/api/workouts")
def workouts(authorization: str = Header(None)):
    auth(authorization)
    return STATE["workouts"]


@app.get("/api/analytics/dashboard")
def dash(authorization: str = Header(None)):
    auth(authorization)
    return {"total_min": STATE["total"], "sessions": len(STATE["workouts"]), "minutes_by_category": {},
            "goal": {"target_min": STATE["goal"], "progress_pct": round(STATE["total"] / STATE["goal"] * 100, 1), "status": "Active"}}


@app.put("/api/analytics/goal")
async def goal(req: Request, authorization: str = Header(None)):
    auth(authorization)
    STATE["goal"] = (await req.json())["target_min"]
    return {"target_min": STATE["goal"]}


@app.get("/api/analytics/reports")
def reports(authorization: str = Header(None)):
    auth(authorization)
    return [{"week": "2026-W49", "total_min": STATE["total"]}]
