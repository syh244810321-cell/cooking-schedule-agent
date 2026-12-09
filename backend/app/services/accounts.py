"""Stable users; secrets stay hashed. The configured legacy account bootstraps an admin."""
import hmac
import uuid

from fastapi import HTTPException
from sqlalchemy import select

from .. import config
from ..models import AuditLog, User


def audit(db, actor, action, target="", detail=None):
    db.add(AuditLog(actor=actor or "anonymous", action=action, target=str(target), detail=detail or {}))


def ensure_bootstrap(db):
    if not config.AUTH_ENABLED:
        return None
    from ..auth import credential_stamp, validate_config
    validate_config()
    user = db.scalar(select(User).where(User.username == config.AUTH_USERNAME))
    stamp = credential_stamp()
    if user is None:
        user = User(id=str(uuid.uuid4()), username=config.AUTH_USERNAME, name="团队管理员",
                    role="admin", password_hash=config.AUTH_PASSWORD_HASH, bootstrap_stamp=stamp)
        db.add(user)
        db.flush()
    elif user.bootstrap_stamp and not hmac.compare_digest(user.bootstrap_stamp, stamp):
        # Explicit server-side credential rotation, never overwrite a DB password on every login.
        user.password_hash = config.AUTH_PASSWORD_HASH
        user.bootstrap_stamp = stamp
        db.flush()
    return user


def actor(request, admin=False):
    identity = getattr(request.state, "login", None)
    if not config.AUTH_ENABLED or not identity:
        raise HTTPException(403, "此操作需要登录；管理功能需启用账号认证")
    if admin and identity.get("role") != "admin":
        raise HTTPException(403, "此操作仅管理员可用")
    return identity


def public_user(user):
    return {"id": user.id, "username": user.username, "name": user.name,
            "role": user.role, "disabled": user.disabled, "createdAt": user.created_at.isoformat()}
