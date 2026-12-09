"""官方测评契约端点：POST /api/plan（与 /plan 别名）。

请求：[{"id": ..., "name": ...}]，服务端以收到请求的系统时间为规划起点。
响应：五段式纯 JSON（无包装、无额外字段），逐条满足接口规范的格式要求。
"""
import time
import logging
import threading
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ..agent import llm_client
from ..agent.graph import run_plan
from ..agent.parse_agent import get_parsed_recipe
from ..models import Notification, Schedule, ScheduleAccess, get_engine
from ..schemas import ParsedRecipe
from ..services.name_resolver import resolve_name

router = APIRouter()

_metrics_lock = threading.Lock()
_metrics = {"plan_calls": 0, "total_latency_ms": 0, "solver_ms": 0, "violations": 0}


def record_plan(latency_ms: int, solve_ms: int, violations: int) -> None:
    with _metrics_lock:
        _metrics["plan_calls"] += 1
        _metrics["total_latency_ms"] += latency_ms
        _metrics["solver_ms"] += solve_ms
        _metrics["violations"] += violations


def record_violations(count: int) -> None:
    with _metrics_lock:
        _metrics["violations"] += count


def metrics_snapshot() -> dict:
    with _metrics_lock:
        snap = dict(_metrics)
    avg = snap["total_latency_ms"] / snap["plan_calls"] if snap["plan_calls"] else 0
    snap["avg_latency_ms"] = round(avg)
    snap["llm"] = llm_client.status()
    return snap


def resolve_request(body: list[dict]) -> tuple[list[ParsedRecipe], list[dict]]:
    """菜名 → 解析结果。返回 (解析列表, 错误列表)。

    仅接收菜谱库内的精确名称，避免模糊命中导致漏菜或误排。"""
    parsed_list, errors, seen_names, seen_ids = [], [], set(), set()
    for index, item in enumerate(body):
        if not isinstance(item, dict):
            errors.append({"index": index, "reason": "菜谱项必须为对象"})
            continue
        name = item.get("name")
        rid = item.get("id")
        if not isinstance(rid, (str, int)) or isinstance(rid, bool) or rid == "":
            errors.append({"index": index, "reason": "id 必须为非空整数或字符串"})
            continue
        if rid in seen_ids:
            errors.append({"id": rid, "reason": "id 重复"})
            continue
        seen_ids.add(rid)
        if not isinstance(name, str):
            errors.append({"id": rid, "reason": "name 必须为字符串"})
            continue
        name = name.strip()
        if not name:
            errors.append({"id": rid, "name": name, "reason": "name 不能为空"})
            continue
        if name in seen_names:
            errors.append({"id": rid, "name": name, "reason": "菜谱名称重复"})
            continue
        seen_names.add(name)
        # 官方契约要求菜名与菜谱库完全一致。候选名称只用于错误提示。
        if resolve_name.exact(name) is None:
            errors.append({"id": rid, "name": name, "reason": "菜谱库中不存在完全一致的名称",
                           "candidates": resolve_name.candidates(name)})
            continue
        got = get_parsed_recipe(name)
        if got is None:
            errors.append({"id": rid, "name": name, "reason": "菜谱解析失败"})
            continue
        parsed = got[1].model_copy(deep=True)
        parsed_list.append(parsed)
    return parsed_list, errors


def generate_plan_core(parsed_list: list[ParsedRecipe], start_clock: datetime | None = None,
                       device_cfg: dict | None = None) -> dict:
    """核心流程（LangGraph 编排）：解析结果 → CP-SAT → 五段式契约 + 甘特图 + 通知。"""
    t0 = time.perf_counter()
    state = run_plan(parsed_list, start_clock or datetime.now(), device_cfg)
    result = state["result"]
    latency_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "plan": state["plan"], "gantt": state["gantt"], "notifications": state["notifications"],
        "violations": state.get("violations", []), "result": result, "latency_ms": latency_ms,
        "parsed_snapshot": [recipe.model_dump() for recipe in parsed_list],
    }


def persist_schedule(body: list[dict], core: dict, start_clock: datetime,
                     device_cfg: dict | None = None, owner_hash: str | None = None,
                     owner_id: str | None = None) -> int | None:
    try:
        with Session(get_engine()) as sess:
            result = core["result"]
            sch = Schedule(start_clock=start_clock.strftime("%H:%M"), request_json=body,
                           plan_json=core["plan"], gantt_json=core["gantt"],
                           result_json=core["result"].model_dump(),
                           metrics_json={"latency_ms": core["latency_ms"],
                                         "solve_ms": result.solve_ms,
                                         "makespan": result.makespan, "spread": result.spread,
                                         "violations": core["violations"],
                                         "device_cfg": device_cfg or {}})
            sess.add(sch)
            sess.flush()
            if owner_hash:
                sess.add(ScheduleAccess(schedule_id=sch.id, owner_hash=owner_hash))
            for n in core["notifications"]:
                sess.add(Notification(schedule_id=sch.id, offset_min=n["offset_min"],
                                      level=n["level"], title=n["title"], message=n["message"]))
            if owner_hash:
                from ..services.workspace import ensure_history
                from ..services.accounts import audit
                ensure_history(sess, sch, owner_id=owner_id,
                               parsed_snapshot=core.get("parsed_snapshot"), source="initial")
                audit(sess, owner_id, "plan.create", sch.id)
            sess.commit()
            return sch.id
    except Exception:
        logging.getLogger(__name__).exception("排程持久化失败")
        return None


@router.post("/plan")
@router.post("/api/plan")
async def generate_plan(request: Request):
    t0 = time.perf_counter()
    start_clock = datetime.now()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=422, content={"detail": "请求体必须为 JSON 数组"})
    # 固定收到请求时的时钟；阻塞解析/求解/持久化放到线程池，避免阻塞事件循环。
    return await run_in_threadpool(_generate_plan_response, body, start_clock, t0)


def _generate_plan_response(body, start_clock, t0):
    if not isinstance(body, list) or not 3 <= len(body) <= 5:
        return JSONResponse(status_code=422, content={"detail": "请求体必须为 3–5 道菜谱的对象数组"})
    parsed_list, errors = resolve_request(body)
    if errors:
        return JSONResponse(status_code=422, content={"detail": "菜谱名称无法解析", "errors": errors})
    try:
        core = generate_plan_core(parsed_list, start_clock)
    except RuntimeError as e:
        return JSONResponse(status_code=422, content={"detail": f"排程失败: {e}"})
    persist_schedule(body, core, start_clock)
    record_plan(int((time.perf_counter() - t0) * 1000), core["result"].solve_ms, len(core["violations"]))
    return JSONResponse(content=core["plan"])
