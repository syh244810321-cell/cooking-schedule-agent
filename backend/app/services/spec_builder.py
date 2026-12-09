"""官方接口规范（智能烹饪调度Agent接口规范.md）五段式响应组装器。

逐条落实规范 16 条格式/校验要求：HH:mm 绝对时间、相对分钟区间、type 1~6 升序排序、
预热真实区间、parameters.recipeName ⊆ recipeNames、荤素调味合并去重、话术模板、纯 JSON。
"""
from datetime import datetime, timedelta

from ..schemas import ParsedRecipe, ScheduleResult, SolvedTask

FIRE_WORD = {1: "微火", 2: "小火", 3: "中小火", 4: "中火", 5: "中火", 6: "中高火", 7: "大火"}
DEV_CN = {"灶具": "灶具", "蒸箱": "蒸箱", "烤箱": "烤箱", "冰箱": "冰箱", "人工": "人工"}

TITLE_BY_ACTION = {"处理": "食材处理", "腌制": "腌制备料", "炖煮": "炖煮", "焯水": "焯水",
                   "炒制": "爆炒", "煎炸": "煎炸", "炸": "油炸", "蒸制": "蒸煮", "烤制": "烘烤",
                   "预热": "预热", "出锅": "出锅装盘"}

SPEC_TYPE = {"处理": 1, "腌制": 2, "炖煮": 3, "焯水": 3, "炒制": 4, "煎炸": 4, "炸": 4,
             "蒸制": 5, "烤制": 5, "预热": 5, "出锅": 6}


def hhmm(start: datetime, offset_min: int) -> str:
    return (start + timedelta(minutes=offset_min)).strftime("%H:%M")


def _temp_str(t: SolvedTask) -> str | int:
    if t.temperature_c:
        return int(t.temperature_c)
    if t.fire_level:
        return FIRE_WORD.get(t.fire_level, "中火")
    return "中火"


def _mode_str(t: SolvedTask) -> str:
    if t.device_mode:
        return t.device_mode
    return {"蒸制": "普通蒸", "烤制": "常规烘焙", "预热": "常规烘焙", "炖煮": "加热",
            "炒制": "爆炒", "煎炸": "煎炸", "焯水": "焯水"}.get(t.action, "标准")


def _device_phrase(t: SolvedTask) -> str:
    dev = DEV_CN.get(t.device_type, t.device_type)
    temp = _temp_str(t)
    temp_part = f"{temp}℃" if isinstance(temp, int) else f"{temp}"
    mode_part = f"“{_mode_str(t)}”模式，" if t.device_type in ("蒸箱", "烤箱") else ""
    loaded = "后" if t.oven_load_id else ""
    return f"将{t.dish}所需食材放入{dev}{loaded}，设置{mode_part}{temp_part}，烹饪{t.process_duration or t.duration}分钟"


def _op_phrase(t: SolvedTask) -> str:
    if t.device_type in ("烟机", "洗碗机", "净咖一体机"):
        return f"{t.text}（设备占用{t.duration}分钟）"
    if t.action == "腌制":
        return f"将{t.dish}食材腌制{t.duration}分钟"
    if t.action == "出锅":
        return f"{t.dish}出锅装盘"
    return f"准备{t.dish}所需食材，备用"


def build_plan_response(res: ScheduleResult, parsed_map: dict[str, ParsedRecipe],
                        start: datetime) -> dict:
    # ---------- overview ----------
    time_save = max(0, res.dish_serial_sum - res.makespan)
    overview = {
        "finishTime": hhmm(start, res.makespan),
        "timeSpent": str(res.makespan),
        "timeSave": str(time_save),
        "recipeCount": len(parsed_map),
    }

    # ---------- cookingTimeline ----------
    cooking_timeline = []
    for name, pr in parsed_map.items():
        product = {"蒸箱": "蒸箱", "烤箱": "烤箱"}.get(res.dish_main_device.get(name), "灶具")
        cooking_timeline.append({
            "name": name,
            "product": product,
            "startTime": hhmm(start, res.dish_start.get(name, 0)),
            "endTime": hhmm(start, res.dish_end.get(name, res.makespan)),
            "timeSpent": str(res.dish_end.get(name, res.makespan) - res.dish_start.get(name, 0)),
        })

    # ---------- ingredientsSummary ----------
    from .ingredients import merge_ingredients
    all_items = []
    for pr in parsed_map.values():
        all_items.extend(pr.ingredients)
    merged = merge_ingredients(all_items)
    ingredients_summary = [{"type": cat, "list": items}
                           for cat, items in merged.items() if items]

    # ---------- detailTimeline（同 type 同时段聚类）----------
    blocks: list[dict] = []
    keyed: dict[tuple[int, str], list[SolvedTask]] = {}
    for t in res.tasks:
        st = SPEC_TYPE.get(t.action, 1)
        title = TITLE_BY_ACTION.get(t.action, "食材处理")
        keyed.setdefault((st, title), []).append(t)
    for (st, title), items in keyed.items():
        items.sort(key=lambda t: (t.start, t.end))
        clusters: list[list[SolvedTask]] = []
        for t in items:
            if clusters and t.start <= clusters[-1][-1].end:
                clusters[-1].append(t)
            else:
                clusters.append([t])
        for cl in clusters:
            b_start, b_end = cl[0].start, max(t.end for t in cl)
            is_device = st in (3, 4, 5)
            block: dict = {
                "timeInterval": f"{b_start}-{b_end}",
                "title": title,
                "type": st,
                "list": [],
            }
            if is_device:
                block["recipeNames"] = sorted({t.dish for t in cl})
                params = []
                for t in cl:
                    entry = {"recipeName": t.dish, "temperature": _temp_str(t), "time": int(t.process_duration or t.duration)}
                    params.append(entry)
                    if t.kind == "preheat":
                        block["list"].append(
                            f"预热{DEV_CN.get(t.device_type, t.device_type)}，设置{_mode_str(t)}模式"
                            f"{t.temperature_c or 180}℃，预热{t.process_duration or t.duration}分钟")
                    else:
                        block["list"].append(_device_phrase(t))
                if st == 5 and any(t.kind == "preheat" for t in cl):
                    block["parameters"] = params
                else:
                    block["parameters"] = params
                # 预热块与正式烹饪分块时，正式烹饪块按规范可省略 parameters，但保留更利于核对
            else:
                for t in cl:
                    block["list"].append(_op_phrase(t))
            block["_start"] = b_start
            blocks.append(block)
    blocks.sort(key=lambda b: (b["type"], b["_start"]))
    for b in blocks:
        b.pop("_start", None)

    # ---------- recipeDetail ----------
    recipe_detail = []
    advance_ids = {a["id"] for a in res.advance_preparation}
    prep_notes = {a["id"]: a["message"] for a in res.preparation_notes}
    for name, pr in parsed_map.items():
        steps_out = []
        for s in pr.steps:
            description = ("【计时前准备，须提前完成】" if f"{name}#{s.index}" in advance_ids else "") + s.raw
            if f"{name}#{s.index}" in prep_notes:
                description += "【待核对：" + prep_notes[f"{name}#{s.index}"] + "】"
            step: dict = {"describe": description}
            if s.device_type in ("灶具", "蒸箱", "烤箱") and s.action not in ("处理",):
                matched = next((t for t in res.tasks if t.id == f"{name}#{s.index}"), None)
                dur = (matched.process_duration or matched.duration) if matched else s.duration_min
                temp = _temp_str(matched) if matched else (s.temperature_c or FIRE_WORD.get(s.fire_level or 5, "中火"))
                step["cookingParameters"] = {
                    "mode": _mode_str(matched) if matched else (s.device_mode or "标准"),
                    "temperature": str(temp),
                    "time": str(int(dur)),
                }
            steps_out.append(step)
        recipe_detail.append({
            "name": name,
            "majorIngredients": [{"name": i.name, "unit": i.qty or "适量"} for i in pr.major],
            "minorIngredients": [{"name": i.name, "unit": i.qty or "适量"} for i in pr.minor],
            "cookingSteps": steps_out,
        })

    return {
        "overview": overview,
        "cookingTimeline": cooking_timeline,
        "ingredientsSummary": ingredients_summary,
        "detailTimeline": blocks,
        "recipeDetail": recipe_detail,
    }


def build_gantt(res: ScheduleResult) -> dict:
    """前端甘特图数据：设备泳道 + 人工泳道 + 出锅对齐线。"""
    lanes: dict[str, list[dict]] = {}
    for t in res.tasks:
        lane = t.resource if t.device_type == "灶具" else (
            "人工操作" if t.device_type == "人工" or t.kind in ("prep", "finish") else
            t.device_type)
        lanes.setdefault(lane, []).append({
            "id": t.id, "dish": t.dish, "action": t.action, "start": t.start, "end": t.end,
            "duration": t.duration, "mode": t.device_mode, "temp": t.temperature_c,
            "fire": t.fire_level, "needsHuman": t.needs_human, "kind": t.kind,
            "device": t.device_type, "resource": t.resource, "deps": t.deps,
            "text": t.text, "humanMinutes": t.human_minutes,
        })
    return {
        "makespan": res.makespan,
        "dishEnd": res.dish_end,
        "dishStart": res.dish_start,
        "spread": res.spread,
        "solveMs": res.solve_ms,
        "lanes": lanes,
        "advancePreparation": res.advance_preparation,
        "timingPolicy": res.timing_policy,
        "preparationNotes": res.preparation_notes,
        "tasks": [task.model_dump() for task in res.tasks],
        "optimalProven": res.optimal_proven,
        "operatorCount": res.operator_count,
        "humanDetail": res.human_detail,
    }
