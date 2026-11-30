"""User Service — контекст User Management: реєстрація, вхід, профіль, перевірка JWT для gateway."""
import hashlib
import os
import secrets
import time

import asyncpg
import jwt
from fastapi import Header, HTTPException, Response
from pydantic import BaseModel, Field

from common import config
from common.app import create_app, ctx
from common.outbox import outbox_add

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'Europe/Kyiv',
    weekly_goal_min INT NOT NULL DEFAULT 150,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""
TOKEN_TTL = 3600

def hash_pw(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${digest}"

def check_pw(password: str, stored: str) -> bool:
    salt, _ = stored.split("$", 1)
    return secrets.compare_digest(hash_pw(password, salt), stored)

app = create_app(SCHEMA)

class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=6)
    timezone: str = "Europe/Kyiv"
    weekly_goal_min: int = Field(default=150, ge=10, le=3000)

class LoginIn(BaseModel):
    username: str
    password: str

@app.post("/api/users/register", status_code=201)
async def register(body: RegisterIn):
    try:
        async with ctx.db.acquire() as c, c.transaction():
            row = await c.fetchrow(
                "INSERT INTO users(username, password_hash, timezone, weekly_goal_min) VALUES($1,$2,$3,$4) "
                "RETURNING id, username, timezone, weekly_goal_min",
                body.username, hash_pw(body.password), body.timezone, body.weekly_goal_min)
            await outbox_add(c, "user.registered", dict(row))
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "username already taken")
    return dict(row)

@app.post("/api/users/login")
async def login(body: LoginIn):
    row = await ctx.db.fetchrow("SELECT id, password_hash FROM users WHERE username=$1", body.username)
    if not row or not check_pw(body.password, row["password_hash"]):
        raise HTTPException(401, "invalid credentials")
    token = jwt.encode({"sub": str(row["id"]), "exp": int(time.time()) + TOKEN_TTL}, config.JWT_SECRET, "HS256")
    return {"access_token": token, "token_type": "bearer", "expires_in": TOKEN_TTL}

@app.get("/api/users/verify")
async def verify(response: Response, authorization: str | None = Header(default=None)):
    """Викликається Traefik (ForwardAuth). 200 + X-User-Id -> запит іде далі, 401 -> відхилено."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    try:
        claims = jwt.decode(authorization[7:], config.JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError as e:
        raise HTTPException(401, f"invalid token: {e}")
    response.headers["X-User-Id"] = claims["sub"]
    return {"ok": True}

@app.get("/api/users/me")
async def me(authorization: str | None = Header(default=None)):
    if not authorization:
        raise HTTPException(401, "missing bearer token")
    try:
        uid = int(jwt.decode(authorization[7:], config.JWT_SECRET, algorithms=["HS256"])["sub"])
    except jwt.PyJWTError:
        raise HTTPException(401, "invalid token")
    row = await ctx.db.fetchrow("SELECT id, username, timezone, weekly_goal_min FROM users WHERE id=$1", uid)
    return dict(row)

class FederatedIn(BaseModel):
    username: str


@app.post("/api/users/federated")
async def federated(body: FederatedIn, x_internal_key: str | None = Header(default=None)):
    """Локальний обліковий запис для користувача Keycloak (викликає лише auth-service)."""
    if x_internal_key != os.getenv("INTERNAL_KEY", "fittime-internal"):
        raise HTTPException(403, "internal endpoint")
    name = f"kc.{body.username}"
    row = await ctx.db.fetchrow("SELECT id FROM users WHERE username=$1", name)
    if not row:
        row = await ctx.db.fetchrow(
            "INSERT INTO users(username, password_hash) VALUES($1,$2) ON CONFLICT (username) DO UPDATE "
            "SET username=EXCLUDED.username RETURNING id", name, "!" + secrets.token_hex(16))
    return {"id": row["id"], "username": name}
