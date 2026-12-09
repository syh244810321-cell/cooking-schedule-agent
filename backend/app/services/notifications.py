"""通知引擎：从排程确定性生成通知时间轴（Level 4）。

设计：模板先行（精准、及时、可操作 —— 对标专家评审三要素），LLM 润色可选异步、超时兜底模板原文。
通知类型：
  - action   行动提醒（现在可以开始切/腌……）
  - prewarn  人工介入预警（N 分钟后需要翻炒/翻面……）
  - done     设备步骤完成
  - finish   整餐完成
"""
from .. import config
from ..schemas import ScheduleResult, SolvedTask


def build_notifications(res: ScheduleResult) -> list[dict]:
    out: list[dict] = []
    seen: set[tuple] = set()

    def add(offset: int, level: str, title: str, message: str, key: tuple) -> None:
        if key in seen:
            return
        seen.add(key)
        out.append({"offset_min": max(0, int(offset)), "level": level,
                    "title": title, "message": message})

    oven_entries = {t.oven_load_id or t.id: t for t in res.tasks if t.oven_preheat_id}
    by_dish: dict[str, list[SolvedTask]] = {}
    for t in sorted(res.tasks, key=lambda t: t.start):
        by_dish.setdefault(t.dish, []).append(t)

    for dish, tasks in by_dish.items():
        for t in tasks:
            if t.id in oven_entries:
                bake = oven_entries[t.id]
                add(t.start, "info", "入炉提醒",
                    f"确认烤箱已达到{bake.temperature_c or 180}℃后，再放入{dish}。",
                    ("oven-entry", t.id))
            elif t.kind == "preheat":
                add(t.start, "info", "预热提醒", f"现在为{dish}预热烤箱至{t.temperature_c or 180}℃。",
                    ("oven-preheat", t.id))
            elif t.kind == "prep":
                add(t.start, "info", "行动提醒", f"现在可以开始处理{dish}的食材（{t.action}，约{t.duration}分钟）",
                    ("prep", t.id))
            elif t.kind == "wait" and not (t.human_segments and "粉丝放入温水浸泡" in t.text):
                add(t.start, "info", "备料提醒", f"现在把{dish}腌上/冷藏，{t.duration}分钟后进行下一步",
                    ("wait", t.id))
            elif t.kind == "device":
                if t.needs_human:
                    add(t.start, "warn", "需要看火",
                        f"开始{dish}的{t.action}（{t.duration}分钟），请值守{t.resource}",
                        ("dev", t.id))
            elif t.kind == "finish":
                add(t.start, "info", "收尾", f"{dish}可以出锅装盘了", ("finish", t.id))
        for t in tasks:
            for phase in t.human_segments:
                if phase.label == "全程操作":
                    continue
                minute = t.start + phase.offset
                add(minute, "warn", "人工操作提醒",
                    f"操作者{t.operator_id or 1}：{dish}，{phase.label}，预留{phase.duration}分钟" + ("；位置与用时为估计，请按实际核对" if phase.estimated else ""),
                    ("human-phase", t.id, phase.offset))
        # 人工介入预警（mid_intervention 用预配置提前量，落在任务中点附近）
        for t in tasks:
            if t.kind == "device" and not t.human_segments and t.needs_human is False and "翻" in t.text:
                mid = t.start + t.duration // 2
                add(max(0, mid - config.NOTIFY_LEAD_MIN), "warn", "介入预警",
                    f"{config.NOTIFY_LEAD_MIN}分钟后需要给{dish}翻面/翻拌（{t.action}）",
                    ("mid", t.id))
        last = max(tasks, key=lambda t: t.end)
        add(last.end, "info", "预计菜品完成", f"按计划，{dish}此时可以上桌；请确认实际完成状态", ("done", dish))
    add(res.makespan, "info", "计划时间已到", "计划中的全部菜品应已完成；请核对实际进度，同出锅时间差约%d分钟" % res.spread,
        ("all", "all"))
    out.sort(key=lambda n: (n["offset_min"], n["level"]))
    return out
