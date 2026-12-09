"""独立冲突/依赖校验器：与求解器实现解耦，作为自动评分项的双保险。"""
from ..schemas import ScheduleResult
from ..services.normalize import is_blackbox
from .oven import NO_PREHEAT, is_oven_load


def _temp_class(task) -> int:
    """Use the same documented default temperature when a recipe omits one."""
    return task.temperature_c or {"蒸制": 100, "烤制": 180, "预热": 180}.get(task.action, 100)


def validate(res: ScheduleResult, cfg: dict) -> list[str]:
    v: list[str] = []
    # 1) 灶眼互斥
    burners: dict[str, list[tuple[int, int, str]]] = {}
    for t in res.tasks:
        if t.device_type == "灶具" and t.kind == "device":
            burners.setdefault(t.resource, []).append((t.start, t.end, t.id))
    for b, ivs in burners.items():
        ivs.sort()
        for (s1, e1, i1), (s2, e2, i2) in zip(ivs, ivs[1:]):
            if s2 < e1:
                v.append(f"灶眼冲突: {i1} 与 {i2} 在 {b} 重叠")
    # 2) 蒸烤箱互斥/温度类
    modern_oven = res.oven_policy != "legacy"
    by_id = {t.id: t for t in res.tasks}
    oven_holds = []
    if modern_oven:
        first_bakes = {}
        for t in sorted(res.tasks, key=lambda t: t.seq):
            if t.device_type == "烤箱" and t.kind == "device":
                first_bakes.setdefault(t.dish, t)
        for cook in first_bakes.values():
            load = by_id.get(cook.oven_load_id) if cook.oven_load_id else None
            entry = load or cook
            if not cook.oven_preheat_id and any(
                NO_PREHEAT.search(t.text) for t in
                (cook, *(by_id[d] for d in cook.deps if d in by_id and is_oven_load(by_id[d].text)))
            ):
                continue
            preheat = by_id.get(cook.oven_preheat_id)
            if (not preheat or preheat.kind != "preheat" or preheat.resource != "烤箱"
                    or preheat.dish != cook.dish or _temp_class(preheat) != _temp_class(cook)
                    or (preheat.device_mode and cook.device_mode and preheat.device_mode != cook.device_mode)
                    or (cook.oven_load_id and (not load or load.id not in cook.deps or load.end > cook.start))
                    or preheat.id not in entry.deps or preheat.end > entry.start):
                v.append(f"烤箱未在入炉前完成所需预热: {cook.id}")
                continue
            if preheat.end < cook.start:
                oven_holds.append((preheat.end, cook.start))
                for fault in cfg.get("faults", []):
                    if fault["device"] == "烤箱" and preheat.end < fault["end"] and fault["start"] < cook.start:
                        v.append(f"烤箱故障后须重新预热: {cook.id}")
    for dev in ("蒸箱", "烤箱"):
        dts = sorted([t for t in res.tasks if t.device_type == dev and t.kind in ("device", "preheat")],
                     key=lambda t: t.start)
        layers = cfg.get("steamer_layers" if dev == "蒸箱" else "oven_layers", 1)
        for i, a in enumerate(dts):
            for b_ in dts[i + 1:]:
                if b_.start >= a.end:
                    break
                if not cfg.get("shared_steam", True):
                    v.append(f"{dev}互斥冲突: {a.id} 与 {b_.id}")
                elif _temp_class(a) != _temp_class(b_):
                    v.append(f"{dev}温度类冲突: {a.id}({_temp_class(a)}) 与 {b_.id}({_temp_class(b_)})")
                elif dev == "烤箱" and modern_oven and a.device_mode != b_.device_mode:
                    v.append(f"{dev}模式冲突: {a.id} 与 {b_.id}")
        # 层容量检查（扫描线）
        usage = [(t.start, t.end, layers if dev == "烤箱" and modern_oven
                  and (t.kind == "preheat" or is_blackbox(t.text)) else t.resource_units) for t in dts]
        if dev == "烤箱":
            usage.extend((start, end, layers) for start, end in oven_holds)
        events = sorted([(start, units) for start, _, units in usage]
                        + [(end, -units) for _, end, units in usage])
        cur = 0
        for _, delta in events:
            cur += delta
            if cur > layers:
                v.append(f"{dev}超过层容量{layers}")
                break
    # 3) 冰箱容量
    fridge = [t for t in res.tasks if t.device_type == "冰箱"]
    fridge_events = sorted([(t.start, 1) for t in fridge] + [(t.end, -1) for t in fridge])
    occupied = 0
    for _, delta in fridge_events:
        occupied += delta
        if occupied > cfg.get("fridge", 1):
            v.append(f"冰箱超过容量{cfg.get('fridge', 1)}")
            break
    # 单台辅助设备独立验证。
    for dev in ("烟机", "洗碗机", "净咖一体机"):
        dts = sorted((t for t in res.tasks if t.device_type == dev), key=lambda t: t.start)
        for a, b in zip(dts, dts[1:]):
            if b.start < a.end:
                v.append(f"{dev}互斥冲突: {a.id} 与 {b.id}")
    # Independent scan of all human phases, both per person and in aggregate.
    count = cfg.get("operator_count", 1)
    people = {}; all_events = []
    for t in res.tasks:
        if t.end - t.start != t.duration or t.duration < 1:
            v.append(f"任务时长不一致: {t.id}")
        for part in t.human_segments:
            if part.offset + part.duration > t.duration:
                v.append(f"人工时段越界: {t.id}")
        spans = t.human_intervals()
        person = t.operator_id or 1
        if spans and (not 1 <= person <= count or (cfg.get("human_detail") and t.operator_id is None)):
            v.append(f"操作者配置无效: {t.id}")
        for start, end in spans:
            people.setdefault(person, []).append((start, end, t.id))
            all_events += [(start, 1), (end, -1)]
    for person, spans in people.items():
        spans.sort()
        for a, b in zip(spans, spans[1:]):
            if b[0] < a[1]:
                v.append(f"人工操作冲突: 操作者{person} {a[2]} 与 {b[2]}")
    occupied = 0
    for _, delta in sorted(all_events):
        occupied += delta
        if occupied > count:
            v.append(f"人工超过人数容量{count}")
            break
    # 5) 依赖（默认等待前置完成；显式“同时”仅要求前置开始）
    for t in res.tasks:
        for d in t.deps:
            src = by_id.get(d)
            if not src:
                v.append(f"步骤依赖不存在: {t.id} -> {d}")
                continue
            soft = t.start_dep_only
            if t.start < (src.start if soft else src.end):
                v.append(f"依赖违反: {t.id} 早于前置 {d} {'开始' if soft else '完成'}")
    for fault in cfg.get("faults", []):
        for t in res.tasks:
            if t.kind not in ("device", "preheat", "wait"):
                continue
            if fault["device"] not in (t.device_type, t.resource):
                continue
            if t.start < fault["end"] and t.end > fault["start"]:
                v.append(f"设备故障时段冲突: {t.id} 与 {fault['device']}")
    return v
