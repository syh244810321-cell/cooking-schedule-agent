"""Explicit portion changes; heating durations are confirmed, never scaled blindly."""
import re
from decimal import Decimal
from ..schemas import ParsedRecipe, RecipeProfile

HEAT_ACTIONS={"蒸制","烤制","炒制","煎炸","炖煮","焯水"}


def scale_quantity(qty, scale):
    m=re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-zA-Z\u4e00-\u9fff]+)\s*",qty)
    if not m:
        return qty
    value=Decimal(m[1])*Decimal(str(scale))
    return format(value.normalize(),'f')+m[2]


def apply_profile(recipe: ParsedRecipe, profile: RecipeProfile, require_confirmation=True):
    result=recipe.model_copy(deep=True)
    relevant={s.index for s in result.steps if s.action in HEAT_ACTIONS and s.device_type in {"灶具","蒸箱","烤箱"}}
    overrides={int(k):v for k,v in profile.step_durations.items()}
    if set(overrides)-relevant:
        raise ValueError(f"{recipe.name}含无效的加热步骤时长修订")
    changed=profile.quantity_scale!=1 or profile.thickness!='unchanged' or profile.capacity_units!=1 or bool(overrides)
    if require_confirmation and changed:
        if not profile.confirmed:
            raise ValueError(f"{recipe.name}请先核对份量、厚度、层位与加热时长")
        if (profile.quantity_scale!=1 or profile.thickness!='unchanged') and relevant-set(overrides):
            raise ValueError(f"{recipe.name}请逐项确认所有加热步骤时长，不能按份数自动外推")
    if profile.quantity_scale!=1:
        def scaled(items):
            return [i.model_copy(update={'qty':scale_quantity(i.qty,profile.quantity_scale)}) for i in items]
        result.major=scaled(result.major);result.minor=scaled(result.minor)
        result.ingredients=result.major+result.minor if result.major or result.minor else scaled(result.ingredients)
    for s in result.steps:
        if s.index in overrides:
            s.duration_min=overrides[s.index]
    result.portion_profile=profile.model_dump()
    if changed:
        result.warnings.append('份量和厚度为用户输入；加热时长须按实际食材与设备核对，未按份量倍数自动计算。')
    return result


def apply_profiles(recipes, values, require_confirmation=True):
    if not isinstance(values,dict) or set(values)-{r.name for r in recipes}:
        raise ValueError('份量配置只能对应当前所选菜谱')
    return [apply_profile(r,RecipeProfile.model_validate(values.get(r.name,{})),require_confirmation) for r in recipes]
