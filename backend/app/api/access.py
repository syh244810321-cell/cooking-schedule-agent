"""匿名会话访问隔离与排程更新锁。官方五段式接口不要求 Cookie。"""
import hashlib
import secrets
import threading

from fastapi import HTTPException, Request
from sqlalchemy import select

from ..models import Schedule, ScheduleAccess, ScheduleOwner

COOKIE_NAME = "cooking_session"
# 单进程 SQLite/线程保护；MySQL 行锁同时保护多进程部署。
_LOCKS = [threading.RLock() for _ in range(64)]


def schedule_lock(sid: int):
    return _LOCKS[sid % len(_LOCKS)]


def session_token(request: Request) -> str:
    token = request.cookies.get(COOKIE_NAME, "")
    return token if len(token) == 64 and all(c in "0123456789abcdef" for c in token) else secrets.token_hex(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def owned_schedule(sess, sid: int, request: Request, *, lock: bool = False):
    identity = getattr(request.state, "login", None)
    if identity and identity.get("id"):
        query = select(Schedule).join(ScheduleOwner, ScheduleOwner.schedule_id == Schedule.id).where(Schedule.id == sid)
        if identity.get("role") != "admin" or request.method not in ("GET", "HEAD"):
            query = query.where(ScheduleOwner.user_id == identity["id"])
        if lock:
            query = query.with_for_update()
        schedule = sess.scalar(query)
        if schedule is None:
            raise HTTPException(404, "排程不存在或无访问权限")
        return schedule
    token = request.cookies.get(COOKIE_NAME, "")
    if len(token) != 64:
        raise HTTPException(404, "排程不存在或不属于当前会话，请重新生成排程")
    # 归属与排程一次查询；写操作的第一次数据库读取即为锁定读取，
    # 避免 MySQL REPEATABLE READ 在等待行锁前建立过期的进度快照。
    query = (select(Schedule).join(ScheduleAccess, ScheduleAccess.schedule_id == Schedule.id)
             .where(Schedule.id == sid, ScheduleAccess.owner_hash == token_hash(token)))
    if lock:
        query = query.with_for_update()
    sch = sess.scalar(query)
    if sch is None:
        raise HTTPException(404, "排程不存在或不属于当前会话，请重新生成排程")
    return sch
