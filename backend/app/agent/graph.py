"""LangGraph 编排：单智能体 + 确定性工具链（StateGraph 流水线 + 自愈回环）。

节点：schedule(CP-SAT 求解) → build(五段式契约组装) → validate(16 条规范校验)
        └─ 有违规且未超限 → repair(确定性修复) → validate …（至多 2 轮）
热路径零 LLM；LLM 仅出现在解析节点的低置信复核（离线批量）。
"""
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from ..schemas import ParsedRecipe, ScheduleResult
from ..services import spec_builder
from ..services.contract_check import check_plan
from ..services.notifications import build_notifications
from ..scheduler.model import plan_recipes, repair_plan

MAX_REPAIRS = 2


class PlanState(TypedDict, total=False):
    parsed_list: list[ParsedRecipe]
    device_cfg: dict
    start_clock: Any
    result: ScheduleResult
    violations: list[str]
    resource_violations: list[str]
    plan: dict
    gantt: dict
    notifications: list[dict]
    request_names: list[str]
    repairs: int
    mode: str                 # plan / repair
    prev: ScheduleResult
    now: int
    earliest_start: int
    completed_ids: set[str]
    error: str


def _schedule_node(state: PlanState) -> dict:
    try:
        if state.get("mode") == "repair" and state.get("prev"):
            result, violations = repair_plan(state["parsed_list"], state["prev"], state.get("now", 0),
                                             state.get("device_cfg"), return_violations=True,
                                             earliest_start=state.get("earliest_start"),
                                             completed_ids=state.get("completed_ids"))
            return {"result": result, "resource_violations": violations}
        result, violations = plan_recipes(state["parsed_list"], state.get("device_cfg"),
                                          return_violations=True)
        return {"result": result, "resource_violations": violations}
    except RuntimeError as e:
        return {"error": str(e)}


def _build_node(state: PlanState) -> dict:
    if state.get("error"):
        return {}
    pmap = {p.name: p for p in state["parsed_list"]}
    plan = spec_builder.build_plan_response(state["result"], pmap, state["start_clock"])
    gantt = spec_builder.build_gantt(state["result"])
    notes = build_notifications(state["result"])
    return {"plan": plan, "gantt": gantt, "notifications": notes}


def _validate_node(state: PlanState) -> dict:
    if state.get("error"):
        return {"violations": []}
    issues = check_plan(state["plan"], state.get("request_names") or
                        [p.name for p in state["parsed_list"]])
    return {"violations": state.get("resource_violations", []) + issues}


def _repair_node(state: PlanState) -> dict:
    """确定性自愈：对契约违规做安全修复（不做不可证明的猜测）。"""
    plan = state["plan"]
    total = int(plan.get("overview", {}).get("timeSpent", "0") or 0)

    # 1) 顶层字段收敛为五段式
    plan = {k: v for k, v in plan.items() if k in
            ("overview", "cookingTimeline", "ingredientsSummary", "detailTimeline", "recipeDetail")}

    # 2) overview：timeSpent/timeSave 数字化；finishTime 不早于任一 endTime
    ov = plan.get("overview", {})
    ov["timeSpent"] = str(int(ov.get("timeSpent", "0") or 0))
    ov["timeSave"] = str(max(0, int(ov.get("timeSave", "0") or 0)))
    ends = [c.get("endTime") for c in plan.get("cookingTimeline", []) if c.get("endTime")]
    if ends:
        base = ov.get("finishTime", "00:00")
        def _m(t):
            h, m = t.split(":")
            return int(h) * 60 + int(m)
        latest = max(_m(e) for e in ends)
        if _m(base) < latest and latest - _m(base) < 720:  # 非跨零点才回填
            ov["finishTime"] = f"{latest // 60 % 24:02d}:{latest % 60:02d}"
    plan["overview"] = ov

    # 3) detailTimeline：区间钳制、排序、设备步骤补 recipeNames/parameters
    blocks = plan.get("detailTimeline", [])
    for b in blocks:
        m = b.get("timeInterval", "0-0")
        try:
            s, e = (int(x) for x in m.split("-"))
        except ValueError:
            s, e = 0, 0
        e = min(e, total)
        b["timeInterval"] = f"{s}-{max(s, e)}"
        if b.get("type") in (3, 4, 5):
            b["recipeNames"] = b.get("recipeNames") or sorted({
                p.get("recipeName") for p in b.get("parameters", []) if p.get("recipeName")})
            params = b.get("parameters") or []
            for p in params:
                if p.get("recipeName") not in (b.get("recipeNames") or []):
                    p["recipeName"] = (b["recipeNames"] or [""])[0]
            b["parameters"] = params
        if b["type"] == 1:
            b["list"] = [op if (op.startswith("准备") and op.endswith("备用"))
                         else f"准备{b.get('recipeNames', ['食材'])[0] if b.get('recipeNames') else '食材'}，备用"
                         for op in b.get("list", [])]
    blocks.sort(key=lambda b: (b.get("type", 0), int(str(b.get("timeInterval", "0-0")).split("-")[0])))
    plan["detailTimeline"] = blocks
    return {"plan": plan, "repairs": state.get("repairs", 0) + 1}


def _after_validate(state: PlanState) -> str:
    if state.get("error"):
        return END
    if state.get("resource_violations"):
        return END
    if state.get("violations") and state.get("repairs", 0) < MAX_REPAIRS:
        return "repair"
    return END


def build_plan_graph():
    g = StateGraph(PlanState)
    g.add_node("schedule", _schedule_node)
    g.add_node("build", _build_node)
    g.add_node("validate", _validate_node)
    g.add_node("repair", _repair_node)
    g.add_edge(START, "schedule")
    g.add_conditional_edges("schedule",
                            lambda s: END if s.get("error") else "build",
                            {"build": "build", END: END})
    g.add_edge("build", "validate")
    g.add_conditional_edges("validate", _after_validate, {"repair": "repair", END: END})
    g.add_edge("repair", "validate")
    return g.compile()


_plan_graph = None


def get_plan_graph():
    global _plan_graph
    if _plan_graph is None:
        _plan_graph = build_plan_graph()
    return _plan_graph


def run_plan(parsed_list, start_clock, device_cfg=None) -> dict:
    """返回 {result, plan, gantt, notifications, violations, repairs} 或抛异常。"""
    state = get_plan_graph().invoke({
        "parsed_list": parsed_list, "start_clock": start_clock,
        "device_cfg": device_cfg or {}, "mode": "plan",
        "request_names": [p.name for p in parsed_list], "repairs": 0,
    })
    if state.get("error"):
        raise RuntimeError(state["error"])
    if state.get("violations"):
        raise RuntimeError("排程校验失败: " + "; ".join(state["violations"]))
    return state


def run_repair_plan(parsed_list, prev: ScheduleResult, start_clock, now: int,
                    device_cfg=None, earliest_start: int | None = None,
                    completed_ids: set[str] | None = None) -> dict:
    """动态重排路径：repair 求解 → 同样的 build/validate/自愈链。"""
    state = get_plan_graph().invoke({
        "parsed_list": parsed_list, "start_clock": start_clock,
        "device_cfg": device_cfg or {}, "mode": "repair", "prev": prev, "now": now,
        "earliest_start": earliest_start or now, "completed_ids": completed_ids or set(),
        "request_names": [p.name for p in parsed_list], "repairs": 0,
    })
    if state.get("error"):
        raise RuntimeError(state["error"])
    if state.get("violations"):
        raise RuntimeError("重排校验失败: " + "; ".join(state["violations"]))
    return state


PIPELINE_INFO = {
    "engine": "langgraph-stategraph",
    "nodes": ["schedule", "build", "validate", "repair"],
    "edges": [
        "START→schedule", "schedule→(error)END", "schedule→build", "build→validate",
        "validate→(violations & repairs<2)repair", "validate→(clean)END", "repair→validate",
    ],
    "max_repairs": MAX_REPAIRS,
    "scheduler": "google-or-tools-cpsat",
    "hot_path_llm_calls": 0,
}


def get_pipeline_info() -> dict:
    from . import llm_client
    info = dict(PIPELINE_INFO)
    info["llm"] = llm_client.status()
    info["compiled"] = True
    try:
        get_plan_graph()
    except Exception as e:  # pragma: no cover
        info["compiled"], info["error"] = False, f"{type(e).__name__}: {e}"
    return info
