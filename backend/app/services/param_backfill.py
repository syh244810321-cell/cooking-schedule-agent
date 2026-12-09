"""黑盒步骤参数回填（Level 1 准确率关键）：四通道降级。

100 道精细菜谱中显式温度仅 5%、时长仅 13%，74% 菜谱含"按屏幕提示操作"类黑盒步骤。
通道：
  1. 同名菜回填  —— 2000 标准库中同名菜谱对应步骤的显式参数
  2. 相似步骤RAG —— 2000 库中相似步骤的显式时长/温度（取中位数）
  3. 先验表      —— (动作, 主料关键词) 的时长/温度先验
  4. 兜底默认    —— 设备×动作默认值，置信度最低
"""
import json
import re
import statistics
from functools import lru_cache

from .. import config
from ..agent.llm_client import chat_json
from ..rag import chroma_store
from ..services.normalize import DEVICE_CAPS, extract_temperature, map_mode

# 设备×动作 → 默认时长（分钟）
DEFAULT_DURATION = {
    ("蒸箱", "蒸制"): 15, ("蒸箱", "烤制"): 20, ("烤箱", "烤制"): 20, ("烤箱", "预热"): 10,
    ("灶具", "炒制"): 5, ("灶具", "煎炸"): 6, ("灶具", "焯水"): 3, ("灶具", "炖煮"): 30,
    ("冰箱", "腌制"): 30, ("人工", "腌制"): 20, ("人工", "处理"): 5, ("人工", "出锅"): 3,
    ("蒸箱", "预热"): 5,
}

# (动作, 主料关键词) → 时长覆盖
PRIOR_DURATION = [
    (("蒸制", "鱼"), 8), (("蒸制", "虾"), 8), (("蒸制", "蛋"), 10), (("蒸制", "排骨"), 35),
    (("蒸制", "肉"), 30), (("蒸制", "包子"), 15), (("蒸制", "饭"), 25), (("蒸制", "蟹"), 15),
    (("烤制", "翅"), 20), (("烤制", "排"), 25), (("烤制", "鱼"), 20), (("烤制", "虾"), 10),
    (("烤制", "鸡"), 30), (("烤制", "面包"), 15), (("烤制", "蛋糕"), 35), (("烤制", "饼干"), 13),
    (("炖煮", "汤"), 60), (("炖煮", "骨"), 60), (("炖煮", "肉"), 40),
    (("焯水", "排"), 3), (("焯水", "肉"), 5),
]

# 黑盒步骤的默认温度先验
DEFAULT_TEMP = {"蒸制": 100, "烤制": 180, "预热": 180}

MAIN_ING_RE = None  # 惰性编译


def _main_keywords(dish_names: list[str]) -> str:
    """从菜名提取主料关键词（鱼/排骨/翅/蛋/饭/包子...）。"""
    kws = ""
    for kw in ("鱼", "虾", "蟹", "排", "翅", "腿", "蛋", "饭", "包子", "包", "饼", "蛋糕",
               "饼干", "面包", "鸡", "鸭", "牛", "羊", "猪", "汤", "粥", "茄子", "豆腐",
               "排骨", "鳗", "贝", "派", "酥", "糕", "卷", "饺"):
        if any(kw in n for n in dish_names):
            kws += kw
    return kws


def _durations_from(texts: list[str]) -> list[int]:
    out = []
    for t in texts:
        m = re.search(r"(\d+)\s*分钟", t)
        if m:
            out.append(int(m.group(1)))
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*小时", t)
        if m:
            out.append(int(float(m.group(1)) * 60))
    return out


# 设备步骤回填时长的合理性钳制（防止匹配到“冷藏24小时”类等待文本）
DURATION_CAP = {"蒸制": 300, "烤制": 300, "预热": 15, "炒制": 60, "煎炸": 60, "焯水": 30,
                "炖煮": 300, "腌制": 1440, "处理": 30, "出锅": 10}


def _clamp(action: str, d: int) -> int:
    return max(1, min(d, DURATION_CAP.get(action, 300)))


def backfill_step(step, dish_name: str, main_kws: str, step_index: int) -> None:
    """就地回填 step.duration_min / temperature_c，并更新 confidence 与 source。"""
    if step.duration_min and step.temperature_c:
        return
    # 人工步骤（处理/出锅）不用检索回填：无时长语义，直接默认值（防止匹配到长等待文本）
    if step.device_type == "人工":
        if not step.duration_min:
            step.duration_min = DEFAULT_DURATION.get(("人工", step.action), 5)
            step.source, step.confidence = "prior", 0.5
        return
    # 通道1：同名菜回填
    hits = chroma_store.query(chroma_store.COLL_STEPS_2000, step.raw, top_k=4,
                              where={"source": "std2000", "recipe": dish_name})
    if hits:
        durs = [_clamp(step.action, d) for d in _durations_from([h["doc"] for h in hits])]
        if durs and not step.duration_min:
            step.duration_min = int(statistics.median(durs))
            step.source, step.confidence = "backfill", max(step.confidence, 0.8)
        if not step.temperature_c:
            temps = [extract_temperature(h["doc"]) for h in hits]
            temps = [t for t in temps if t]
            if temps:
                step.temperature_c = int(statistics.median(temps))
                step.source, step.confidence = "backfill", max(step.confidence, 0.8)
        # 模式投票（宁缺毋滥）：≥3 票，或 ≥2 票且全票一致
        if not step.device_mode:
            modes = [m for m in (map_mode(h["doc"]) for h in hits) if m]
            if modes:
                top = statistics.mode(modes)
                n = modes.count(top)
                if n >= 3 or (n >= 2 and n == len(modes)):
                    step.device_mode = top
                    step.source, step.confidence = "backfill", max(step.confidence, 0.7)
    # 通道2：相似步骤 RAG（要求带显式时长）
    if not step.duration_min:
        hits = chroma_store.query(chroma_store.COLL_STEPS_2000, step.raw, top_k=6)
        durs = [_clamp(step.action, d) for d in
                _durations_from([h["doc"] for h in hits if h["meta"].get("source") == "std2000"])]
        if durs:
            step.duration_min = int(statistics.median(durs))
            step.source, step.confidence = "backfill", max(step.confidence, 0.65)
    # 通道3：先验表
    if not step.duration_min:
        for (act, kw), d in PRIOR_DURATION:
            if step.action == act and kw in main_kws:
                step.duration_min = d
                step.source, step.confidence = "prior", max(step.confidence, 0.6)
                break
    # 通道4：默认兜底
    if not step.duration_min:
        step.duration_min = DEFAULT_DURATION.get((step.device_type, step.action), 10)
        step.source, step.confidence = "prior", min(step.confidence, 0.4)
    if not step.temperature_c and step.action in DEFAULT_TEMP:
        step.temperature_c = DEFAULT_TEMP[step.action]


def backfill_recipe(parsed, use_llm: bool = False) -> None:
    """对整道菜的未定参数做回填；可选 LLM 兜底辅助（批量一次调用）。"""
    main_kws = _main_keywords([parsed.name] + [i.name for i in parsed.major])
    for s in parsed.steps:
        backfill_step(s, parsed.name, main_kws, s.index)
    if use_llm:
        _llm_polish(parsed)


@lru_cache(maxsize=1)
def _device_mode_ranges() -> dict[str, dict[str, tuple[int, int]]]:
    """从交付的设备清单读取蒸烤模式及其允许温度。"""
    data = json.loads(config.DEVICE_PARAMS.read_text(encoding="utf-8"))
    ranges = {"蒸箱": {}, "烤箱": {}}
    for device in data.get("设备清单", []):
        name = device.get("设备名称")
        if name not in ranges:
            continue
        for param in device.get("参数", []):
            for option in param.get("可选值", []):
                if not isinstance(option, dict) or "模式名" not in option:
                    continue
                found = re.search(r"(\d+)\s*~\s*(\d+)", option.get("烹饪温度", ""))
                if found:
                    ranges[name][option["模式名"]] = (int(found[1]), int(found[2]))
    return ranges


def _llm_polish(parsed) -> None:
    """仅补蒸烤步骤缺失的温度/模式；排程时长保持确定性结果。"""
    low = [s for s in parsed.steps
           if s.device_type in ("蒸箱", "烤箱") and s.action in ("蒸制", "烤制", "预热")
           and not s.needs_human and (s.temperature_c is None or s.device_mode is None)]
    if not low:
        return
    ranges = _device_mode_ranges()
    payload = [{"index": s.index, "text": s.raw, "device": s.device_type,
                "mode": s.device_mode, "temperature": s.temperature_c,
                "allowed_modes": [mode for mode, (lo, hi) in ranges[s.device_type].items()
                                  if s.temperature_c is None or lo <= s.temperature_c <= hi]}
               for s in low]
    system = (
        "你是中餐烹饪参数专家。仅依据设备、现有温度和步骤文本补缺失的温度或烹饪模式。"
        "只输出 JSON：{\"steps\":[{\"index\":0,\"temperature\":100,\"mode\":\"普通蒸\"}]}。"
        f"蒸箱模式可选：{','.join(ranges['蒸箱'])}；烤箱模式可选：{','.join(ranges['烤箱'])}。"
        "mode 必须选对应步骤 allowed_modes 中的名字，index 必须原样复制输入索引，不可重新编号。"
        "温度为摄氏度整数；不要推测时长，不要修改设备或人工状态。"
    )
    res = chat_json(system, f"菜名：{parsed.name}\n步骤：{payload}")
    if not isinstance(res, dict) or not isinstance(res.get("steps"), list):
        return
    by_idx = {s.index: s for s in low}
    for item in res["steps"]:
        if not isinstance(item, dict):
            continue
        s = by_idx.get(item.get("index"))
        if s is None and len(low) == len(res["steps"]) == 1:
            s = low[0]
        if s is None:
            continue
        applied = False
        temp = item.get("temperature")
        if s.temperature_c is None and not isinstance(temp, bool) and isinstance(temp, (int, float)):
            temp = int(temp)
            if s.device_type == "烤箱":
                lo, hi = DEVICE_CAPS["烤箱"]["temp"]
            else:
                bounds = ranges["蒸箱"].get(s.device_mode)
                lo, hi = bounds if bounds else (30, 120)
            if lo <= temp <= hi:
                s.temperature_c = temp
                applied = True
        mode = item.get("mode")
        if s.device_mode is None and isinstance(mode, str):
            bounds = ranges[s.device_type].get(mode)
            chosen_temp = s.temperature_c
            if bounds and chosen_temp is not None and bounds[0] <= chosen_temp <= bounds[1]:
                s.device_mode = mode
                applied = True
        if applied:
            s.source, s.confidence = "llm", 0.85
