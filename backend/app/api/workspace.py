"""Account-owned history, immutable candidates and optimistic apply."""
from datetime import date
from math import isfinite

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Text, cast, func, or_, select
from sqlalchemy.orm import Session

from ..models import PlanRevision, Schedule, ScheduleAccess, ScheduleOwner, ScheduleState, User, get_engine
from ..services.accounts import actor, audit
from ..services.workspace import (append_revision, apply_revision, assert_base, ensure_history,
                                  revision_view, web_settings)
from .access import COOKIE_NAME, owned_schedule, schedule_lock, token_hash

router = APIRouter(prefix="/api", tags=["计划工作区"])


@router.get("/schedules")
def history(request: Request, q: str = "", owner: str = "", since: date | None = None,
            until: date | None = None, page: int = 1):
    identity = getattr(request.state, "login", {})
    query = select(Schedule.id, Schedule.created_at, Schedule.request_json, Schedule.metrics_json,
                   ScheduleOwner.user_id, User.username).outerjoin(
        ScheduleOwner, ScheduleOwner.schedule_id == Schedule.id).outerjoin(User, User.id == ScheduleOwner.user_id)
    if identity:
        if identity.get("role") != "admin":
            query = query.where(ScheduleOwner.user_id == identity["id"])
        elif owner:
            query = query.where(User.username == owner)
        else:
            query = query.where(ScheduleOwner.user_id.is_not(None))
    else:
        token = request.cookies.get(COOKIE_NAME, "")
        query = query.join(ScheduleAccess, ScheduleAccess.schedule_id == Schedule.id).where(ScheduleAccess.owner_hash == token_hash(token))
    if since:
        query = query.where(Schedule.created_at >= since)
    if until:
        from datetime import timedelta
        query = query.where(Schedule.created_at < until + timedelta(days=1))
    if q:
        import json
        # SQLite JSON text may use escaped CJK; MySQL JSON text uses Unicode.
        value = cast(Schedule.request_json, Text)
        query = query.where(or_(value.contains(q, autoescape=True),
                               value.contains(json.dumps(q, ensure_ascii=True)[1:-1], autoescape=True)))
    with Session(get_engine()) as db:
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        offset = (max(page, 1) - 1) * 20
        rows = db.execute(query.order_by(Schedule.id.desc()).offset(offset).limit(20)).all()
        return {"total": total, "page": max(page, 1), "items": [{"id": row.id, "owner": row.username or "当前浏览器",
            "names": [r["name"] for r in row.request_json], "createdAt": row.created_at.isoformat(),
            "metrics": row.metrics_json, "readOnly": bool(identity and row.user_id != identity.get("id"))}
            for row in rows]}


@router.get("/workspace/defaults")
def defaults():
    return web_settings()


@router.get("/schedules/{sid}/revisions/{rid}")
def read_revision(sid: int, rid: int, request: Request):
    with Session(get_engine()) as db:
        schedule = owned_schedule(db, sid, request)
        revision = db.get(PlanRevision, rid)
        if not revision or revision.schedule_id != sid:
            raise HTTPException(404, "版本不存在")
        state = ensure_history(db, schedule)
        return {**revision_view(revision, state.active_revision), "payload": revision.payload}


class PreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseRevision: int = Field(gt=0)
    progressVersion: int = Field(ge=0)
    kind: str
    data: dict = Field(default_factory=dict)


@router.post("/schedules/{sid}/preview")
def preview(sid: int, body: PreviewBody, request: Request):
    from ..services.changes import TITLES, generate_candidate
    # Solve outside the DB/row lock; recheck the snapshot before saving the candidate.
    with schedule_lock(sid), Session(get_engine()) as db:
        schedule = owned_schedule(db, sid, request, lock=True)
        state = ensure_history(db, schedule)
        assert_base(state, body.baseRevision, body.progressVersion)
        db.commit()
        try:
            payload = generate_candidate(db, schedule, state, body.kind, body.data)
        except RuntimeError as exc:
            raise HTTPException(422, str(exc)) from exc
    with schedule_lock(sid), Session(get_engine()) as db:
        schedule = owned_schedule(db, sid, request, lock=True)
        state = ensure_history(db, schedule)
        assert_base(state, body.baseRevision, body.progressVersion)
        revision = append_revision(db, schedule, state, payload, body.kind, TITLES[body.kind])
        from .extend import _diff
        response = {**revision_view(revision, state.active_revision), "payload": revision.payload,
                    "diff": _diff(schedule.gantt_json, payload["gantt"])}
        audit(db, getattr(request.state, "login", {}).get("username"), "plan.preview", sid,
              {"revision": revision.id, "kind": body.kind})
        db.commit()
        return response


class ApplyBody(BaseModel):
    revisionId: int = Field(gt=0)


@router.post("/schedules/{sid}/apply")
def apply(sid: int, body: ApplyBody, request: Request):
    with schedule_lock(sid), Session(get_engine()) as db:
        schedule = owned_schedule(db, sid, request, lock=True)
        state = ensure_history(db, schedule)
        revision = db.get(PlanRevision, body.revisionId)
        if not revision or revision.schedule_id != sid:
            raise HTTPException(404, "版本不存在")
        if revision.id == state.active_revision:
            return {"activeRevision": state.active_revision, "progressVersion": state.progress_version}
        apply_revision(db, schedule, state, revision, getattr(request.state, "login", {}).get("username"))
        db.commit()
        return {"activeRevision": state.active_revision, "progressVersion": state.progress_version}


class ClockBody(BaseModel):
    baseRevision: int
    progressVersion: int
    elapsed: float = Field(ge=0, le=10080)
    advanceReady: bool = False


@router.put("/schedules/{sid}/execution")
def save_execution(sid: int, body: ClockBody, request: Request):
    with schedule_lock(sid), Session(get_engine()) as db:
        schedule = owned_schedule(db, sid, request, lock=True)
        state = ensure_history(db, schedule)
        assert_base(state, body.baseRevision, body.progressVersion)
        if not isfinite(body.elapsed) or body.elapsed < state.elapsed or body.elapsed > schedule.gantt_json["makespan"]:
            raise HTTPException(422, "演示时钟不能倒退或超出计划终点")
        if body.elapsed > 0 and schedule.gantt_json.get("advancePreparation") and not body.advanceReady:
            raise HTTPException(422, "请先确认计时前准备")
        if body.elapsed != state.elapsed or body.advanceReady != state.advance_ready:
            state.elapsed = body.elapsed
            state.advance_ready = body.advanceReady
            state.progress_version += 1
        db.commit()
        return {"activeRevision": state.active_revision, "progressVersion": state.progress_version,
                "elapsed": state.elapsed, "advanceReady": state.advance_ready}


def export_revision(db, schedule, revision_id=None):
    state = ensure_history(db, schedule)
    revision = db.get(PlanRevision, state.active_revision if revision_id is None else revision_id)
    if not revision or revision.schedule_id != schedule.id:
        raise HTTPException(404, "版本不存在")
    return state, revision


@router.get("/schedules/{sid}/export")
def export(sid: int, request: Request, revisionId: int | None = None):
    with Session(get_engine()) as db:
        schedule = owned_schedule(db, sid, request)
        state, revision = export_revision(db, schedule, revisionId)
        payload = revision.payload
        response = {"scheduleId": sid, "revision": revision_view(revision, state.active_revision),
                    "plan": payload["plan"], "gantt": payload["gantt"],
                    "metrics": payload["metrics"]}
        db.commit()
        return response


@router.get("/schedules/{sid}/print", response_class=HTMLResponse)
def print_plan(sid: int, request: Request, revisionId: int | None = None, download: bool = False):
    from urllib.parse import quote
    from ..services.printable_plan import render_print_plan
    from .extend import _progress_state
    with Session(get_engine()) as db:
        schedule = owned_schedule(db, sid, request)
        state, revision = export_revision(db, schedule, revisionId)
        active = revision.id == state.active_revision
        progress = _progress_state(db, sid, schedule.gantt_json) if active else {}
        document = render_print_plan(sid, revision, revision.payload, active=active,
            done_ids=progress.get("done", []), elapsed=state.elapsed, download=download)
        headers = {"Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff",
                   "Referrer-Policy":"no-referrer", "Content-Security-Policy":
                   "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"}
        if download:
            filename = quote(f"烹饪计划-{sid}-V{revision.number}.html")
            headers["Content-Disposition"] = f"attachment; filename=cooking-plan-{sid}-v{revision.number}.html; filename*=UTF-8''{filename}"
        db.commit()
        return HTMLResponse(document, headers=headers)
