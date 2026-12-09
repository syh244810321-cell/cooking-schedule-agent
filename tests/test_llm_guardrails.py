"""LLM 返回看似合法却会拖长排程的参数时，保留确定性基线。"""
from app.schemas import ParsedRecipe, ParsedStep
from app.services import param_backfill


def test_llm_only_fills_missing_device_temperature(monkeypatch):
    recipe = ParsedRecipe(recipe_id="test", name="样例", steps=[
        ParsedStep(index=0, raw="处理食材", device_type="人工", action="处理",
                   needs_human=True, duration_min=5, source="prior"),
        ParsedStep(index=1, raw="烤至金黄", device_type="烤箱", action="烤制",
                   duration_min=20, source="prior"),
        ParsedStep(index=2, raw="普通蒸", device_type="蒸箱", action="蒸制",
                   device_mode="普通蒸", duration_min=15, source="prior"),
        ParsedStep(index=3, raw="180℃烤5分钟", device_type="烤箱", action="烤制",
                   temperature_c=180, duration_min=5, source="rule"),
    ])

    def model_reply(*_args, **_kwargs):
        return {"steps": [
            {"index": 0, "temperature": 200, "duration_min": 60},
            {"index": 1, "temperature": 200, "duration_min": 120,
             "device": "人工", "needs_human": True},
            {"index": 2, "temperature": 150, "duration_min": 90},
            {"index": 3, "temperature": 70, "duration_min": 60},
        ]}

    monkeypatch.setattr(param_backfill, "chat_json", model_reply)
    param_backfill._llm_polish(recipe)

    manual, oven, steam, explicit = recipe.steps
    assert (manual.duration_min, manual.temperature_c, manual.source) == (5, None, "prior")
    assert (oven.duration_min, oven.temperature_c, oven.device_type,
            oven.needs_human, oven.source) == (20, 200, "烤箱", False, "llm")
    assert (steam.duration_min, steam.temperature_c, steam.source) == (15, None, "prior")
    assert (explicit.duration_min, explicit.temperature_c, explicit.source) == (5, 180, "rule")


def test_llm_mode_must_match_device_and_existing_temperature(monkeypatch):
    recipe = ParsedRecipe(recipe_id="mode", name="样例", steps=[
        ParsedStep(index=0, raw="蒸熟", device_type="蒸箱", action="蒸制",
                   temperature_c=100, duration_min=15, source="prior"),
        ParsedStep(index=1, raw="烤熟", device_type="烤箱", action="烤制",
                   temperature_c=180, duration_min=20, source="prior"),
    ])
    monkeypatch.setattr(param_backfill, "chat_json", lambda *_args, **_kwargs: {
        "steps": [
            {"index": 0, "mode": "脱脂蒸", "duration_min": 90},
            {"index": 1, "mode": "上下火", "duration_min": 60},
        ]
    })
    param_backfill._llm_polish(recipe)
    assert recipe.steps[0].device_mode is None
    assert recipe.steps[0].duration_min == 15
    assert (recipe.steps[1].device_mode, recipe.steps[1].duration_min) == ("上下火", 20)


def test_single_step_response_can_recover_wrong_model_index(monkeypatch):
    recipe = ParsedRecipe(recipe_id="index", name="样例", steps=[
        ParsedStep(index=8, raw="放入蒸箱蒸熟", device_type="蒸箱", action="蒸制",
                   temperature_c=100, duration_min=15, source="prior"),
    ])
    monkeypatch.setattr(param_backfill, "chat_json", lambda *_args, **_kwargs: {
        "steps": [{"index": 0, "mode": "普通蒸", "duration_min": 100}]
    })
    param_backfill._llm_polish(recipe)
    assert (recipe.steps[0].device_mode, recipe.steps[0].duration_min,
            recipe.steps[0].source) == ("普通蒸", 15, "llm")
