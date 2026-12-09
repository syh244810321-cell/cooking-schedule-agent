"""单账号、数据库会话与浏览器接口访问控制。官方排程接口保持公开。"""
import hashlib
import hmac
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from . import config
from .api.access import COOKIE_NAME, token_hash
from .models import LoginSession, User, get_engine

router = APIRouter(tags=["登录"])
_FAILED = {}
_FAILURE_LOCK = threading.Lock()
COOLDOWN_SECONDS = 300


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt),
                            n=32768, r=8, p=3, maxmem=64*1024*1024).hex()
    return f"scrypt$32768$8$3${salt}${digest}"


def validate_config():
    if not config.AUTH_ENABLED:
        return
    parts = config.AUTH_PASSWORD_HASH.split("$")
    try:
        valid = (len(parts) == 6 and parts[:4] == ["scrypt", "32768", "8", "3"]
                 and len(bytes.fromhex(parts[4])) == 16
                 and len(bytes.fromhex(parts[5])) == 64)
    except ValueError:
        valid = False
    if not valid or not config.AUTH_USERNAME or len(config.AUTH_USERNAME) > 128:
        raise RuntimeError("登录配置无效：请设置 AUTH_USERNAME 和有效的 AUTH_PASSWORD_HASH")


def verify_password(password: str, password_hash: str | None = None) -> bool:
    if password_hash is None:
        validate_config()
    parts = (password_hash or config.AUTH_PASSWORD_HASH).split("$")
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(parts[4]),
                            n=32768, r=8, p=3, maxmem=64*1024*1024).hex()
    return hmac.compare_digest(digest, parts[5])


def credential_stamp():
    return token_hash(config.AUTH_USERNAME + ":" + config.AUTH_PASSWORD_HASH)


def valid_session(token: str):
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        return None
    with Session(get_engine()) as db:
        row = db.get(LoginSession, token_hash(token))
        user = db.scalar(select(User).where(User.username == row.username)) if row else None
        if (row and row.expires_at > datetime.now(timezone.utc).replace(tzinfo=None)
                and user and not user.disabled
                and (not user.bootstrap_stamp or hmac.compare_digest(user.bootstrap_stamp, credential_stamp()))
                and hmac.compare_digest(row.credential_stamp, token_hash(user.username + ":" + user.password_hash))):
            return {"id": user.id, "username": user.username, "name": user.name, "role": user.role,
                    "expiresAt": row.expires_at.isoformat() + "Z"}
    return None


class LoginMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if not config.AUTH_ENABLED:
            return await call_next(request)
        path = request.url.path
        official = request.method == "POST" and path in ("/api/plan", "/plan")
        public = official or path in {
            "/login", "/login.js", "/style.css", "/workbench.css", "/workspace.css", "/favicon.ico", "/assets/login-cover.png",
            "/api/auth/login", "/api/auth/logout", "/api/healthz",
            "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json",
        }
        # 浏览器写操作只接受同源 Origin；无 Origin 的脚本通过令牌鉴权。
        origin = request.headers.get("origin")
        if not official and origin and request.method not in ("GET", "HEAD", "OPTIONS"):
            src = urlsplit(origin)
            if (src.scheme, src.netloc) != (request.url.scheme, request.url.netloc):
                return JSONResponse({"detail": "请求来源不匹配，请从本站页面操作"}, status_code=403)
        if not public:
            try:
                session = await run_in_threadpool(valid_session, request.cookies.get(COOKIE_NAME, ""))
            except Exception:
                return JSONResponse({"detail": "登录服务暂不可用，请稍后重试"}, status_code=503)
            if not session:
                if path.startswith("/api/"):
                    return JSONResponse({"detail": "登录已失效，请重新登录"}, status_code=401,
                                        headers={"Cache-Control": "no-store"})
                return RedirectResponse("/login", status_code=303, headers={"Cache-Control": "no-store"})
            request.state.login = session
        response = await call_next(request)
        if path not in ("/style.css", "/login.js", "/favicon.ico"):
            response.headers["Cache-Control"] = "no-store"
        return response


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


@router.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(config.WEB_DIR / "login.html", headers={"Cache-Control": "no-store"})


@router.get("/api/auth/me")
def whoami(request: Request):
    if not config.AUTH_ENABLED:
        return {"enabled": False}
    return {"enabled": True, **request.state.login}


@router.post("/api/auth/login")
def login(body: LoginBody, request: Request, response: Response):
    if not config.AUTH_ENABLED:
        raise HTTPException(409, "本站未启用登录")
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with _FAILURE_LOCK:
        # 限制内存占用；阻止同一来源并发重试越过阈值。
        for key in list(_FAILED):
            if now - _FAILED[key][1] >= COOLDOWN_SECONDS:
                del _FAILED[key]
        if ip in _FAILED and _FAILED[ip][0] >= 5:
            wait = max(1, int(COOLDOWN_SECONDS - (now - _FAILED[ip][1])))
            raise HTTPException(429, "尝试次数过多，请5分钟后重试", headers={"Retry-After": str(wait)})
        if ip not in _FAILED and len(_FAILED) >= 1024:
            raise HTTPException(429, "登录请求较多，请稍后重试", headers={"Retry-After": "60"})
        count = _FAILED.get(ip, (0, now))[0]
        _FAILED[ip] = (count + 1, now)  # 验证成功会清除，失败保留
    from .services.accounts import ensure_bootstrap, audit
    with Session(get_engine()) as db:
        bootstrap = ensure_bootstrap(db)
        db.commit()
        user = db.scalar(select(User).where(User.username == body.username))
        candidate_hash = user.password_hash if user else config.AUTH_PASSWORD_HASH
        correct = verify_password(body.password, candidate_hash)
        if not user or user.disabled or not correct:
            audit(db, "anonymous", "auth.failed", "login")
            db.commit()
            raise HTTPException(401, "账号或密码错误")
        username, password_hash = user.username, user.password_hash
    if not correct:
        raise HTTPException(401, "账号或密码错误")
    with _FAILURE_LOCK:
        _FAILED.pop(ip, None)
    token = secrets.token_hex(32)
    expires = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=config.AUTH_SESSION_SECONDS)
    with Session(get_engine()) as db:
        db.execute(delete(LoginSession).where(LoginSession.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None)))
        old = request.cookies.get(COOKIE_NAME, "")
        if old:
            db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(old)))
        db.add(LoginSession(token_hash=token_hash(token), username=username,
                            credential_stamp=token_hash(username + ":" + password_hash), expires_at=expires))
        audit(db, username, "auth.login", username)
        db.commit()
    response.set_cookie(COOKIE_NAME, token, max_age=config.AUTH_SESSION_SECONDS,
                        httponly=True, samesite="lax", secure=config.SESSION_COOKIE_SECURE, path="/")
    return {"username": username, "expiresAt": expires.isoformat() + "Z"}


@router.post("/api/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE_NAME, "")
    if config.AUTH_ENABLED and token:
        with Session(get_engine()) as db:
            db.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(token)))
            db.commit()
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True,
                           samesite="lax", secure=config.SESSION_COOKIE_SECURE)
    return {"ok": True}
