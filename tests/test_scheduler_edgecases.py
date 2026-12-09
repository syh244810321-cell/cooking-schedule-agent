"""Resource validation and preheat must agree with the solver's schedule."""

from app.schemas import ParsedRecipe, ParsedStep, ScheduleResult, SolvedTask
from app.scheduler.model import plan_recipes, repair_plan
from app.services.notifications import build_notifications
from app.scheduler.validator import validate


def _recipe(name: str, steps: list[ParsedStep]) -> ParsedRecipe:
    return ParsedRecipe(recipe_id=name, name=name, steps=steps)


def test_default_steam_temperature_agrees_with_resource_validator():
    unknown = _recipe("未写温度", [ParsedStep(
        index=0, raw="蒸10分钟", action="蒸制", device_type="蒸箱",
        duration_min=10, needs_human=False)])
    explicit = _recipe("明确温度", [ParsedStep(
        index=0, raw="100℃蒸10分钟", action="蒸制", device_type="蒸箱",
        temperature_c=100, duration_min=10, needs_human=False)])

    result, violations = plan_recipes([unknown, explicit],
                                      {"steamer_layers": 2}, return_violations=True)

    assert result.makespan == 10
    assert violations == []


def test_oven_task_starts_after_its_preheat_even_when_marked_simultaneous():
    recipe = _recipe("同时预热", [
        ParsedStep(index=0, raw="准备食材", action="处理", device_type="人工",
                   duration_min=1, needs_human=True),
        ParsedStep(index=1, raw="同时放入烤箱以180℃烤5分钟", action="烤制",
                   device_type="烤箱", temperature_c=180, duration_min=5,
                   depends_on=[0], start_dep_only=True, needs_human=False),
    ])

    result, violations = plan_recipes([recipe], return_violations=True)
    preheat = next(t for t in result.tasks if t.kind == "preheat")
    cook = next(t for t in result.tasks if t.id == "同时预热#1")

    assert violations == []
    assert preheat.end <= cook.start

def _loaded_oven(name="饼干", *, explicit=False, cold=False):
    steps = [
        ParsedStep(index=0, raw="压模摆盘", duration_min=14, needs_human=True),
        ParsedStep(index=1, raw="推盘入烤箱", duration_min=2, needs_human=True, depends_on=[0]),
        ParsedStep(index=2, raw="选择常规烘焙，以180℃烤12分钟" + ("，无需预热" if cold else ""),
                   duration_min=12, device_type="烤箱", action="烤制",
                   device_mode="常规烘焙", temperature_c=180, depends_on=[1]),
    ]
    if explicit:
        steps[1].index, steps[1].depends_on = 2, [0, 1]
        steps[2].index, steps[2].depends_on = 3, [2]
        steps.insert(1, ParsedStep(index=1, raw="提前预热烤箱至180℃，预热8分钟",
                                   duration_min=8, device_type="烤箱", action="预热",
                                   temperature_c=180))
    return _recipe(name, steps)


def test_preheating_overlaps_prep_without_shortening_bake_or_reordering_load():
    recipe = _loaded_oven()
    cfg = {"oven_preheat_min": 10, "phase2_slack_min": 0}
    result, issues = plan_recipes([recipe], cfg, return_violations=True)
    assert issues == []
    by_id = {task.id: task for task in result.tasks}
    prep, load, cook = (by_id[f"{recipe.name}#{i}"] for i in range(3))
    preheat = by_id[f"{recipe.name}#preheat"]
    assert preheat.start < prep.end == preheat.end == load.start
    assert cook.start == load.end and cook.duration == 12
    assert result.makespan == 28
    notes = {note["title"]: note for note in build_notifications(result)}
    assert notes["预热提醒"]["offset_min"] == preheat.start
    assert notes["入炉提醒"]["offset_min"] == load.start
    tampered = result.model_copy(deep=True)
    next(t for t in tampered.tasks if t.id == cook.id).oven_preheat_id = None
    assert any("预热" in issue for issue in validate(tampered, cfg))


def test_recipe_preheat_is_reused_and_cold_start_has_no_synthetic_preheat():
    result, issues = plan_recipes([_loaded_oven(explicit=True)], return_violations=True)
    assert not issues
    preheats = [t for t in result.tasks if t.kind == "preheat"]
    assert [(t.id, t.duration) for t in preheats] == [("饼干#1", 8)]
    cold, issues = plan_recipes([_loaded_oven(cold=True)], return_violations=True)
    assert not issues and not any(t.kind == "preheat" for t in cold.tasks)


def test_ongoing_preheat_survives_delay_and_insertion():
    recipe = _loaded_oven()
    result = plan_recipes([recipe], {"oven_preheat_min": 10})
    preheat = next(t for t in result.tasks if t.kind == "preheat")
    now = preheat.start + 1
    for recipes in ([recipe], [recipe, _loaded_oven("加菜")]):
        repaired, issues = repair_plan(recipes, result, now, {"oven_preheat_min": 10},
                                       return_violations=True, earliest_start=now + 5)
        assert not issues
        copied = next(t for t in repaired.tasks if t.id == preheat.id)
        assert (copied.start, copied.end, copied.operator_id) == (preheat.start, preheat.end, preheat.operator_id)
        for t in repaired.tasks:
            if t.oven_preheat_id:
                ready = next(p for p in repaired.tasks if p.id == t.oven_preheat_id)
                load = next(p for p in repaired.tasks if p.id == t.oven_load_id)
                assert ready.end <= load.start


def test_outage_after_preheat_recovers_with_a_new_interval():
    recipe = _loaded_oven()
    result = plan_recipes([recipe], {"oven_preheat_min": 10})
    old = next(t for t in result.tasks if t.kind == "preheat")
    cfg = {"oven_preheat_min": 10, "faults": [{"device": "烤箱", "start": old.end, "end": old.end + 5}]}
    repaired, issues = repair_plan([recipe], result, old.end, cfg, return_violations=True)
    assert not issues
    by_id = {task.id: task for task in repaired.tasks}
    assert by_id[old.id].start == old.start
    recovery = by_id[by_id["饼干#2"].oven_preheat_id]
    assert recovery.id != old.id and recovery.start >= old.end + 5
    assert recovery.end <= by_id["饼干#1"].start
    later, issues = repair_plan([recipe], repaired, recovery.start + 1, cfg, return_violations=True)
    assert not issues
    assert next(t for t in later.tasks if t.id == recovery.id).start == recovery.start
    assert sum(t.kind == "preheat" for t in later.tasks) == 2


def test_validator_checks_exclusive_oven_and_fridge_capacity():
    tasks = [
        SolvedTask(id=f"烤菜{i}#0", dish=f"烤菜{i}", seq=0, action="烤制", kind="device",
                   device_type="烤箱", temperature_c=180, duration=10,
                   start=0, end=10, resource="烤箱") for i in (1, 2)
    ] + [
        SolvedTask(id=f"冷菜{i}#0", dish=f"冷菜{i}", seq=0, action="腌制", kind="wait",
                   device_type="冰箱", duration=10, start=0, end=10, resource="冰箱")
        for i in (1, 2)
    ]
    result = ScheduleResult(tasks=tasks, makespan=10, dish_end={}, dish_start={},
                            dish_serial_sum=40, dish_main_device={}, spread=0, solve_ms=0)

    violations = validate(result, {"shared_steam": False, "oven_layers": 2,
                                   "steamer_layers": 2, "fridge": 1})

    assert any("烤箱" in issue and "互斥" in issue for issue in violations)
    assert any("冰箱" in issue and "容量" in issue for issue in violations)
