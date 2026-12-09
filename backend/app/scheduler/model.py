"""CP-SAT 排程引擎（核心竞争力）。

建模 = 柔性作业车间 + 累积资源：
- 灶眼：N 个实例互斥（optional interval + AddNoOverlap）
- 蒸烤箱：层容量 Cumulative；同温度任务可共享腔体（赛题仅禁"不同温度同时蒸制"），
  跨温度类别两两互斥；可配置退化为完全互斥
- 冰箱：容量 Cumulative（可同时存放多份腌制/冷藏）
- 人工：默认1人；扩展配置按操作者互斥并校验总容量，无人值守空档可并行
- 依赖：菜内默认前一步完成后执行；
  "同时"类步骤与前一设备步骤并行（开始对齐）
目标：先最小化 makespan，再在限时内压同出锅差；动态重排先最小化移动任务数。
重排 repair：已完成任务硬固定、进行中任务保持占用，目标加"移动任务数最少"。
"""
import time
import re

from ortools.sat.python import cp_model

from .. import config
from ..schemas import HumanSegment, ParsedRecipe, ScheduleResult, SolvedTask, TaskSpec
from ..services.normalize import is_blackbox
from .validator import validate
from .human import detail_task, task_spans, check_graph
from .oven import add_preheat
from .preparation import advance_steps, all_advance_steps, all_preparation_notes, current_timing_policy

# 蒸烤箱默认温度类（缺省温度时按动作给默认类）
DEFAULT_TEMP_CLASS = {"蒸制": 100, "烤制": 180, "预热": 180}


def build_tasks(parsed_list: list[ParsedRecipe], inline_marinate: bool | None = None,
                inline_max: int | None = None, device_cfg: dict | None = None) -> list[TaskSpec]:
    tasks: list[TaskSpec] = []
    cfg = device_cfg or {}
    for pr in parsed_list:
        dish_tasks: list[TaskSpec] = []
        advance_ids = {a["id"] for a in advance_steps(pr, inline_marinate, inline_max)}
        for s in pr.steps:
            if f"{pr.name}#{s.index}" in advance_ids:
                continue
            kind = "wait" if s.action == "腌制" else (
                "finish" if s.action == "出锅" else ("prep" if s.device_type == "人工" else "device"))
            if cfg.get("oven_preheat_parallel", True) and s.action == "预热" and s.device_type == "烤箱":
                kind = "preheat"
            dur = max(1, s.duration_min)
            # 人工占用细化：有人值守=全程；蒸/烤放入=1min；腌制操作=2min
            needs_human = s.needs_human or kind in ("prep", "finish")
            if not needs_human:
                if kind in ("device", "preheat"):
                    hm = config.HUMAN_PLACE_MIN
                elif kind == "wait":
                    hm = config.HUMAN_MARINATE_MIN
                else:
                    hm = 0
            else:
                hm = dur
            t = TaskSpec(
                id=f"{pr.name}#{s.index}", dish=pr.name, seq=s.index, action=s.action,
                kind=kind, device_type=s.device_type, device_mode=s.device_mode,
                temperature_c=s.temperature_c, fire_level=s.fire_level, duration=dur,
                needs_human=needs_human, human_minutes=hm, shared_ok=True,
                deps=[f"{pr.name}#{d}" for d in s.depends_on
                      if f"{pr.name}#{d}" not in advance_ids],
                start_dep=s.start_dep_only, text=s.raw,
            )
            t.resource_units = pr.portion_profile.get("capacity_units", 1)
            before = [x for x in pr.steps if x.index in s.depends_on]
            after = [x for x in pr.steps if s.index in x.depends_on]
            explicit_load = any(x.device_type == "人工" and re.search("放入|放进|送入", x.raw) for x in before)
            explicit_unload = any(x.device_type == "人工" and re.search("取出|端出|装盘|出锅", x.raw) for x in after)
            detail_task(t, enabled=cfg.get("human_detail", False),
                        mid=s.mid_intervention or bool(re.search("翻面|翻拌|刷料|搅拌", s.raw)),
                        load=0 if explicit_load else 1, unload=0 if explicit_unload else 1)
            if (t.kind == "wait" and t.human_minutes == 2 and dur >= 3
                    and s.source == "source-correction-v2" and "粉丝放入温水浸泡" in s.raw):
                t.human_segments = [HumanSegment(offset=0, duration=1, label="把粉丝放入温水"),
                                    HumanSegment(offset=dur - 1, duration=1, label="捞出粉丝沥水")]
            dish_tasks.append(t)
        # “同时”并行：文本含“同时”的任务改为开始对齐其前置
        for t in dish_tasks:
            if "同时" in t.text and t.deps:
                t.deps = [t.deps[0]]
                t.start_dep = True
        tasks.extend(dish_tasks)
    return tasks


def _temp_class(t: TaskSpec) -> int:
    if t.temperature_c:
        return t.temperature_c
    return DEFAULT_TEMP_CLASS.get(t.action, 100)


def plan_recipes(parsed_list: list[ParsedRecipe], device_cfg: dict | None = None,
                 return_violations: bool = False) -> ScheduleResult | tuple[ScheduleResult, list[str]]:
    cfg = {**_default_device_cfg(), **(device_cfg or {})}
    tasks = build_tasks(parsed_list, device_cfg=cfg)
    tasks = _add_preheat(tasks, cfg)
    res, violations = _solve(tasks, cfg, None, None, None)
    res.advance_preparation = all_advance_steps(parsed_list)
    res.preparation_notes = all_preparation_notes(parsed_list)
    res.timing_policy = current_timing_policy()
    if return_violations:
        return res, violations
    return res


def repair_plan(parsed_list: list[ParsedRecipe], prev: ScheduleResult, now: int,
                device_cfg: dict | None = None,
                return_violations: bool = False, earliest_start: int | None = None,
                completed_ids: set[str] | None = None) -> ScheduleResult | tuple[ScheduleResult, list[str]]:
    """动态重排：now 为相对原排程起点的分钟。已完成/进行中硬固定，未开始给 hint，
    目标加入"移动任务数最少"（最小扰动原则）。"""
    cfg = {**_default_device_cfg(), **(device_cfg or {})}
    if prev.oven_policy == "legacy":
        cfg["oven_preheat_parallel"] = False
    tasks = build_tasks(parsed_list, device_cfg=cfg)
    prev_by_id = {t.id: t for t in prev.tasks}
    completed_ids = completed_ids or set()
    if completed_ids:
        now = max([now, *(p.end for tid, p in prev_by_id.items() if tid in completed_ids)])
    earliest_start = max(now, earliest_start or now)
    fixed: dict[str, tuple[int, int]] = {}
    hint: dict[str, int] = {}
    for p in prev.tasks:
        if p.id in completed_ids or p.end <= now or p.start < now:
            fixed[p.id] = (p.start, p.end)
        else:
            hint[p.id] = p.start
    tasks = _add_preheat(tasks, cfg, prev_by_id, fixed)
    task_ids = {t.id for t in tasks}
    fixed = {tid: times for tid, times in fixed.items() if tid in task_ids}
    cfg["frozen_resources"] = {tid: prev_by_id[tid].resource for tid in fixed}
    cfg["frozen_operators"] = {tid: prev_by_id[tid].operator_id or 1 for tid in fixed if prev_by_id[tid].human_intervals()}
    res, violations = _try_solve_repair(tasks, cfg, fixed, hint, prev, now, earliest_start)
    res.advance_preparation = all_advance_steps(parsed_list)
    res.preparation_notes = all_preparation_notes(parsed_list)
    res.timing_policy = current_timing_policy()
    moved = 0
    for s in res.tasks:
        p = prev_by_id.get(s.id)
        if p and p.start > now and p.start != s.start:
            moved += 1
    res.objective_note += f"; repair@now={now}min moved={moved}"
    if return_violations:
        return res, violations
    return res


def _try_solve_repair(tasks, cfg, fixed, hint, prev, now, earliest_start):
    """Never silently unfreeze in-progress tasks to manufacture a feasible repair."""
    return _solve(tasks, cfg, fixed, hint, prev, repair=True, earliest_start=earliest_start)


def _add_preheat(tasks: list[TaskSpec], cfg: dict, previous=None, fixed=None) -> list[TaskSpec]:
    if cfg.get("oven_preheat_parallel", True):
        return add_preheat(tasks, cfg, previous, fixed)
    # Keep the task graph used by legacy schedules and the comparison baseline.
    out = list(tasks)
    for dish in {t.dish for t in tasks}:
        oven_tasks = [t for t in tasks if t.dish == dish and t.device_type == "烤箱" and t.kind == "device"]
        if not oven_tasks:
            continue
        first = min(oven_tasks, key=lambda t: t.seq)
        original_start_dep = first.start_dep
        ph = TaskSpec(
            id=f"{dish}#preheat", dish=dish, seq=first.seq - 1 if first.seq > 0 else -1,
            action="预热", kind="preheat", device_type="烤箱",
            device_mode=first.device_mode, temperature_c=first.temperature_c or 180,
            duration=cfg.get("oven_preheat_min", config.OVEN_PREHEAT_MIN), needs_human=False, shared_ok=False,
            deps=[d for d in first.deps if d != first.id],
            start_dep=original_start_dep,
            text=f"预热烤箱至{first.temperature_c or 180}℃",
        )
        ph.deps = [d for d in ph.deps if d != first.id]
        first.deps = [ph.id]
        first.start_dep = False
        # 预热插入到原首步骤之前：预热依赖原首步骤的前置
        detail_task(ph, enabled=cfg.get("human_detail", False))
        out.append(ph)
    return out


def _default_device_cfg() -> dict:
    return {
        "burners": config.BURNER_COUNT,
        "steamer_layers": config.STEAMER_LAYERS,
        "oven_layers": config.OVEN_LAYERS,
        "fridge": config.FRIDGE_CAPACITY,
        "shared_steam": config.ENABLE_SHARED_STEAM,
        "operator_count": 1,
        "human_detail": False,
    }


def _solve(tasks: list[TaskSpec], cfg: dict, fixed: dict[str, tuple[int, int]] | None,
           hint: dict[str, int] | None, prev: ScheduleResult | None, repair: bool = False,
           earliest_start: int = 0):
    t0 = time.perf_counter()
    fixed = fixed or {}
    hint = hint or {}
    if not tasks:
        return ScheduleResult(tasks=[], makespan=0, dish_end={}, dish_start={},
                              dish_serial_sum=0, dish_main_device={}, spread=0, solve_ms=0), []
    check_graph(tasks)
    operator_count = cfg.get("operator_count", 1)
    if type(operator_count) is not int or not 1 <= operator_count <= 4:
        raise RuntimeError("下厨人数须为1至4名操作者")
    if any(type(t.resource_units) is not int or t.resource_units < 1 for t in tasks):
        raise RuntimeError("层位占用必须是正整数")
    constraints = cfg.get("task_constraints", {})
    horizon = max([earliest_start, *(end for _, end in fixed.values()), *(f["end"] for f in cfg.get("faults", [])),
                   *(c["start"] for c in constraints.values())]) + sum(t.duration for t in tasks) + 120
    m = cp_model.CpModel()
    starts, intervals = {}, {}
    fault_windows = {}
    by_id = {t.id: t for t in tasks}
    for fault in sorted(cfg.get("faults", []), key=lambda item: item["start"]):
        batches = fault_windows.setdefault(fault["device"], [])
        if batches and fault["start"] <= batches[-1][1]:
            batches[-1][1] = max(batches[-1][1], fault["end"])
        else:
            batches.append([fault["start"], fault["end"]])
    faults = {device: [m.NewFixedSizeIntervalVar(start, end - start, f"fault[{device},{i}]")
                       for i, (start, end) in enumerate(batches)]
              for device, batches in fault_windows.items()}

    for t in tasks:
        if t.id in fixed:
            s0, e0 = fixed[t.id]
            s = m.NewIntVar(s0, s0, f"s[{t.id}]")
            e = m.NewIntVar(e0, e0, f"e[{t.id}]")
        else:
            s = m.NewIntVar(earliest_start, horizon, f"s[{t.id}]")
            e = m.NewIntVar(t.duration, horizon + t.duration, f"e[{t.id}]")
        if t.not_before:
            m.Add(s >= t.not_before)
        if t.id in constraints:
            m.Add(s == constraints[t.id]["start"])
        m.Add(e == s + t.duration)
        starts[t.id] = s
        intervals[t.id] = m.NewIntervalVar(s, t.duration, e, f"iv[{t.id}]")

    dish_ids = sorted({t.dish for t in tasks})
    # Assign every human-bearing task to a named operator. Separated handling
    # phases share the operator; unattended gaps remain available for other work.
    human_ivs, human_demands, operator_presence = [], [], {}
    per_operator = {i: [] for i in range(1, operator_count + 1)}
    for t in tasks:
        spans = task_spans(t)
        if not spans:
            continue
        for i in per_operator:
            operator_presence[t.id, i] = m.NewBoolVar(f"operator[{t.id},{i}]")
        m.AddExactlyOne([operator_presence[t.id, i] for i in per_operator])
        frozen_operator = cfg.get("frozen_operators", {}).get(t.id)
        if frozen_operator:
            if frozen_operator not in per_operator:
                raise RuntimeError("冻结任务的操作者不在当前人数配置中")
            m.Add(operator_presence[t.id, frozen_operator] == 1)
        for part, (offset, duration) in enumerate(spans):
            human_ivs.append(m.NewIntervalVar(starts[t.id] + offset, duration,
                starts[t.id] + offset + duration, f"human[{t.id},{part}]"))
            human_demands.append(1)
            for i in per_operator:
                per_operator[i].append(m.NewOptionalIntervalVar(starts[t.id] + offset, duration,
                    starts[t.id] + offset + duration, operator_presence[t.id, i], f"person[{t.id},{part},{i}]"))
    if human_ivs:
        m.AddCumulative(human_ivs, human_demands, operator_count)
    for intervals_for_person in per_operator.values():
        m.AddNoOverlap(intervals_for_person)

    # ---- 灶眼：多实例互斥（optional interval 柔性分配）----
    burner_tasks = [t for t in tasks if t.device_type == "灶具" and t.kind == "device"]
    presence = {}
    for t in burner_tasks:
        for b in range(1, cfg["burners"] + 1):
            presence[(t.id, b)] = m.NewBoolVar(f"p[{t.id},{b}]")
        m.AddExactlyOne([presence[(t.id, b)] for b in range(1, cfg["burners"] + 1)])
        resource = cfg.get("frozen_resources", {}).get(t.id) or constraints.get(t.id, {}).get("resource")
        if resource:
            for b in range(1, cfg["burners"] + 1):
                m.Add(presence[(t.id, b)] == int(resource == f"灶眼-{b}"))
    for b in range(1, cfg["burners"] + 1):
        ivs = list(faults.get("灶具", [])) + list(faults.get(f"灶眼-{b}", []))
        for t in burner_tasks:
            lit = presence[(t.id, b)]
            ivs.append(m.NewOptionalIntervalVar(starts[t.id], t.duration,
                                                starts[t.id] + t.duration, lit, f"ivb[{t.id},{b}]"))
        if len(ivs) > 1:
            m.AddNoOverlap(ivs)

    # The oven stays reserved from the end of preheating through loading.
    oven_holds, preheat_idle = [], []
    for t in tasks:
        if not t.oven_preheat_id:
            continue
        heated = intervals[t.oven_preheat_id].EndExpr()
        loading = starts[t.oven_load_id or t.id]
        wait = m.NewIntVar(0, horizon, f"oven_idle[{t.id}]")
        hold = m.NewIntVar(0, horizon, f"oven_hold[{t.id}]")
        m.Add(wait == loading - heated)
        oven_holds.append(m.NewIntervalVar(heated, hold, starts[t.id], f"oven_hold_iv[{t.id}]"))
        preheat_idle.append(wait)

    # ---- 蒸烤箱：层容量 + 温度类互斥 ----
    for dev, layers_key in (("蒸箱", "steamer_layers"), ("烤箱", "oven_layers")):
        dev_tasks = [t for t in tasks if t.device_type == dev and t.kind in ("device", "preheat")]
        if not dev_tasks:
            continue
        layers = cfg[layers_key]
        holds = oven_holds if dev == "烤箱" else []
        denied = faults.get(dev, []) + holds
        modern_oven = dev == "烤箱" and cfg.get("oven_preheat_parallel", True)
        if any(t.resource_units > layers for t in dev_tasks if t.kind != "preheat"):
            raise RuntimeError(f"{dev}任务层位超过设备容量")
        if cfg.get("shared_steam", True):
            dev_ivs = [intervals[t.id] for t in dev_tasks]
            demands = [layers if modern_oven and (t.kind == "preheat" or is_blackbox(t.text))
                       else t.resource_units for t in dev_tasks]
            m.AddCumulative(dev_ivs + denied, demands + [layers] * len(denied), layers)
            # 跨温度类两两互斥
            for i in range(len(dev_tasks)):
                for j in range(i + 1, len(dev_tasks)):
                    a, b_ = dev_tasks[i], dev_tasks[j]
                    if (_temp_class(a) != _temp_class(b_)
                            or (modern_oven and a.device_mode != b_.device_mode)):
                        ov = m.NewBoolVar(f"ov[{a.id},{b_.id}]")
                        m.Add(starts[b_.id] >= intervals[a.id].EndExpr()).OnlyEnforceIf(ov)
                        m.Add(starts[a.id] >= intervals[b_.id].EndExpr()).OnlyEnforceIf(ov.Not())
        else:
            m.AddNoOverlap([intervals[t.id] for t in dev_tasks] + denied)

    # ---- 冰箱：容量累积 ----
    fridge_tasks = [t for t in tasks if t.device_type == "冰箱"]
    if fridge_tasks:
        m.AddCumulative([intervals[t.id] for t in fridge_tasks] + faults.get("冰箱", []),
                        [1] * len(fridge_tasks) + [cfg["fridge"]] * len(faults.get("冰箱", [])),
                        cfg["fridge"])

    # 单台辅助设备：明确请求占用时互斥，故障区间同样阻塞。
    for dev in ("烟机", "洗碗机", "净咖一体机"):
        dev_tasks = [t for t in tasks if t.device_type == dev]
        if dev_tasks:
            m.AddNoOverlap([intervals[t.id] for t in dev_tasks] + faults.get(dev, []))

    # ---- 依赖 ----
    for t in tasks:
        for d in t.deps:
            src = by_id[d]
            start_dep = t.start_dep
            if start_dep:
                m.Add(starts[t.id] >= starts[src.id])
            else:
                m.Add(starts[t.id] >= starts[src.id] + src.duration)

    # ---- 目标 ----
    dish_ends = {}
    for dish in dish_ids:
        ends = [starts[t.id] + t.duration for t in tasks if t.dish == dish]
        de = m.NewIntVar(0, horizon + 7200, f"dish_end[{dish}]")
        m.AddMaxEquality(de, ends)
        dish_ends[dish] = de
    makespan = m.NewIntVar(0, horizon + 7200, "makespan")
    m.AddMaxEquality(makespan, [dish_ends[d] for d in dish_ids])
    min_end = m.NewIntVar(0, horizon + 7200, "min_dish_end")
    m.AddMinEquality(min_end, [dish_ends[d] for d in dish_ids])
    spread = makespan - min_end

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = config.SOLVER_WORKERS
    statuses = []
    best = None

    def solve_stage(label: str) -> bool:
        nonlocal best
        remaining = cfg.get("solver_time_limit_s", config.SOLVER_TIME_LIMIT_S) - (time.perf_counter() - t0)
        if remaining <= 0:
            statuses.append(f"{label}:TIMEOUT")
            return False
        solver.parameters.max_time_in_seconds = remaining
        status = solver.Solve(m)
        statuses.append(f"{label}:{solver.StatusName(status)}")
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return False
        best = {
            "starts": {t.id: int(solver.Value(starts[t.id])) for t in tasks},
            "operators": {key: int(solver.Value(var)) for key, var in operator_presence.items()},
            "burners": {key: int(solver.Value(var)) for key, var in presence.items()},
            "makespan": int(solver.Value(makespan)),
            "dish_end": {d: int(solver.Value(dish_ends[d])) for d in dish_ids},
            "spread": int(solver.Value(spread)),
        }
        return True

    if cfg.get("max_makespan") is not None:
        m.Add(makespan <= cfg["max_makespan"])
    m.Minimize(makespan)
    if not solve_stage("makespan"):
        raise RuntimeError(f"CP-SAT 无可行解: {statuses[-1]}")
    c_star = best["makespan"]
    m.Add(makespan <= c_star + max(0, cfg.get("phase2_slack_min", config.PHASE2_SLACK_MIN)))
    if repair and prev:
        moved = []
        for t in tasks:
            if t.id in hint:
                b = m.NewBoolVar(f"moved[{t.id}]")
                m.Add(starts[t.id] != hint[t.id]).OnlyEnforceIf(b)
                m.Add(starts[t.id] == hint[t.id]).OnlyEnforceIf(b.Not())
                moved.append(b)
        if moved:
            m.Minimize(sum(moved))
            if solve_stage("moved"):
                m.Add(sum(moved) <= sum(int(best["starts"][t.id] != hint[t.id]) for t in tasks if t.id in hint))
    m.Minimize(spread)
    if solve_stage("spread"):
        # 同出锅差相同的可行解可能故意拖长全餐；最后再压回总完成时间。
        m.Add(spread <= best["spread"])
        m.Minimize(makespan * (horizon * len(preheat_idle) + 1) + sum(preheat_idle))
        solve_stage("finish_early")

    solved = []
    for t in tasks:
        s_val = best["starts"][t.id]
        res_name = t.device_type
        if t.device_type == "灶具":
            for b in range(1, cfg["burners"] + 1):
                if best["burners"][(t.id, b)]:
                    res_name = f"灶眼-{b}"
                    break
        operator_id = next((i for i in range(1, operator_count + 1)
                            if (t.id, i) in operator_presence and best["operators"][t.id, i]), None)
        solved.append(SolvedTask(
            id=t.id, dish=t.dish, seq=t.seq, action=t.action, kind=t.kind,
            device_type=t.device_type, device_mode=t.device_mode,
            temperature_c=t.temperature_c, fire_level=t.fire_level, duration=t.duration,
            needs_human=t.needs_human, start=s_val, end=s_val + t.duration, resource=res_name,
            text=t.text, deps=t.deps, start_dep_only=t.start_dep,
            human_minutes=t.human_minutes, operator_id=operator_id,
            human_segments=t.human_segments, process_duration=t.process_duration, resource_units=t.resource_units,
            oven_preheat_id=t.oven_preheat_id, oven_load_id=t.oven_load_id,
        ))
    solve_ms = int((time.perf_counter() - t0) * 1000)
    dish_start = {d: min(s.start for s in solved if s.dish == d) for d in dish_ids}
    serial = 0
    main_dev = {}
    for d in dish_ids:
        dts = [s for s in solved if s.dish == d]
        serial += sum(s.duration for s in dts)
        dev_time: dict[str, int] = {}
        for s in dts:
            if s.device_type in ("灶具", "蒸箱", "烤箱"):
                dev_time[s.device_type] = dev_time.get(s.device_type, 0) + s.duration
        main_dev[d] = max(dev_time, key=dev_time.get) if dev_time else "灶具"
    result = ScheduleResult(
        tasks=solved, makespan=best["makespan"],
        dish_end=best["dish_end"],
        dish_start=dish_start, dish_serial_sum=serial, dish_main_device=main_dev,
        spread=best["spread"], solve_ms=solve_ms,
        objective_note="; ".join(statuses),
        optimal_proven=all(s.endswith(":OPTIMAL") for s in statuses),
        operator_count=operator_count, human_detail=cfg.get("human_detail", False),
        oven_policy="preheat-v2" if cfg.get("oven_preheat_parallel", True) else "legacy",
    )
    violations = validate(result, cfg)
    return result, violations
