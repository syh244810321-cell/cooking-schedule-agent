"""食材清单结构化：分段（主料/辅料/A料...）→ 条目 → 荤菜/素菜/调味品分类 → 跨菜合并。"""
import re

from ..schemas import Ingredient

SECTION_MARKERS = ["主料", "辅料", "A料", "B料", "C料", "D料", "E料", "调料", "酱料"]

UNIT_CANON = {"克": "g", "g": "g", "G": "g", "千克": "kg", "kg": "kg", "KG": "kg",
              "毫升": "ml", "ml": "ml", "mL": "ml", "ML": "ml", "升": "L", "L": "L",
              "个": "个", "只": "个", "枚": "个", "根": "根", "片": "片", "瓣": "瓣",
              "颗": "颗", "粒": "粒", "朵": "朵", "张": "张", "块": "块", "条": "条",
              "勺": "勺", "茶匙": "勺", "汤匙": "勺", "大勺": "勺", "小勺": "勺",
              "滴": "滴", "包": "包", "袋": "袋", "盒": "盒", "罐": "罐", "杯": "杯", "把": "把"}

QTY_RE = re.compile(
    r"(\d+(?:\.\d+)?(?:/\d+)?(?:~\d+(?:\.\d+)?)?)\s*"
    r"(千克|kg|KG|克|g|G|毫升|ml|mL|ML|升|L|个|只|枚|根|片|瓣|颗|粒|朵|张|块|条|勺|茶匙|汤匙|大勺|小勺|滴|包|袋|盒|罐|杯|把)?\s*$"
)

MEAT_WORDS = ("猪", "牛", "羊", "鸡", "鸭", "鹅", "排", "翅", "爪", "肝", "肚", "骨", "腩", "肉",
              "鱼", "鳗", "鳝", "虾", "蟹", "贝", "蛤", "蛏", "蚝", "蛎", "鲍", "鱿鱼", "章鱼",
              "墨鱼", "海参", "蛋", "培根", "火腿", "腊肉", "腊肠", "香肠", "乳鸽", "鹌鹑")

CONDIMENT_WORDS = ("盐", "糖", "生抽", "老抽", "酱油", "豉油", "醋", "料酒", "黄酒", "白酒",
                   "蚝油", "酱", "汁", "油", "香油", "芝麻油", "麻油", "胡椒", "孜然", "辣椒粉",
                   "五香粉", "十三香", "花椒粉", "鸡精", "鸡粉", "味精", "鲜味宝", "蜂蜜", "淀粉", "生粉",
                   "酵母", "泡打粉", "苏打", "吉士粉", "抹茶粉", "可可粉", "咖喱", "芥末",
                   "桂花", "腐乳", "南乳", "糟", "八角", "桂皮", "香叶", "花椒", "大料", "陈皮",
                   "当归", "黄芪", "沙姜", "白芷", "山奈", "枸杞", "姜", "蒜", "葱", "香草",
                   "迷迭香", "薄荷", "罗勒", "豆豉", "炼乳", "麦芽糖", "果糖", "糖浆", "酒酿",
                   "甜面酱", "水", "冰块", "冰水", "碱水", "枧水", "锡纸", "油纸")


def classify(name: str) -> str:
    # 调味品优先匹配（"蒜蓉辣椒酱"含"酱"；"鱼露"含"露"不在表）
    for w in CONDIMENT_WORDS:
        if w in name:
            return "调味品"
    for w in MEAT_WORDS:
        if w in name:
            return "荤菜"
    return "素菜"


def _canon_unit(u: str | None) -> str:
    if not u:
        return ""
    return UNIT_CANON.get(u, u)


def _parse_item(raw: str, major: bool) -> Ingredient | None:
    raw = raw.strip().strip("；;。")
    if not raw:
        return None
    # 原始清单常写成“鲈鱼600克（约1条）”；先去备注才能正确抽取末尾数量。
    raw = re.sub(r"[（(].*?[)）]", "", raw).strip()
    m = QTY_RE.search(raw)
    qty = ""
    name = raw
    if m:
        val, unit = m.group(1), _canon_unit(m.group(2))
        qty = f"{val}{unit}"
        name = raw[: m.start()].strip()
    name = re.sub(r"^(去皮|去骨|熟|新鲜|冰鲜|冷冻|干|鲜|嫩|老|大|小|中)+", "", name).strip() or raw
    if not name or name in {"备用", "适量"}:
        return None
    return Ingredient(name=name, qty=qty, category=classify(name))


def parse_ingredients(raw: str) -> tuple[list[Ingredient], list[Ingredient]]:
    """返回 (major, minor)。主料/A料 → major；辅料/B料及未标注 → minor。"""
    raw = (raw or "").strip()
    major: list[Ingredient] = []
    minor: list[Ingredient] = []
    if not raw:
        return major, minor
    # 分段
    positions = []
    for marker in SECTION_MARKERS:
        for m in re.finditer(marker + r"[：:]", raw):
            positions.append((m.start(), marker))
    positions.sort()
    if not positions:
        for part in re.split(r"[；;]", raw):
            it = _parse_item(part, major=True)
            if it:
                major.append(it)
        return major, minor
    sections: list[tuple[str, str]] = []
    for i, (pos, marker) in enumerate(positions):
        end = positions[i + 1][0] if i + 1 < len(positions) else len(raw)
        sections.append((marker, raw[pos + len(marker) + 1: end]))
    for marker, body in sections:
        is_major = marker in ("主料", "A料")
        for part in re.split(r"[；;]", body):
            it = _parse_item(part, is_major)
            if it:
                (major if is_major else minor).append(it)
    return major, minor


def merge_ingredients(all_items: list[Ingredient]) -> dict[str, list[dict]]:
    """跨菜合并同类食材（规范：相同食材合并用量，不得重复）。"""
    buckets: dict[str, dict[str, dict]] = {"荤菜": {}, "素菜": {}, "调味品": {}}
    for it in all_items:
        cat = it.category if it.category in buckets else "素菜"
        key = it.name
        b = buckets[cat].setdefault(key, {"name": it.name, "qty": it.qty, "_num": None, "_unit": ""})
        if not it.qty:
            continue
        m = re.match(r"^(\d+(?:\.\d+)?)(.*)$", it.qty)
        if not m:
            continue
        val, unit = float(m.group(1)), m.group(2)
        if b["_num"] is None:
            b["_num"], b["_unit"] = val, unit
        elif b["_unit"] == unit:
            b["_num"] += val
        elif {b["_unit"], unit} <= {"g", "kg"}:
            base = b["_num"] * (1000 if b["_unit"] == "kg" else 1)
            base += val * (1000 if unit == "kg" else 1)
            b["_num"], b["_unit"] = (base / 1000, "kg") if base >= 1000 else (base, "g")
        elif {b["_unit"], unit} <= {"ml", "L"}:
            base = b["_num"] * (1000 if b["_unit"] == "L" else 1)
            base += val * (1000 if unit == "L" else 1)
            b["_num"], b["_unit"] = (base / 1000, "L") if base >= 1000 else (base, "ml")
        # 单位不同且不可换算：保留首个
    out: dict[str, list[dict]] = {}
    for cat, items in buckets.items():
        lst = []
        for b in items.values():
            qty = b["qty"]
            if b["_num"] is not None:
                num = b["_num"]
                num = int(num) if abs(num - round(num)) < 1e-6 else round(num, 1)
                qty = f"{num}{b['_unit']}"
            lst.append({"name": b["name"], "unit": qty})
        out[cat] = lst
    return out
