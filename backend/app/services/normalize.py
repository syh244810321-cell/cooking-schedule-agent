"""文本归一化：清洗、设备别名映射、时长/温度/火力抽取、动作分类。

数据治理要点（实测发现）：
- 菜谱出现 8/9 档火力，设备能力上限 7 档 → 钳制并告警；
- “净水机”(赛题) 与 “净咖一体机”(设备清单) 命名不一致 → 统一别名；
- 主锅/微波等菜谱中的设备不在 7 类清单内 → 映射到最近可调度设备。
"""
import re

CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean(text: str) -> str:
    return CONTROL_RE.sub("", (text or "")).strip()


# ---------- 设备别名 → 7 类可调度设备 ----------
DEVICE_ALIASES: list[tuple[str, str]] = [
    ("电蒸箱", "蒸箱"), ("智能蒸箱", "蒸箱"), ("蒸烤一体机", "蒸箱"), ("蒸微一体机", "蒸箱"),
    ("蒸烤箱", "蒸箱"), ("蒸烤炸烹饪机", "蒸箱"), ("烹饪机", "蒸箱"), ("智能烹饪设备", "蒸箱"),
    ("方太蒸箱", "蒸箱"), ("蒸箱", "蒸箱"),
    ("智能烤箱", "烤箱"), ("电烤箱", "烤箱"), ("烤箱", "烤箱"),
    ("燃气灶", "灶具"), ("电磁灶", "灶具"), ("磁控电磁灶", "灶具"), ("灶具", "灶具"), ("灶", "灶具"),
    ("炒锅", "灶具"), ("平底锅", "灶具"), ("汤锅", "灶具"), ("砂锅", "灶具"), ("主锅", "灶具"),
    ("电蒸箱锅", "灶具"), ("锅", "灶具"),
    ("冰箱", "冰箱"), ("冷藏", "冰箱"), ("冷冻", "冰箱"),
    ("洗碗机", "洗碗机"), ("油烟机", "烟机"), ("烟机", "烟机"),
    ("净水机", "净咖一体机"), ("净咖一体机", "净咖一体机"), ("咖啡", "净咖一体机"),
    ("微波", "蒸箱"),  # 蒸微一体机的微波功能，映射到蒸箱并标记模式
]

# 显式模式名（设备清单内的合法枚举 + 菜谱实际出现的模式）
KNOWN_MODES = [
    "普通蒸", "鲜嫩蒸", "脱脂蒸", "多层蒸",
    "上下火", "全开烤", "鼓风烧烤", "鼓风烤", "顶部烤", "加湿烤", "环风烤", "脱脂烤",
    "空气炸", "蔬果干", "常规烘焙", "完全烧烤", "分控烘焙", "烧烤", "烘焙",
    "发酵", "解冻", "微波", "焯水", "煲", "炖",
]

# 设备能力边界（来自 设备参数清单.json）
DEVICE_CAPS = {
    "蒸箱": {"modes": {"普通蒸": (91, 100), "鲜嫩蒸": (30, 90), "脱脂蒸": (110, 120), "多层蒸": (85, 100)}},
    "烤箱": {"temp": (60, 230)},
    "灶具": {"fire": (1, 7)},
    "冰箱": {"modes": ["冷藏", "冷冻", "解冻"]},
    "洗碗机": {"modes": ["日常洗", "母婴洗", "超净洗"]},
}

FIRE_WORDS = [("大火", 7), ("猛火", 7), ("中高火", 6), ("大火档", 7), ("中火", 5), ("中小火", 3),
              ("小火", 2), ("微火", 1), ("慢火", 2)]

# ---------- 动作分类 ----------
ACTION_RULES: list[tuple[str, str]] = [
    ("烹饪结束", "出锅"), ("结束后取出", "出锅"), ("取出", "出锅"), ("打开箱门", "出锅"),
    ("预热", "预热"), ("空气炸", "炸"), ("油炸", "炸"), ("爆炒", "炒制"), ("煸炒", "炒制"),
    ("翻炒", "炒制"), ("炒", "炒制"), ("煎", "煎炸"), ("焯水", "焯水"), ("汆烫", "焯水"),
    ("烫熟", "焯水"), ("蒸", "蒸制"), ("烤", "烤制"), ("烘焙", "烤制"), ("烘烤", "烤制"),
    ("炖", "炖煮"), ("煲", "炖煮"), ("熬", "炖煮"), ("卤", "炖煮"), ("烧煮", "炖煮"), ("煮沸", "炖煮"),
    ("腌制", "腌制"), ("腌渍", "腌制"), ("泡发", "腌制"), ("浸泡", "腌制"), ("醒发", "腌制"),
    ("静置", "腌制"), ("发酵", "腌制"), ("冷藏", "腌制"), ("冷冻", "腌制"), ("解冻", "腌制"),
    ("装盘", "出锅"), ("摆盘", "出锅"), ("出锅", "出锅"), ("浇", "出锅"), ("淋上", "出锅"),
    ("点缀", "出锅"), ("享用", "出锅"), ("撒", "出锅"),
    ("切", "处理"), ("洗净", "处理"), ("清洗", "处理"), ("搅拌", "处理"), ("混匀", "处理"),
    ("打散", "处理"), ("擀", "处理"), ("包", "处理"), ("剁", "处理"), ("捣", "处理"),
    ("过筛", "处理"), ("称取", "处理"), ("食材准备", "处理"), ("备用", "处理"),
]
# 长等待类动作；后续涉及该食材的步骤仍需等待其完成
WAIT_ACTIONS = {"腌制"}

# 菜内人工值守判断：短时灶具操作需人；蒸/烤/冷藏等无人值守
ATTENDED_ACTIONS = {"炒制", "煎炸"}
UNATTENDED_ACTIONS = {"蒸制", "烤制", "炖煮", "腌制", "预热"}
MID_INTERVENTION_WORDS = ("翻面", "翻拌", "搅拌一下", "中途", "翻个", "微调")


def map_device(text: str) -> str | None:
    """从步骤文本中识别可调度设备类型（按别名表最长优先）。"""
    for alias, dev in DEVICE_ALIASES:
        if alias in text:
            return dev
    return None


def map_mode(text: str) -> str | None:
    text = text.replace("烘焙纸", "纸")
    for m in KNOWN_MODES:
        if m in text:
            return m
    return None


def extract_duration_min(text: str) -> tuple[int | None, bool]:
    """返回 (分钟数, 是否来自等待/浸泡语义)。取第一个可解析时长。"""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:个)?(?:小时|[hH](?![a-zA-Z]))", text)
    if m:
        return int(float(m.group(1)) * 60), True
    if re.search("半小时", text):
        return 30, False
    m = re.search(r"(\d+)\s*分钟", text)
    if m:
        return int(m.group(1)), False
    m = re.search(r"(\d+)\s*(?:min\b|[Mm]in)", text)
    if m:
        return int(m.group(1)), False
    m = re.search(r"(\d+)\s*秒", text)
    if m:
        v = int(m.group(1))
        return max(1, round(v / 60)), False
    m = re.search(r"(\d+)(?:\-|~|—|至)\d*\s*(?:小时|分钟)", text)
    if m:
        return int(m.group(1)), False
    return None, False


def extract_temperature(text: str) -> int | None:
    m = re.search(r"(\d{2,3})\s*[℃度]", text)
    return int(m.group(1)) if m else None


def extract_fire_level(text: str) -> tuple[int | None, list[str]]:
    """返回 (火力档位 1~7, 告警列表)。8/9 档越界钳制到 7。"""
    warns: list[str] = []
    m = re.search(r"[（(]?\s*(\d+)\s*[档段]", text)
    if m:
        v = int(m.group(1))
        if v > DEVICE_CAPS["灶具"]["fire"][1]:
            warns.append(f"菜谱火力{v}档超出设备上限7档，已钳制")
            v = 7
        return max(1, v), warns
    for w, lv in FIRE_WORDS:
        if w in text:
            return lv, warns
    return None, warns


def classify_action(text: str) -> str:
    # 掩盖复合调味品名与容器名，避免“蒸鱼豉油”“码入蒸盘”误触发蒸制
    for compound in ("蒸鱼豉油", "豉油", "生抽", "老抽", "辣椒油", "香油", "蚝油",
                     "蒸盘", "蒸架", "蒸烤盘", "蒸烤架", "烤盘", "烤架", "烘焙纸", "锡纸", "油纸"):
        text = text.replace(compound, "盘" if "盘" in compound or "架" in compound else
                            ("纸" if "纸" in compound else "油"))
    for kw, act in ACTION_RULES:
        if kw in text:
            return act
    return "处理"


def is_blackbox(text: str) -> bool:
    """智能程序黑盒步骤：让设备自选程序，无显式参数。"""
    return bool(re.search(r"屏幕提示|开始烹饪[”」\"]?按键|【开始烹饪】", text))


def action_to_spec_type(action: str) -> int:
    """映射到官方接口规范的 detailTimeline.type 1~6。"""
    return {
        "处理": 1, "腌制": 2, "炖煮": 3, "焯水": 3, "炒制": 4, "煎炸": 4, "炸": 4,
        "蒸制": 5, "烤制": 5, "预热": 5, "出锅": 6,
    }.get(action, 1)


def needs_wait_semantics(action: str, text: str) -> bool:
    """长等待类：冷藏/冷冻/发酵/浸泡/腌制。"""
    if action != "腌制":
        return False
    return bool(re.search(r"冷藏|冷冻|发酵|浸泡|泡发|腌制", text))
