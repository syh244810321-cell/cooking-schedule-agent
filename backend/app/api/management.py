"""Small-team administration. No shell execution or secret-value endpoints."""
import threading
import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import hash_password, verify_password
from ..models import AuditLog, ConfigHead, ConfigRevision, LoginSession, User, get_engine
from ..services.accounts import actor, audit, public_user
from ..services.workspace import web_settings

router = APIRouter(prefix="/api", tags=["系统管理"])
_USER_LOCK = threading.RLock()


class CreateUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=100)
    role: str = Field(default="member", pattern="^(admin|member)$")
    password: str = Field(min_length=12, max_length=256)


class EditUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    role: str | None = Field(default=None, pattern="^(admin|member)$")
    disabled: bool | None = None
    password: str | None = Field(default=None, min_length=12, max_length=256)


@router.get("/admin/users")
def users(request: Request):
    actor(request, admin=True)
    with Session(get_engine()) as db:
        return [public_user(user) for user in db.scalars(select(User).order_by(User.created_at))]


@router.post("/admin/users")
def create_user(body: CreateUser, request: Request):
    identity = actor(request, admin=True)
    with Session(get_engine()) as db:
        user = User(id=str(uuid.uuid4()), username=body.username, name=body.name.strip() or body.username,
                    role=body.role, password_hash=hash_password(body.password))
        db.add(user)
        audit(db, identity["username"], "user.create", user.username, {"role": user.role})
        try:
            db.commit()
        except IntegrityError as exc:
            raise HTTPException(409, "用户名已存在") from exc
        return public_user(user)


@router.patch("/admin/users/{uid}")
def edit_user(uid: str, body: EditUser, request: Request):
    identity = actor(request, admin=True)
    with _USER_LOCK, Session(get_engine()) as db:
        # Serialize changes affecting the last enabled administrator across MySQL workers.
        list(db.scalars(select(User).where(User.role == "admin").with_for_update()))
        user = db.get(User, uid)
        if user is None:
            raise HTTPException(404, "账号不存在")
        if uid == identity["id"] and (body.disabled is True or body.role == "member"):
            raise HTTPException(422, "不能停用或降级当前管理员账号")
        admins = list(db.scalars(select(User).where(User.role == "admin", User.disabled.is_(False))))
        if user.role == "admin" and not user.disabled and len(admins) <= 1 and (body.disabled is True or body.role == "member"):
            raise HTTPException(422, "必须保留至少一名可登录管理员")
        changed = body.model_dump(exclude_none=True)
        for key, value in changed.items():
            if key == "password":
                user.password_hash = hash_password(value)
            else:
                setattr(user, key, value)
        if any(key in changed for key in ("password", "disabled", "role")):
            db.execute(delete(LoginSession).where(LoginSession.username == user.username))
        audit(db, identity["username"], "user.update", user.username, {"fields": list(changed)})
        db.commit()
        return public_user(user)


class PasswordChange(BaseModel):
    current: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=12, max_length=256)


@router.post("/auth/password")
def change_password(body: PasswordChange, request: Request):
    identity = actor(request)
    with Session(get_engine()) as db:
        user = db.get(User, identity["id"])
        if not user or not verify_password(body.current, user.password_hash):
            raise HTTPException(422, "当前密码不正确")
        user.password_hash = hash_password(body.password)
        db.execute(delete(LoginSession).where(LoginSession.username == user.username))
        audit(db, user.username, "auth.password", user.username)
        db.commit()
    return {"ok": True, "message": "密码已更新，请重新登录"}


class WorkspaceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    burners: int = Field(ge=1, le=4)
    steamer_layers: int = Field(ge=1, le=8)
    oven_layers: int = Field(ge=1, le=8)
    fridge: int = Field(ge=1, le=20)
    shared_steam: bool
    oven_preheat_min: int = Field(ge=1, le=60)
    solver_time_limit_s: float = Field(ge=.1, le=5)
    phase2_slack_min: int = Field(ge=0, le=5)
    operator_count: int = Field(default=1, ge=1, le=4, strict=True)
    human_detail: bool = False


class PublishSettings(BaseModel):
    baseVersion: int = Field(ge=0)
    values: WorkspaceSettings
    note: str = Field(min_length=1, max_length=300)


@router.get("/admin/config")
def settings(request: Request):
    actor(request, admin=True)
    with Session(get_engine()) as db:
        revisions = db.scalars(select(ConfigRevision).order_by(ConfigRevision.id.desc()).limit(30)).all()
        return {**web_settings(db), "history": [{"id": r.id, "values": r.payload, "note": r.note,
                "actor": r.actor, "createdAt": r.created_at.isoformat()} for r in revisions],
                "officialPolicy": "官方测评参数由服务器独立配置；网页发布不改变其接口或默认参数"}


@router.post("/admin/config")
def publish_settings(body: PublishSettings, request: Request):
    identity = actor(request, admin=True)
    with Session(get_engine()) as db:
        revision = ConfigRevision(payload=body.values.model_dump(), note=body.note.strip(), actor=identity["username"])
        if not revision.note:
            raise HTTPException(422, "请填写变更说明")
        db.add(revision)
        db.flush()
        applied = db.execute(update(ConfigHead).where(ConfigHead.id == 1, ConfigHead.revision_id == body.baseVersion)
                             .values(revision_id=revision.id))
        if applied.rowcount != 1:
            raise HTTPException(409, "配置已被其他管理员更新，请刷新后重试")
        audit(db, identity["username"], "config.publish", revision.id, {"note": revision.note})
        db.commit()
        return web_settings(db)


@router.get("/admin/audit")
def audit_history(request: Request, q: str = "", action: str = "", page: int = 1):
    actor(request, admin=True)
    with Session(get_engine()) as db:
        query = select(AuditLog)
        if q:
            query = query.where(AuditLog.actor.contains(q, autoescape=True))
        if action:
            query = query.where(AuditLog.action.contains(action, autoescape=True))
        rows = db.scalars(query.order_by(AuditLog.id.desc()).offset((max(page, 1) - 1) * 40).limit(41)).all()
        return {"page": max(page, 1), "hasMore": len(rows) > 40,
                "items": [{"id": r.id, "actor": r.actor, "action": r.action, "target": r.target,
                           "detail": r.detail, "createdAt": r.created_at.isoformat()} for r in rows[:40]]}


@router.get("/admin/status")
def runtime_status(request: Request):
    actor(request, admin=True)
    from ..agent import llm_client
    from ..rag import chroma_store
    from .plan import metrics_snapshot
    checks = {}
    try:
        with Session(get_engine()) as db:
            db.execute(text("SELECT 1"))
        checks["database"] = {"status": "ready"}
    except Exception:
        checks["database"] = {"status": "unavailable"}
    try:
        checks["rag"] = {"status": "ready", "collections": chroma_store.counts()}
    except Exception:
        checks["rag"] = {"status": "unavailable"}
    checks["llm"] = {**llm_client.status(), "localAvailable": llm_client._probe_ollama(),
        "policy": "auto优先已配置云端，否则探测本地Qwen；调用失败重试后保留规则结果，不声称自动三级切换"}
    checks["metrics"] = metrics_snapshot()
    checks["rules"] = {"status": "ready", "timing": "长时提前准备排除；执行前确认"}
    return checks
