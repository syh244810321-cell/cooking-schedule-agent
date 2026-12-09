"""Oven preparation and recovery for the single configured oven cavity."""
import re

from .. import config
from ..schemas import SolvedTask, TaskSpec
from ..services.normalize import extract_duration_min, extract_temperature, is_blackbox, map_mode
from .human import detail_task

NO_PREHEAT = re.compile(r"(?:无需|不用|不需(?:要)?|不必|不(?:用)?提前)预热|冷炉(?:入炉|入烤箱|起烤)|程序(?:自带|自动)预热")
EXPLICIT_PREHEAT = re.compile(r"(?:^|[，。；])\s*(?:(?:先|提前|同时|并|将|把|空炉)\s*)*(?:预热(?:烤箱|至|到|\s*\d)|烤箱(?:提前|先)?预热)")
OVEN_LOAD = re.compile(r"(?:放|推|送|移|装)(?:盘|烤盘)?(?:回|入|进).{0,12}烤箱")


def is_oven_load(text: str) -> bool:
    return bool(OVEN_LOAD.search(text) and not is_blackbox(text)
                and extract_duration_min(text)[0] is None and extract_temperature(text) is None
                and not re.search(r"取出|继续(?:烤|烘焙)|(?:开始|启动)(?:烤|烘焙)", text))


def add_preheat(tasks: list[TaskSpec], cfg: dict,
                previous: dict[str, SolvedTask] | None = None,
                fixed: dict[str, tuple[int, int]] | None = None) -> list[TaskSpec]:
    """Keep ingredient prerequisites on loading, and model the oven separately."""
    out = list(tasks)
    by_id = {t.id: t for t in tasks}
    cooks = {}
    for item in tasks:
        if item.kind == "device" and item.device_type == "烤箱":
            cooks.setdefault(item.dish, []).append(item)

    previous = previous or {}
    fixed = fixed or {}
    outages = [f for f in cfg.get("faults", []) if f["device"] == "烤箱"]
    for dish, oven_tasks in cooks.items():
        cook = min(oven_tasks, key=lambda t: t.seq)
        predecessors = [by_id[d] for d in cook.deps if d in by_id]
        load = next((t for t in predecessors if t.device_type == "人工" and is_oven_load(t.text)), None)
        entry = load or cook
        explicit = max(
            (t for t in tasks if t.dish == dish and t.kind == "preheat"
             and t.device_type == "烤箱" and t.seq < entry.seq),
            key=lambda t: t.seq, default=None,
        )
        if explicit is None and any(NO_PREHEAT.search(t.text) for t in (entry, cook)):
            continue
        old_cook = previous.get(cook.id)
        original_preheat = previous.get(f"{dish}#preheat")
        retained_parallel = original_preheat is not None and not original_preheat.deps
        parallel = (len(cooks) == 1 and bool(extract_temperature(cook.text) and map_mode(cook.text))
                    and not is_blackbox(cook.text))
        if explicit is None:
            temperature = cook.temperature_c or 180
            preheat = TaskSpec(
                id=f"{dish}#preheat", dish=dish, seq=entry.seq - 1, action="预热",
                kind="preheat", device_type="烤箱", device_mode=cook.device_mode,
                temperature_c=temperature, duration=cfg.get("oven_preheat_min", config.OVEN_PREHEAT_MIN),
                deps=[] if parallel or retained_parallel else entry.deps[:],
                start_dep=False, text=f"预热烤箱至{temperature}℃",
            )
            detail_task(preheat, enabled=cfg.get("human_detail", False))
            out.append(preheat)
        else:
            preheat = explicit
            source_temperature = extract_temperature(preheat.text)
            if source_temperature and cook.temperature_c and source_temperature != cook.temperature_c:
                raise RuntimeError(f"{dish}预热温度与首次烘烤温度不一致，请核对菜谱")
            preheat.temperature_c = source_temperature or cook.temperature_c or 180
            preheat.device_mode = map_mode(preheat.text) or cook.device_mode

        # A completed or ongoing preheat remains in the execution history. If a
        # later outage invalidates it, reserve a new preheat after the outage.
        used_preheat = preheat
        if old_cook and old_cook.oven_preheat_id and old_cook.oven_preheat_id != preheat.id:
            for old in previous.values():
                if old.id in fixed and old.id.startswith(f"{dish}#reheat-"):
                    recovered = TaskSpec(**old.model_dump(), start_dep=old.start_dep_only)
                    out.append(recovered)
                    if old.id == old_cook.oven_preheat_id:
                        used_preheat = recovered

        if entry.id not in fixed and used_preheat.id in fixed:
            after = max((f["end"] for f in outages if f["start"] >= fixed[used_preheat.id][1]), default=None)
            if after is not None:
                used_preheat = preheat.model_copy(update={
                    "id": f"{dish}#reheat-{after}",
                    "deps": [used_preheat.id],
                    "not_before": after,
                    "start_dep": False,
                })
                out.append(used_preheat)

        if used_preheat.id not in entry.deps:
            entry.deps = [*entry.deps, used_preheat.id]
        entry.start_dep = False
        if load:
            cook.start_dep = False
        cook.oven_preheat_id = used_preheat.id
        cook.oven_load_id = load.id if load else None
    return out
