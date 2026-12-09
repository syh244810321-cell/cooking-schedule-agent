"""官方接口规范契约校验（服务化）：五段式响应逐条校验 16 条格式要求。

供两处复用：
- LangGraph 编排的 validate/repair 节点（运行时自愈）；
- scripts/check_contract.py 的 CI 式回归自检。
"""
import re

HHMM = re.compile(r"^\d{2}:\d{2}$")
INTERVAL = re.compile(r"^\d+-\d+$")
VALID_TYPES = (1, 2, 3, 4, 5, 6)


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def check_plan(plan: dict, request_names: list[str]) -> list[str]:
    v: list[str] = []

    # ---- overview ----
    ov = plan.get("overview") or {}
    for k in ("finishTime", "timeSpent", "timeSave", "recipeCount"):
        if k not in ov:
            v.append(f"overview 缺少字段 {k}")
    if not HHMM.match(ov.get("finishTime", "")):
        v.append("overview.finishTime 非 HH:mm 格式")
    if not str(ov.get("timeSpent", "")).isdigit():
        v.append("overview.timeSpent 非分钟数字串")
    if not str(ov.get("timeSave", "")).isdigit():
        v.append("overview.timeSave 非分钟数字串")
    if ov.get("recipeCount") != len(request_names):
        v.append("overview.recipeCount 与请求数不符")

    # ---- cookingTimeline ----
    ct = plan.get("cookingTimeline") or []
    names = [c.get("name") for c in ct]
    if sorted(names) != sorted(request_names):
        v.append(f"cookingTimeline 菜谱覆盖不符: {names} vs {request_names}")
    finish_min = _minutes(ov.get("finishTime", "00:00"))
    for c in ct:
        for k in ("startTime", "endTime"):
            if not HHMM.match(c.get(k, "")):
                v.append(f"{c.get('name')}.{k} 非 HH:mm")
        if c.get("product") not in ("烤箱", "蒸箱", "灶具"):
            v.append(f"{c.get('name')}.product 非法: {c.get('product')}")
        if c.get("endTime") and finish_min < _minutes(c["endTime"]):
            # 跨零点容差：服务器时间临近午夜时 HH:mm 回绕
            if finish_min + 1440 - _minutes(c["endTime"]) > 60:
                v.append("overview.finishTime 早于某菜 endTime")

    # ---- ingredientsSummary ----
    for grp in plan.get("ingredientsSummary") or []:
        if grp.get("type") not in ("荤菜", "素菜", "调味品"):
            v.append(f"ingredientsSummary 非法类别: {grp.get('type')}")
        seen = set()
        for it in grp.get("list", []):
            if it["name"] in seen:
                v.append(f"ingredientsSummary 重复食材: {it['name']} ({grp['type']})")
            seen.add(it["name"])

    # ---- detailTimeline ----
    dt = plan.get("detailTimeline") or []
    total = int(ov.get("timeSpent", "0"))
    prev_key = (-1, -1)
    for b in dt:
        m = INTERVAL.match(b.get("timeInterval", ""))
        if not m:
            v.append(f"timeInterval 非法: {b.get('timeInterval')}")
            continue
        s, e = map(int, b.get("timeInterval").split("-"))
        if e > total:
            v.append(f"timeInterval 结束 {e} 超过 timeSpent {total}")
        if b.get("type") not in VALID_TYPES:
            v.append(f"type 非法: {b.get('type')}")
        key = (b.get("type", -1), s)
        if key < prev_key:
            v.append(f"detailTimeline 排序错误于 {b.get('title')}")
        prev_key = key
        if b["type"] in (3, 4, 5):
            if not b.get("recipeNames"):
                v.append(f"设备步骤缺少 recipeNames: {b.get('title')}")
            for p in b.get("parameters", []):
                if p.get("recipeName") not in (b.get("recipeNames") or []):
                    v.append(f"parameters.recipeName 不在 recipeNames: {p}")
        for op in b.get("list", []):
            if not isinstance(op, str) or not op.strip():
                v.append("list 中存在空操作")
        if b["type"] == 1:
            for op in b.get("list", []):
                if not (op.startswith("准备") and op.endswith("备用")):
                    v.append(f"type1 话术不符规范: {op}")
        if b["type"] == 2:
            for op in b.get("list", []):
                if not (op.startswith("将") and "腌制" in op):
                    v.append(f"type2 话术不符规范: {op}")
        if b["type"] == 6:
            for op in b.get("list", []):
                if not ("出锅" in op or "装盘" in op):
                    v.append(f"type6 话术不符规范: {op}")
        if b["type"] in (3, 4, 5) and b.get("title") != "预热":
            for op in b.get("list", []):
                if not (op.startswith("将") and "放入" in op and "设置" in op):
                    v.append(f"设备话术不符规范: {op}")

    # ---- recipeDetail ----
    rd = plan.get("recipeDetail") or []
    if sorted(r.get("name") for r in rd) != sorted(request_names):
        v.append("recipeDetail 菜谱覆盖不符")
    for r in rd:
        for st in r.get("cookingSteps", []):
            if "describe" not in st:
                v.append(f"{r.get('name')} 步骤缺 describe")
            cp = st.get("cookingParameters")
            if cp is not None:
                for k in ("mode", "temperature", "time"):
                    if k not in cp:
                        v.append(f"{r.get('name')} cookingParameters 缺 {k}")

    # ---- 顶层仅五段 ----
    extra = set(plan.keys()) - {"overview", "cookingTimeline", "ingredientsSummary",
                                "detailTimeline", "recipeDetail"}
    if extra:
        v.append(f"响应含多余顶层字段: {extra}")
    return v
