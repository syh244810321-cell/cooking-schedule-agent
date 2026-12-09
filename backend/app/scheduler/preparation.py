"""长时准备采用依赖闭包；明确时长才触发豁免，不推断加热分支可提前完成。"""
import re
from .. import config
from ..schemas import ParsedRecipe
from ..services.normalize import extract_duration_min

WAIT = re.compile(r"冷藏|冷冻|腌制|腌渍|浸泡|泡发")
FORMAL = re.compile(r"定型|成型|凝固|冷却|晾凉|降温|发酵|醒发")
HEAT_ACTIONS = {"出锅", "蒸制", "烤制", "炒制", "炖煮", "煎炸", "焯水", "预热"}


def current_timing_policy():
    return "inline-v1" if config.INLINE_LONG_MARINATE else "advance-prep-v2"


def _long(s, threshold):
    explicit, _ = extract_duration_min(s.raw)
    return bool(WAIT.search(s.raw) and not FORMAL.search(s.raw) and
                ((explicit is not None and explicit >= threshold) or
                 re.search(r"过夜|隔夜|一夜", s.raw)))


def _closure(index, by_id, visiting=None):
    visiting = set() if visiting is None else visiting
    if index in visiting or index not in by_id:
        return None
    s = by_id[index]
    if s.device_type not in ("人工", "冰箱") or s.action in HEAT_ACTIONS or FORMAL.search(s.raw):
        return None
    visiting = visiting | {index}
    result = {index}
    for dep in s.depends_on:
        ancestors = _closure(dep, by_id, visiting)
        if ancestors is None:
            return None
        result |= ancestors
    return result


def advance_steps(recipe: ParsedRecipe, inline: bool | None = None,
                  threshold: int | None = None) -> list[dict]:
    if config.INLINE_LONG_MARINATE if inline is None else inline:
        return []
    threshold = config.ADVANCE_PREP_THRESHOLD_MIN if threshold is None else threshold
    by_id = {s.index: s for s in recipe.steps}
    selected = set()
    for s in recipe.steps:
        if _long(s, threshold):
            selected |= _closure(s.index, by_id) or set()
    # 不能让纯冷制菜谱以零分钟完成；保留其正式操作供核对。
    if not selected or len(selected) == len(recipe.steps):
        return []
    return [{"id": f"{recipe.name}#{s.index}", "dish": recipe.name, "seq": s.index,
             "text": s.raw, "duration": s.duration_min, "device": s.device_type,
             "durationSource": "explicit" if extract_duration_min(s.raw)[0] is not None else "estimated"}
            for s in recipe.steps if s.index in selected]


def preparation_notes(recipe: ParsedRecipe):
    excluded = {x["seq"] for x in advance_steps(recipe)}
    notes = []
    for s in recipe.steps:
        explicit, _ = extract_duration_min(s.raw)
        if s.source == "source-correction-v2" and s.raw.startswith("烤碗底部抹上一层椰子油"):
            notes.append({"id": f"{recipe.name}#{s.index}", "dish": recipe.name,
                          "seq": s.index, "text": s.raw,
                          "message": f"人工铺料暂按{s.duration_min}分钟估算，现场可按实际速度调整。"})
        if s.index not in excluded and s.action in HEAT_ACTIONS - {"出锅", "预热"}:
            if explicit is None and s.duration_min >= 60 and s.source in {"backfill", "prior"}:
                notes.append({"id": f"{recipe.name}#{s.index}", "dish": recipe.name,
                              "seq": s.index, "text": s.raw,
                              "message": f"原文没有明确加热时长，排程暂按{s.duration_min}分钟估算，请核对实际程序。"})
        if s.index in excluded or not re.search(r"冷藏|冷冻|腌制|腌渍|浸泡|泡发|冷却|发酵", s.raw):
            continue
        if explicit is None and s.duration_min >= config.ADVANCE_PREP_THRESHOLD_MIN:
            message = f"原文未明确等待时长；当前采用估计值{s.duration_min}分钟，保留计时，需核对。"
        elif _long(s, config.ADVANCE_PREP_THRESHOLD_MIN):
            message = "长等待含加热等制作依赖或覆盖全部步骤，暂保留计时；是否可提前准备需确认。"
        else:
            continue
        notes.append({"id": f"{recipe.name}#{s.index}", "dish": recipe.name,
                      "seq": s.index, "text": s.raw, "message": message})
    return notes


def all_advance_steps(recipes):
    return [s for recipe in recipes for s in advance_steps(recipe)]


def all_preparation_notes(recipes):
    return [s for recipe in recipes for s in preparation_notes(recipe)]
