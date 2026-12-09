"""扩展端点（Level 4 动态重排 / 通知 / 指标 / 前端支撑）。"""
import asyncio
import time
from datetime import datetime

from fastapi import APIRouter, Body, HTTPException, Request, Response
from fastapi.responses import StreamingResponse, JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..agent.graph import run_plan
from ..agent.parse_agent import get_parsed_recipe
from ..models import Notification, Recipe as Recipe_, Schedule, ScheduleEvent, get_engine
from ..services.name_resolver import resolve_name
from ..services.spec_builder import build_gantt
from .plan import record_plan, record_violations, metrics_snapshot
from .access import COOKIE_NAME, session_token, token_hash, owned_schedule, schedule_lock

router = APIRouter(prefix="/api")


class DeviceConfig(BaseModel):
    burners: int | None = None
    steamer_layers: int | None = None
    oven_layers: int | None = None
    shared_steam: bool | None = None


@router.get("/recipes")
def list_recipes(source: str = "fine100"):
    with Session(get_engine()) as sess:
        rows = sess.scalars(select(Recipe_).where(Recipe_.source == source)).all()
        return [{"id": r.id, "name": r.name, "labels": r.labels[:60]} for r in rows]


@router.get("/recipes/{name}/structured")
def recipe_structured(name: str):
    """Level 1 结构化解析结果（含回填来源与置信度，供核验/答辩展示）。"""
    from ..agent.parse_agent import PARSER_VERSION
    from ..models import ParsedRecipe as ParsedRecipeRow
    resolved = resolve_name(name)
    if resolved is None:
        return {"error": "菜谱库中不存在该名称", "candidates": resolve_name.candidates(name)}
    got = get_parsed_recipe(resolved)
    if not got:
        return {"error": "菜谱解析失败"}
    row, parsed = got
    from ..scheduler.preparation import preparation_notes
    sources: dict[str, int] = {}
    for s in parsed.steps:
        sources[s.source] = sources.get(s.source, 0) + 1
    return {
        "recipe": {"id": row.id, "name": row.name, "source": row.source,
                   "labels": row.labels[:120]},
        "confidence": parsed.confidence,
        "warnings": parsed.warnings + [n["message"] for n in preparation_notes(parsed)],
        "sourceCorrectionsVersion": "source-correction-v2",
        "parserVersion": PARSER_VERSION,
        "backfillSources": sources,
        "ingredients": {"major": [i.model_dump() for i in parsed.major],
                        "minor": [i.model_dump() for i in parsed.minor]},
        "steps": [s.model_dump() for s in parsed.steps],
    }


@router.get("/pipeline")
def pipeline():
    """编排自省：LangGraph 图结构 / 求解器 / 热路径 LLM 调用数。"""
    from ..agent.graph import get_pipeline_info
    return get_pipeline_info()


@router.get("/devices")
def get_devices():
    import json
    from .. import config
    return json.loads(config.DEVICE_PARAMS.read_text(encoding="utf-8"))


@router.post("/ui/plan")
def ui_plan(request: Request, response: Response, payload: dict = Body(...)):
    """内部前端端点：返回契约 plan + 甘特图 + 通知 + 指标（官方 /api/plan 保持纯净）。"""
    from .plan import generate_plan_core, persist_schedule, resolve_request
    names = payload.get("names") or []
    if not isinstance(names, list) or not 3 <= len(names) <= 5:
        return {"error": "请选择 3–5 道菜"}
    body = [{"id": i + 1, "name": n} for i, n in enumerate(names)]
    parsed_list, errors = resolve_request(body)
    if errors:
        return {"errors": errors}
    mode = payload.get("mode", "contest")
    if mode not in ("contest", "extension"):
        return JSONResponse(status_code=422, content={"error": "mode 必须为 contest 或 extension"})
    from ..services.recipe_profiles import apply_profiles
    from pydantic import ValidationError
    try:
        if mode == "contest" and payload.get("recipeOptions"):
            raise ValueError("原题流程使用原菜谱；份量、厚度和时长调整请使用扩展试验模式")
        parsed_list = apply_profiles(parsed_list, payload.get("recipeOptions", {}))
    except (ValueError, ValidationError) as exc:
        raise HTTPException(422, str(exc)) from None
    devices = payload.get("devices", {})
    if not isinstance(devices, dict):
        return {"error": "devices 必须是对象"}
    for key, maximum in (("burners", 4), ("steamerLayers", 8), ("ovenLayers", 8), ("operatorCount", 4)):
        value = devices.get(key)
        if value is not None and (type(value) is not int or not 1 <= value <= maximum):
            return JSONResponse(status_code=422, content={"error": f"{key} 必须是1至{maximum}的整数"})
    if "detailedHuman" in devices and type(devices["detailedHuman"]) is not bool:
        raise HTTPException(422, "detailedHuman 必须为布尔值")
    if mode == "contest" and (devices.get("operatorCount", 1) != 1 or devices.get("detailedHuman", False)):
        return JSONResponse(status_code=422, content={"error": "多人和估计取放时间属于扩展试验，请显式选择 extension 模式"})
    shared = devices.get("sharedSteam")
    if shared is not None and type(shared) is not bool:
        return {"error": "sharedSteam 必须是布尔值"}
    from ..services.workspace import web_settings
    settings = web_settings()
    cfg = {**settings["values"], **{k: v for k, v in {
        "burners": devices.get("burners"), "steamer_layers": devices.get("steamerLayers"),
        "oven_layers": devices.get("ovenLayers"), "shared_steam": devices.get("sharedSteam"),
        "operator_count": devices.get("operatorCount"), "human_detail": devices.get("detailedHuman"),
    }.items() if v is not None}, "config_version": settings["version"]}
    cfg["planning_mode"] = mode
    if mode == "contest":
        cfg.update(operator_count=1, human_detail=False)
    cfg["recipe_options"] = {r.name: r.portion_profile for r in parsed_list} if mode == "extension" else {}
    start_clock = datetime.now()
    t0 = time.perf_counter()
    token = session_token(request)
    try:
        core = generate_plan_core(parsed_list, start_clock, cfg or None)
    except RuntimeError as e:
        return {"error": f"排程失败: {e}"}
    identity = getattr(request.state, "login", {})
    sid = persist_schedule(body, core, start_clock, cfg, owner_hash=token_hash(token), owner_id=identity.get("id"))
    if sid is None:
        raise HTTPException(503, "排程保存失败，请稍后重试")
    from .. import config
    if not config.AUTH_ENABLED:
        response.set_cookie(COOKIE_NAME, token, httponly=True, samesite="lax",
                            secure=config.SESSION_COOKIE_SECURE, max_age=14 * 86400)
    r = core["result"]
    core["latency_ms"] = int((time.perf_counter() - t0) * 1000)
    record_plan(core["latency_ms"], r.solve_ms, len(core["violations"]))
    return {"scheduleId": sid, "plan": core["plan"], "gantt": core["gantt"],
            "notifications": core["notifications"], "violations": core["violations"],
            "repairs": core.get("repairs", 0), "latencyMs": core["latency_ms"],
            "summary": {"makespan": r.makespan, "spread": r.spread,
                        "timeSave": max(0, r.dish_serial_sum - r.makespan),
                        "solveMs": r.solve_ms}}


@router.get("/schedules/{sid}")
def get_schedule(sid: int, request: Request):
    with Session(get_engine()) as sess:
        sch = owned_schedule(sess, sid, request)
        from ..services.workspace import ensure_history, revision_view
        from ..models import PlanRevision, ScheduleOwner
        state = ensure_history(sess, sch)
        revisions = sess.scalars(select(PlanRevision).where(PlanRevision.schedule_id == sid).order_by(PlanRevision.number.desc())).all()
        owner = sess.get(ScheduleOwner, sid)
        identity = getattr(request.state, "login", {})
        notes = sess.scalars(select(Notification).where(Notification.schedule_id == sid)).all()
        response = {"id": sch.id, "startClock": sch.start_clock, "gantt": sch.gantt_json,
                "metrics": sch.metrics_json, "plan": sch.plan_json, "request": sch.request_json,
                "progress": _progress_state(sess, sid, sch.gantt_json),
                "activeRevision": state.active_revision, "progressVersion": state.progress_version,
                "elapsed": state.elapsed, "advanceReady": state.advance_ready,
                "readOnly": bool(identity and owner and owner.user_id != identity.get("id")),
                "revisions": [revision_view(r, state.active_revision) for r in revisions],
                "notifications": [{"offsetMin": n.offset_min, "level": n.level, "title": n.title, "message": n.message} for n in notes]}
        sess.commit()
        return response


@router.get("/schedules/{sid}/notifications")
def due_notifications(sid: int, request: Request, elapsed: int = 0):
    with Session(get_engine()) as sess:
        owned_schedule(sess, sid, request)
        rows = sess.scalars(select(Notification).where(Notification.schedule_id == sid)).all()
        due = [n for n in rows if n.offset_min <= elapsed]
        return [{"offsetMin": n.offset_min, "level": n.level, "title": n.title,
                 "message": n.message} for n in sorted(due, key=lambda x: x.offset_min)]


# ---------- 业务闭环：执行进度打勾 / 烹饪报告 ----------

def _progress_state(sess, sid: int, gantt: dict) -> dict:
    evs = sess.scalars(select(ScheduleEvent).where(
        ScheduleEvent.schedule_id == sid, ScheduleEvent.type == "progress")
        .order_by(ScheduleEvent.id)).all()
    done: set[str] = set()
    for e in evs:
        tid = (e.payload_json or {}).get("task_id")
        if not tid:
            continue
        (done.add if (e.payload_json or {}).get("done", True) else done.discard)(tid)
    bars = [b for lane in (gantt.get("lanes") or {}).values() for b in lane]
    valid_ids = {b["id"] for b in bars}
    done.intersection_update(valid_ids)
    total_min = sum(b["duration"] for b in bars)
    done_min = sum(b["duration"] for b in bars if b["id"] in done)
    dish_total: dict[str, int] = {}
    dish_done: dict[str, int] = {}
    for b in bars:
        dish_total[b["dish"]] = dish_total.get(b["dish"], 0) + 1
        if b["id"] in done:
            dish_done[b["dish"]] = dish_done.get(b["dish"], 0) + 1
    return {"done": sorted(done), "taskCount": len(bars),
            "percent": round(100 * done_min / max(1, total_min)),
            "dishesDone": sorted(d for d, c in dish_total.items() if dish_done.get(d, 0) >= c)}


@router.post("/schedules/{sid}/progress")
def mark_progress(sid: int, request: Request, task_id: str = Body(..., embed=True),
                  done: bool = Body(True, embed=True)):
    """执行打勾/取消：以事件日志留存，回放得到当前进度。"""
    with schedule_lock(sid), Session(get_engine()) as sess:
        sch = owned_schedule(sess, sid, request, lock=True)
        valid_ids = {b["id"] for lane in (sch.gantt_json.get("lanes") or {}).values()
                     for b in lane}
        if task_id not in valid_ids:
            return {"error": "task_id 不在当前排程中"}
        sess.add(ScheduleEvent(schedule_id=sid, type="progress",
                               payload_json={"task_id": task_id, "done": done}))
        from ..services.workspace import ensure_history
        from ..services.accounts import audit
        state = ensure_history(sess, sch)
        state.progress_version += 1
        audit(sess, getattr(request.state, "login", {}).get("username"), "execution.progress", sid,
              {"taskId": task_id, "done": done})
        sess.commit()
        return _progress_state(sess, sid, sch.gantt_json)


@router.get("/schedules/{sid}/progress")
def get_progress(sid: int, request: Request):
    with Session(get_engine()) as sess:
        sch = owned_schedule(sess, sid, request)
        return _progress_state(sess, sid, sch.gantt_json)


@router.get("/schedules/{sid}/report")
def cooking_report(sid: int, request: Request):
    """烹饪复盘报告：计划达成情况 + 通知统计。"""
    from ..services.spec_builder import build_gantt  # noqa: F401
    with Session(get_engine()) as sess:
        sch = owned_schedule(sess, sid, request)
        prog = _progress_state(sess, sid, sch.gantt_json)
        notes = sess.scalars(select(Notification).where(
            Notification.schedule_id == sid)).all()
        m = sch.metrics_json or {}
        plan = sch.plan_json or {}
        dish_end = sch.gantt_json.get("dishEnd") or {}
        return {
            "overview": plan.get("overview", {}),
            "spread": m.get("spread"),
            "makespan": m.get("makespan"),
            "progress": prog,
            "notificationCount": len(notes),
            "warnCount": sum(1 for n in notes if n.level == "warn"),
            "dishes": [{"name": name, "end": end} for name, end in dish_end.items()],
            "violations": m.get("violations", []),
        }


@router.post("/schedules/{sid}/events")
def inject_event(sid: int, request: Request, type: str = Body(..., embed=True), payload: dict = Body(default={})):
    """Compatibility endpoint: apply an event atomically while retaining a full revision."""
    from ..services.workspace import ensure_history, append_revision, apply_revision
    from ..services.changes import generate_candidate, TITLES
    from ..services.accounts import audit
    if type not in ("add_dish", "delay", "device_fault"):
        return {"error": f"暂不支持事件类型: {type}"}
    if not isinstance(payload, dict):
        return {"error": "payload 必须是对象"}
    with schedule_lock(sid), Session(get_engine()) as sess:
        sch = owned_schedule(sess, sid, request, lock=True)
        state = ensure_history(sess, sch)
        try:
            candidate = generate_candidate(sess, sch, state, type, payload)
        except (RuntimeError, HTTPException) as exc:
            return {"error": exc.detail if isinstance(exc, HTTPException) else str(exc)}
        diff = _diff(sch.gantt_json, candidate["gantt"])
        revision = append_revision(sess, sch, state, candidate, type, TITLES[type])
        apply_revision(sess, sch, state, revision, getattr(request.state, "login", {}).get("username"))
        ev = ScheduleEvent(schedule_id=sid, type=type, payload_json=payload,
                           result_json={"latency_ms": candidate["metrics"]["latency_ms"], "diff": diff,
                                        "revision": revision.id})
        sess.add(ev)
        record_violations(0)
        sess.commit()
        return {"eventId": ev.id, "latencyMs": candidate["metrics"]["latency_ms"], "diff": diff,
                "gantt": candidate["gantt"], "plan": candidate["plan"],
                "objectiveNote": candidate["result"]["objective_note"],
                "repairs": 0, "violations": [], "activeRevision": state.active_revision,
                "progressVersion": state.progress_version}


def _base_clock(hhmm: str):
    from datetime import datetime
    return datetime.combine(datetime.today(), datetime.strptime(hhmm, "%H:%M").time())


def _diff(old: dict, new: dict) -> dict:
    """最小扰动 diff：未动步骤数 / 移动步骤列表 / 新增步骤。"""
    old_tasks = {b["id"]: b for lane in old.get("lanes", {}).values() for b in lane}
    new_tasks = {b["id"]: b for lane in new.get("lanes", {}).values() for b in lane}
    kept, moved, added = [], [], []
    for tid, b in new_tasks.items():
        o = old_tasks.get(tid)
        if o is None:
            added.append(tid)
        elif o["start"] == b["start"] and o["end"] == b["end"]:
            kept.append(tid)
        else:
            moved.append({"id": tid, "from": [o["start"], o["end"]], "to": [b["start"], b["end"]]})
    return {"unchanged": len(kept), "moved": moved, "added": added,
            "makespan": {"from": old.get("makespan"), "to": new.get("makespan")}}


def _stream_notifications(sid: int, request: Request):
    with Session(get_engine()) as sess:
        owned_schedule(sess, sid, request)
        return sorted(sess.scalars(select(Notification).where(
            Notification.schedule_id == sid)).all(), key=lambda n: n.offset_min)


@router.get("/stream/{sid}")
async def stream(sid: int, request: Request, speed: float = 30.0):
    """SSE 通知流：speed=时间倍速；只允许排程所属会话访问。"""
    if speed <= 0:
        raise HTTPException(422, "speed 必须大于零")
    rows = await run_in_threadpool(_stream_notifications, sid, request)
    async def gen():
        t0 = asyncio.get_running_loop().time()
        sent = 0
        checked = 0
        while sent < len(rows):
            await asyncio.sleep(0.2)
            clock = asyncio.get_running_loop().time()
            from .. import config
            if config.AUTH_ENABLED and clock - checked >= 1:
                from ..auth import valid_session
                if not await run_in_threadpool(valid_session, request.cookies.get(COOKIE_NAME, "")):
                    yield 'event: auth_expired\ndata: {}\n\n'
                    return
                checked = clock
            virtual = (clock - t0) * speed
            while sent < len(rows) and rows[sent].offset_min <= virtual:
                yield f"data: {_sse_json(rows[sent])}\n\n"
                sent += 1
        yield 'data: {"done": true}\n\n'
    return StreamingResponse(gen(), media_type="text/event-stream")


def _sse_json(n: Notification) -> str:
    import json
    return json.dumps({"offsetMin": n.offset_min, "level": n.level, "title": n.title,
                       "message": n.message}, ensure_ascii=False)


@router.get("/metrics")
def metrics():
    return metrics_snapshot()


@router.get("/healthz")
def healthz():
    from ..rag import chroma_store
    return {"status": "ok", "time": datetime.now().strftime("%H:%M:%S"),
            "chroma": chroma_store.counts()}
