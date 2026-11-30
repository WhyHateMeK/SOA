"""Auth Service — вхід через Keycloak (OAuth2 Authorization Code), перевірка JWT і скоупів для gateway."""
import hashlib
import hmac
import os
import time
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import Header, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from common import config
from common.app import create_app
from common.log import get_logger
from common.registry import Etcd

log = get_logger()

KC_PUBLIC = os.getenv("KC_PUBLIC_URL", "http://localhost:8081")
KC_INTERNAL = os.getenv("KC_INTERNAL_URL", "http://keycloak:8080")
REALM = os.getenv("KC_REALM", "fittime")
CLIENT_ID = os.getenv("KC_CLIENT_ID", "fittime-web")
CLIENT_SECRET = os.getenv("KC_CLIENT_SECRET", "fittime-web-secret")
REDIRECT_URI = os.getenv("REDIRECT_URI", "http://localhost:8000/api/auth/callback")
ISSUER = f"{KC_PUBLIC}/realms/{REALM}"
OIDC = f"/realms/{REALM}/protocol/openid-connect"
INTERNAL_KEY = os.getenv("INTERNAL_KEY", "fittime-internal")
USER_SERVICE = os.getenv("USER_SERVICE_URL", "http://user-service:8000")
ALLOWED_ORIGINS = os.getenv("CORS_ORIGINS", "https://cad.kpi.ua").split(",")
VERIFY_URL = os.getenv("AUTH_VERIFY_URL", "http://auth-service:8000/api/auth/verify")

ALL_SCOPES = ["workouts:read", "workouts:write", "planning:read", "planning:write",
              "analytics:read", "catalog:write", "notifications:read"]

# префікс шляху -> ресурс; для читання (GET/HEAD) потрібен <ресурс>:read, для решти <ресурс>:write
RESOURCES = {
    "/api/workouts": "workouts",
    "/api/planning": "planning",
    "/api/analytics": "analytics",
    "/api/catalog": "catalog",
    "/api/notifications": "notifications",
}

jwks = jwt.PyJWKClient(f"{KC_INTERNAL}{OIDC}/certs", cache_keys=True, lifespan=300)
local_ids: dict[str, int] = {}


async def register_gateway_config():
    etcd = Etcd()
    auth = "traefik/http/middlewares/jwt-auth/forwardAuth"
    await etcd.put(f"{auth}/address", VERIFY_URL)
    await etcd.put(f"{auth}/authResponseHeaders/0", "X-User-Id")
    await etcd.put(f"{auth}/authResponseHeaders/1", "X-Scopes")
    cors = "traefik/http/middlewares/cors/headers"
    for i, origin in enumerate(ALLOWED_ORIGINS):
        await etcd.put(f"{cors}/accessControlAllowOriginList/{i}", origin.strip())
    for i, method in enumerate(["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]):
        await etcd.put(f"{cors}/accessControlAllowMethods/{i}", method)
    for i, header in enumerate(["Authorization", "Content-Type"]):
        await etcd.put(f"{cors}/accessControlAllowHeaders/{i}", header)
    await etcd.put(f"{cors}/accessControlMaxAge", "600")
    await etcd.put(f"{cors}/addVaryHeader", "true")


app = create_app(on_start=register_gateway_config, use_bus=False)


def sign_state(ts: str) -> str:
    return hmac.new(config.JWT_SECRET.encode(), ts.encode(), hashlib.sha256).hexdigest()[:24]


@app.get("/api/auth/login")
async def login(scope: str = " ".join(ALL_SCOPES)):
    ts = str(int(time.time()))
    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": f"openid {scope}",
        "state": f"{ts}.{sign_state(ts)}",
    }
    return RedirectResponse(f"{KC_PUBLIC}{OIDC}/auth?{urlencode(params)}")


@app.get("/api/auth/callback")
async def callback(code: str, state: str):
    ts, _, sig = state.partition(".")
    if not hmac.compare_digest(sig, sign_state(ts)) or time.time() - int(ts) > 600:
        raise HTTPException(400, "invalid state")
    async with httpx.AsyncClient(timeout=10) as http:
        r = await http.post(f"{KC_INTERNAL}{OIDC}/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET})
    if r.status_code != 200:
        raise HTTPException(400, f"token exchange failed: {r.text}")
    tok = r.json()
    claims = jwt.decode(tok["access_token"], options={"verify_signature": False})
    return {"access_token": tok["access_token"], "token_type": "Bearer", "expires_in": tok["expires_in"],
            "scope": tok.get("scope"), "user": claims.get("preferred_username")}


async def local_user_id(claims: dict) -> int:
    sub = claims["sub"]
    if sub not in local_ids:
        name = claims.get("preferred_username") or sub
        async with httpx.AsyncClient(timeout=5) as http:
            r = await http.post(f"{USER_SERVICE}/api/users/federated", json={"username": name},
                                headers={"X-Internal-Key": INTERNAL_KEY})
        r.raise_for_status()
        local_ids[sub] = r.json()["id"]
    return local_ids[sub]


def required_scope(path: str, method: str) -> str | None:
    for prefix, resource in RESOURCES.items():
        if path.startswith(prefix):
            return f"{resource}:{'read' if method in ('GET', 'HEAD') else 'write'}"
    return None


def reject(status: int, error: str, description: str) -> JSONResponse:
    challenge = f'Bearer error="{error}", error_description="{description}"'
    return JSONResponse({"error": error, "detail": description}, status_code=status,
                        headers={"WWW-Authenticate": challenge})


@app.get("/api/auth/verify")
async def verify(request: Request, authorization: str | None = Header(default=None)):
    """ForwardAuth: Traefik передає сюди оригінальні метод і шлях у X-Forwarded-*."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return reject(401, "invalid_request", "missing bearer token")
    token = authorization[7:]
    method = request.headers.get("x-forwarded-method", "GET").upper()
    path = request.headers.get("x-forwarded-uri", "/").split("?")[0]
    try:
        alg = jwt.get_unverified_header(token).get("alg")
        if alg == "HS256":  # токени з ЛР2–4 (user-service) лишаються робочими
            claims = jwt.decode(token, config.JWT_SECRET, algorithms=["HS256"])
            return JSONResponse({"ok": True}, headers={"X-User-Id": claims["sub"], "X-Scopes": "legacy"})
        key = jwks.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], issuer=ISSUER, options={"verify_aud": False})
    except jwt.PyJWTError as e:
        return reject(401, "invalid_token", str(e))
    except Exception as e:
        log.warning("jwks unavailable: %s", e)
        return reject(401, "invalid_token", "cannot verify token")
    if claims.get("azp") != CLIENT_ID:
        return reject(401, "invalid_token", "token issued for another client")
    granted = set(claims.get("scope", "").split())
    need = required_scope(path, method)
    if need and need not in granted:
        log.info("403 %s %s: need %s, have %s", method, path, need, sorted(granted))
        return reject(403, "insufficient_scope", f"scope {need} required")
    uid = await local_user_id(claims)
    return JSONResponse({"ok": True}, headers={"X-User-Id": str(uid), "X-Scopes": " ".join(sorted(granted))})
