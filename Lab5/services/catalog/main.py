"""Catalog Service — контекст Exercise Catalog (Open Host Service для Workout і Planning)."""
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from common import config
from common.app import create_app, ctx, user_id
from acl import WgerAcl

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
    code TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS category_mapping (
    external_category TEXT PRIMARY KEY, category_code TEXT NOT NULL REFERENCES categories(code)
);
CREATE TABLE IF NOT EXISTS exercises (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(name) > 0),
    category_code TEXT NOT NULL REFERENCES categories(code),
    muscle_groups TEXT[] NOT NULL DEFAULT '{}',
    equipment TEXT[] NOT NULL DEFAULT '{}',
    source TEXT NOT NULL,
    external_id TEXT,
    owner_id INT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source, external_id)
);
INSERT INTO categories VALUES
  ('cardio','Кардіо','Біг, велосипед, скакалка, веслування'),
  ('strength','Силові','Вправи з вагою власного тіла та обтяженнями'),
  ('stretching','Розтяжка','Вправи на гнучкість'),
  ('sports','Ігрові види','Футбол, баскетбол, теніс тощо'),
  ('other','Інше','Активність без визначеної категорії')
ON CONFLICT DO NOTHING;
INSERT INTO category_mapping VALUES
  ('Cardio','cardio'),('Abs','strength'),('Arms','strength'),('Back','strength'),
  ('Calves','strength'),('Chest','strength'),('Legs','strength'),('Shoulders','strength')
ON CONFLICT DO NOTHING;
"""

app = create_app(SCHEMA, use_bus=False)

COLS = "e.id, e.name, e.category_code, c.name AS category_name, e.muscle_groups, e.equipment, e.source, e.external_id"

async def _acl() -> WgerAcl:
    rows = await ctx.db.fetch("SELECT external_category, category_code FROM category_mapping")
    return WgerAcl({r["external_category"]: r["category_code"] for r in rows})

@app.get("/api/catalog/categories")
async def categories():
    return [dict(r) for r in await ctx.db.fetch("SELECT * FROM categories ORDER BY code")]

@app.get("/api/catalog/exercises")
async def search(query: str = "", category: str | None = None):
    sql = f"SELECT {COLS} FROM exercises e JOIN categories c ON c.code=e.category_code WHERE e.name ILIKE $1 AND e.owner_id IS NULL"
    args = [f"%{query}%"]
    if category:
        sql += " AND e.category_code=$2"
        args.append(category)
    rows = await ctx.db.fetch(sql + " ORDER BY e.name", *args)
    source = "local"
    if not rows and query:
        drafts, source = await (await _acl()).search(query)
        for d in drafts:
            await ctx.db.execute(
                "INSERT INTO exercises(name, category_code, muscle_groups, equipment, source, external_id) "
                "VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT (source, external_id) DO NOTHING",
                d.name, d.category_code, d.muscle_groups, d.equipment, d.source, d.external_id)
        rows = await ctx.db.fetch(sql + " ORDER BY e.name", *args)
    return {"source": source, "instance": config.INSTANCE_ID, "items": [dict(r) for r in rows]}

@app.get("/api/catalog/exercises/{exercise_id}")
async def get_exercise(exercise_id: int):
    row = await ctx.db.fetchrow(f"SELECT {COLS} FROM exercises e JOIN categories c ON c.code=e.category_code WHERE e.id=$1", exercise_id)
    if not row:
        raise HTTPException(404, "exercise not found")
    return {**dict(row), "instance": config.INSTANCE_ID}

class CustomExerciseIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    category_code: str

@app.post("/api/catalog/exercises", status_code=201)
async def create_custom(body: CustomExerciseIn, uid: int = Depends(user_id)):
    if not await ctx.db.fetchval("SELECT 1 FROM categories WHERE code=$1", body.category_code):
        raise HTTPException(422, "unknown category")
    row = await ctx.db.fetchrow(
        "INSERT INTO exercises(name, category_code, source, owner_id) VALUES($1,$2,'custom',$3) RETURNING id",
        body.name, body.category_code, uid)
    return await get_exercise(row["id"])
