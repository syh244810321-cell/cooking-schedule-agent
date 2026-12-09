"""Versioned cooking workspace. Existing Schedule rows remain the compatibility projection."""
import copy
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import config
from ..models import (ConfigHead, ConfigRevision, LoginSession, Notification, PlanRevision,
                      Schedule, ScheduleAccess, ScheduleOwner, ScheduleState, SchemaMigration, get_engine)
from .accounts import audit, ensure_bootstrap


def default_settings():
    from ..scheduler.model import _default_device_cfg
    return {**_default_device_cfg(), "oven_preheat_min": config.OVEN_PREHEAT_MIN,
            "solver_time_limit_s": config.SOLVER_TIME_LIMIT_S, "phase2_slack_min": 0, "operator_count": 1, "human_detail": False}


def web_settings(db=None):
    if db is None:
        with Session(get_engine()) as session:
            return web_settings(session)
    head = db.get(ConfigHead, 1)
    revision = db.get(ConfigRevision, head.revision_id) if head else None
    return {"version": revision.id if revision else 0,
            "values": {**default_settings(), **copy.deepcopy(revision.payload)} if revision else default_settings()}


def longest_human(tasks):
    from ..schemas import SolvedTask
    people = {}
    for value in tasks:
        task = SolvedTask.model_validate(value)
        people.setdefault(task.operator_id or 1, []).extend(task.human_intervals())
    longest = 0
    for spans in people.values():
        merged = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]: merged[-1][1] = max(end, merged[-1][1])
            else: merged.append([start, end])
        longest = max(longest, max((end-start for start,end in merged), default=0))
    return longest


def snapshot(db, schedule, parsed_snapshot=None):
    notes = db.scalars(select(Notification).where(Notification.schedule_id == schedule.id)
                       .order_by(Notification.offset_min)).all()
    return copy.deepcopy({"plan": schedule.plan_json, "gantt": schedule.gantt_json,
        "result": schedule.result_json, "metrics": schedule.metrics_json,
        "request": schedule.request_json, "startClock": schedule.start_clock,
        "parsedSnapshot": parsed_snapshot or [],
        "notifications": [{"offset_min": n.offset_min, "level": n.level,
                           "title": n.title, "message": n.message} for n in notes]})


def ensure_history(db, schedule, *, owner_id=None, parsed_snapshot=None, source="migrated"):
    if owner_id and db.get(ScheduleOwner, schedule.id) is None:
        db.add(ScheduleOwner(schedule_id=schedule.id, user_id=owner_id))
    state = db.get(ScheduleState, schedule.id)
    if state is None:
        state = ScheduleState(schedule_id=schedule.id, active_revision=0, progress_version=0, elapsed=0)
        db.add(state)
        db.flush()
        payload = snapshot(db, schedule, parsed_snapshot)
        revision = PlanRevision(schedule_id=schedule.id, number=1, source=source,
            title="原有计划（迁移）" if source == "migrated" else "耗时优先",
            payload=payload, parent_id=0, base_progress=0)
        db.add(revision)
        db.flush()
        state.active_revision = revision.id
    return state


def append_revision(db, schedule, state, payload, source, title):
    number = (db.scalar(select(func.max(PlanRevision.number))
                        .where(PlanRevision.schedule_id == schedule.id)) or 0) + 1
    revision = PlanRevision(schedule_id=schedule.id, number=number, source=source, title=title,
        parent_id=state.active_revision, base_progress=state.progress_version, payload=copy.deepcopy(payload))
    db.add(revision)
    db.flush()
    return revision


def revision_view(revision, active_id=0):
    payload = revision.payload
    metrics = payload.get("metrics") or {}
    result = payload.get("result") or {}
    return {"id": revision.id, "number": revision.number, "source": revision.source,
        "title": revision.title, "parentId": revision.parent_id, "baseProgress": revision.base_progress,
        "active": revision.id == active_id,
        "createdAt": revision.created_at.isoformat(), "metrics": metrics,
        "longestHuman": longest_human(result.get("tasks", [])),
        "optimalProven": result.get("optimal_proven", False)}


def assert_base(state, base_revision, progress_version):
    if state.active_revision != base_revision or state.progress_version != progress_version:
        raise HTTPException(409, "计划或执行进度已更新，请刷新后重新预览")


def frozen_tasks(db, schedule, state):
    from ..api.extend import _progress_state
    done = set(_progress_state(db, schedule.id, schedule.gantt_json)["done"])
    tasks = (schedule.result_json or {}).get("tasks", [])
    now = max([state.elapsed, *(t["end"] for t in tasks if t["id"] in done)])
    frozen = {t["id"]: t for t in tasks if t["id"] in done or t["start"] < now}
    return int(now), done, frozen


def validate_frozen(db, schedule, state, payload):
    _, _, frozen = frozen_tasks(db, schedule, state)
    new = {t["id"]: t for t in payload["result"]["tasks"]}
    for tid, task in frozen.items():
        target = new.get(tid)
        if not target or any(target.get(key) != task.get(key) for key in ("start", "end", "resource", "operator_id", "human_segments", "process_duration", "resource_units")):
            raise HTTPException(409, "新方案改变了进行中或已完成步骤，请重新预览")


def apply_revision(db, schedule, state, revision, identity):
    assert_base(state, revision.parent_id, revision.base_progress)
    from ..schemas import ScheduleResult
    from ..scheduler.validator import validate
    from ..services.contract_check import check_plan
    from ..scheduler.model import _default_device_cfg
    payload = revision.payload
    validate_frozen(db, schedule, state, payload)
    violations = validate(ScheduleResult.model_validate(payload["result"]),
                          {**_default_device_cfg(), **payload["metrics"].get("device_cfg", {})})
    violations += check_plan(payload["plan"], [item["name"] for item in payload["request"]])
    if violations:
        raise HTTPException(422, "方案校验失败：" + "；".join(violations))
    schedule.plan_json = copy.deepcopy(payload["plan"])
    schedule.gantt_json = copy.deepcopy(payload["gantt"])
    schedule.result_json = copy.deepcopy(payload["result"])
    schedule.request_json = copy.deepcopy(payload["request"])
    schedule.metrics_json = copy.deepcopy(payload["metrics"])
    from sqlalchemy import delete
    db.execute(delete(Notification).where(Notification.schedule_id == schedule.id))
    for item in payload["notifications"]:
        db.add(Notification(schedule_id=schedule.id, **item))
    state.active_revision = revision.id
    state.elapsed = max(state.elapsed, payload["metrics"].get("effective_now", 0))
    state.progress_version += 1
    audit(db, identity, "plan.apply", schedule.id, {"revision": revision.id, "source": revision.source})


def migrate_workspace():
    """0001: additive tables; keep legacy results and bootstrap private UI history ownership."""
    with Session(get_engine()) as db:
        user = ensure_bootstrap(db)
        if user:
            # All pre-upgrade UI schedules belonged to the sole shared team account.
            existing = set(db.scalars(select(ScheduleOwner.schedule_id)))
            for sid in db.scalars(select(ScheduleAccess.schedule_id)):
                if sid not in existing:
                    db.add(ScheduleOwner(schedule_id=sid, user_id=user.id))
        if db.get(ConfigHead, 1) is None:
            revision = ConfigRevision(payload=default_settings(), note="初始网页配置；官方评测配置独立保留", actor="migration")
            db.add(revision)
            db.flush()
            db.add(ConfigHead(id=1, revision_id=revision.id))
        if db.get(SchemaMigration, "0001-workspace") is None:
            db.add(SchemaMigration(version="0001-workspace"))
        db.commit()
