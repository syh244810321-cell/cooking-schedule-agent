"""Pure candidate generation against an immutable input snapshot; no active-plan writes."""
import copy
import time
from datetime import datetime

from fastapi import HTTPException

from .. import config
from ..agent.graph import run_plan, run_repair_plan
from ..agent.parse_agent import get_parsed_recipe
from ..schemas import ParsedRecipe, ScheduleResult
from .workspace import frozen_tasks, snapshot


TITLES = {"manual": "手动调整", "compare": "同出锅优先", "add_dish": "临时加菜",
          "delay": "操作延迟", "device_fault": "设备故障"}


def generate_candidate(db, schedule, state, kind, data):
    from ..models import PlanRevision
    from ..scheduler.preparation import advance_steps, current_timing_policy
    if kind not in TITLES:
        raise HTTPException(422, "不支持的调整类型")
    started = time.perf_counter()
    baseline = db.get(PlanRevision, state.active_revision).payload
    payload = copy.deepcopy(baseline)
    recipes = [ParsedRecipe.model_validate(item) for item in payload.get("parsedSnapshot", [])]
    if not recipes:
        recipes = [get_parsed_recipe(item["name"])[1].model_copy(deep=True) for item in payload["request"]]
    prev = ScheduleResult.model_validate(payload["result"])
    if prev.timing_policy != current_timing_policy() or (schedule.result_json or {}).get("timing_policy") != current_timing_policy():
        raise HTTPException(422, "此排程采用旧计时规则，请重新生成后再执行或重排")
    now, done, frozen = frozen_tasks(db, schedule, state)
    requested_now = data.get("now", now)
    if type(requested_now) is not int or not 0 <= requested_now <= 10080:
        raise HTTPException(422, "now 必须为 0–10080 范围内的整数分钟")
    now = max(now, requested_now)
    frozen = {task.id: task for task in prev.tasks if task.id in done or task.start < now}
    cfg = copy.deepcopy(payload["metrics"].get("device_cfg") or {})
    cfg.pop("frozen_resources", None)
    cfg.pop("frozen_operators", None)
    cfg.pop("max_makespan", None)
    clock = datetime.combine(schedule.created_at.date(), datetime.strptime(schedule.start_clock, "%H:%M").time())
    delay = 0
    if kind == "compare":
        if now or done:
            raise HTTPException(409, "执行开始后请使用动态重排，不再替换初始对照方案")
        cfg.update(phase2_slack_min=5, max_makespan=prev.makespan + 5)
        result = run_plan(recipes, clock, cfg)
        if result["result"].makespan > prev.makespan + 5:
            raise HTTPException(422, "对照方案未满足最多增加5分钟的限制")
    else:
        if kind == "manual":
            task_id, start = data.get("taskId"), data.get("start")
            task = next((item for item in prev.tasks if item.id == task_id), None)
            if not task:
                raise HTTPException(422, "任务不在当前计划中")
            if task.id in frozen or task.kind == "preheat":
                raise HTTPException(422, "进行中、已完成和预热任务不可独立调整")
            if type(start) is not int or not now <= start <= 10080:
                raise HTTPException(422, "开始时间须为不早于执行时钟的整数分钟")
            target = data.get("resource") or task.resource
            compatible = ({f"灶眼-{i}" for i in range(1, cfg.get("burners", config.BURNER_COUNT) + 1)}
                          if task.device_type == "灶具" else {task.resource})
            if target not in compatible:
                raise HTTPException(422, "目标设备不兼容；仅可切换同类灶眼，其余设备只调整时间")
            cfg["task_constraints"] = {**cfg.get("task_constraints", {}), task.id: {"start": start, "resource": target}}
        elif kind == "add_dish":
            if len(recipes) >= 5:
                raise HTTPException(422, "最多安排 5 道菜")
            name = data.get("name")
            if not isinstance(name, str) or not name or name in {recipe.name for recipe in recipes}:
                raise HTTPException(422, "新增菜谱名称为空或已在排程中")
            from .name_resolver import resolve_name
            found = get_parsed_recipe(name) if resolve_name.exact(name) else None
            if found is None:
                raise HTTPException(422, "新增菜谱不存在")
            recipe = found[1].model_copy(deep=True)
            if advance_steps(recipe) and data.get("advance_prepared") is not True:
                raise HTTPException(422, "新增菜谱需要长时提前准备；请先完成准备并确认 advance_prepared=true")
            recipes.append(recipe)
            payload["request"].append({"id": f"event:{schedule.id}:{len(recipes)}", "name": name})
        elif kind in ("delay", "device_fault"):
            minutes = data.get("minutes", 3 if kind == "delay" else 10)
            if type(minutes) is not int or not 0 <= minutes <= 10080 or (kind == "device_fault" and not minutes):
                raise HTTPException(422, "延迟需为非负整数，故障时长必须大于零")
            if kind == "delay":
                delay = minutes
            else:
                device = data.get("device")
                valid = {"灶具", "蒸箱", "烤箱", "冰箱", "烟机", "洗碗机", "净咖一体机"} | {
                    f"灶眼-{i}" for i in range(1, cfg.get("burners", config.BURNER_COUNT) + 1)}
                if device not in valid:
                    raise HTTPException(422, "device 必须是当前配置中的七类设备或灶眼")
                if any(task.start < now < task.end and task.kind in ("device", "preheat", "wait")
                       and device in (task.device_type, task.resource) for task in prev.tasks):
                    raise HTTPException(422, "该设备正在执行任务；请先处理当前任务再注入故障")
                if device == "烤箱":
                    starts = {t.id: t.start for t in prev.tasks}
                    if any(t.oven_load_id in starts and starts[t.oven_load_id] < now <= t.start
                           for t in prev.tasks):
                        raise HTTPException(422, "食材已经入炉。请先取出并确认设备状态，再重新生成排程。")
                cfg["faults"] = [*cfg.get("faults", []), {"device": device, "start": now, "end": now + minutes}]
        result = run_repair_plan(recipes, prev, clock, now, cfg, earliest_start=now + delay, completed_ids=done)
    if result.get("violations"):
        raise HTTPException(422, "新方案存在约束冲突")
    solved = result["result"]
    payload.update(plan=result["plan"], gantt=result["gantt"], result=solved.model_dump(),
        notifications=result["notifications"], parsedSnapshot=[r.model_dump() for r in recipes])
    payload["metrics"] = {**payload["metrics"], "device_cfg": cfg, "makespan": solved.makespan,
        "spread": solved.spread, "solve_ms": solved.solve_ms, "violations": [],
        "effective_now": now,
        "latency_ms": int((time.perf_counter() - started) * 1000)}
    return payload
