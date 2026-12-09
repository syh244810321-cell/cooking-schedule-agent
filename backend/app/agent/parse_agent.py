"""解析智能体：规则引擎为主体（确定性、零 token），LLM 可选增强。

设计原则：LLM 只在配置了 API key 时参与复核低置信步骤；解析结果全量缓存入 MySQL，
运行时（排程/重排）零 LLM 调用 —— 这是性能线（<5s/<3s）的根本保障。
"""
import re

from .. import config
from ..models import ParsedRecipe as ParsedRecipeRow
from ..models import Recipe, get_engine
from ..rag.ingest import split_steps
from ..schemas import Ingredient, ParsedRecipe, ParsedStep
from ..scheduler.oven import EXPLICIT_PREHEAT, NO_PREHEAT, is_oven_load
from ..services import normalize as nz
from ..services.ingredients import parse_ingredients
from ..services.param_backfill import DEFAULT_DURATION, backfill_recipe
from . import llm_client

PARSER_VERSION = "v7-rules"
LLM_CACHE_PREFIX = PARSER_VERSION + "+llm-guarded-v3:"
PREVIOUS_PARSER_VERSION = "v6-rules"
PREVIOUS_LLM_CACHE_PREFIX = PREVIOUS_PARSER_VERSION + "+llm-guarded-v3:"


def _device_for_action(action: str) -> str:
    return {"炒制": "灶具", "煎炸": "灶具", "焯水": "灶具", "炖煮": "灶具",
            "蒸制": "蒸箱", "烤制": "烤箱", "预热": "烤箱"}.get(action, "人工")


def _parse_step_rule(index: int, text: str) -> ParsedStep:
    action = nz.classify_action(text)
    device = nz.map_device(text)
    mode = nz.map_mode(text)
    # 菜名/段首的“烤排骨”等词不能盖过实际“放冰箱腌制2h”的动作。
    if re.search(r"(?:放|入|置|进)冰箱.{0,12}(?:腌制|腌渍|冷藏|冷冻)|冰箱(?:中|里)?(?:腌制|腌渍|冷藏|冷冻)", text):
        action, device = "腌制", "冰箱"
    if re.search(r"(?:泡入|泡在)水中|浸泡至(?:变软|泡软)", text):
        action, device = "腌制", "人工"
    if re.search(r"(?:将|把)炒饭.*(?:装入|填入|塞入)", text):
        action, device = "处理", "人工"
    # 一个步骤同时写了炒料和“继续用普通蒸模式”时，以带模式和时长的设备操作为主。
    if mode in ("普通蒸", "鲜嫩蒸", "脱脂蒸", "多层蒸") and re.search(r"蒸模式|继续.*蒸", text):
        action, device = "蒸制", "蒸箱"
    if re.search(r"放回烤箱.*(?:烘烤|烤制|烤至)", text):
        action, device = "烤制", "烤箱"
    # “蒸熟的食材”描述上一工序的成品，不代表当前还要再蒸一次。
    if ("蒸熟的" in text and not re.search(r"蒸箱|蒸模式|再蒸|继续蒸|蒸制|蒸\s*\d+", text)):
        action, device = "处理", "人工"
    blackbox = nz.is_blackbox(text)
    if blackbox:
        # 黑盒智能程序：设备按上下文，动作按蒸/烤语义（覆盖“取出水箱”等干扰词）
        device = device if device in ("蒸箱", "烤箱") else "蒸箱"
        action = "烤制" if ("烤" in text and "蒸" not in text) else "蒸制"
    elif device is None:
        device = _device_for_action(action)
    if (action == "处理" and device == "灶具" and
            not re.search(r"加热|烧热|煮|翻炒|下锅|炒制|煎制", text)):
        device = "人工"
    dur, _wait = nz.extract_duration_min(text)
    temp = nz.extract_temperature(text)
    fire, warns = nz.extract_fire_level(text)

    # “以180℃烤1分钟，取出烤盘”：有显式烹饪参数时，取出类词不改变动作
    if action == "出锅" and (mode or (dur and (temp or fire))):
        stripped = re.sub(r"取出[^，。；]*|打开箱门|烹饪结束", "", text)
        action = nz.classify_action(stripped)
        if action == "出锅":
            action = "烤制" if device == "烤箱" else ("蒸制" if device == "蒸箱" else "出锅")
        if action in ("蒸制", "烤制") and device == "人工":
            device = _device_for_action(action)

    # 腌制 + 冰箱语义
    if action == "腌制" and re.search(r"冰箱|冷藏|冷冻", text):
        device = "冰箱"
    if action == "出锅":
        needs_human = True
        device = "人工"
    else:
        needs_human = action in nz.ATTENDED_ACTIONS or (device == "人工" and action == "处理")
    if device in ("烟机", "净咖一体机", "洗碗机"):
        device = "人工"  # 仅由下面的显式设备操作识别器恢复

    if action == "腌制":
        needs_human = False
    if device in ("蒸箱", "烤箱", "冰箱") and action in nz.UNATTENDED_ACTIONS:
        needs_human = False
    mid = any(w in text for w in nz.MID_INTERVENTION_WORDS)

    conf = 0.85 if (dur and (temp or fire)) else (0.7 if dur else 0.4)
    if blackbox:
        conf = min(conf, 0.45)
    return ParsedStep(
        index=index, raw=text, action=action, device_type=device, device_mode=mode,
        temperature_c=temp, fire_level=fire, duration_min=dur or 0,
        needs_human=needs_human, mid_intervention=mid,
        parallel_safe=(not needs_human), confidence=conf, source="rule",
    )


def _dedupe_place_steps(steps: list[ParsedStep]) -> None:
    """“将X放入蒸箱”类无参数步骤：下一步才是真正烹饪 → 降级为人工放置动作。"""
    for a, b in zip(steps, steps[1:]):
        if (a.device_type in ("蒸箱", "烤箱") and a.action in ("蒸制", "烤制")
                and b.device_type == a.device_type
                and a.device_mode is None and a.temperature_c is None and a.fire_level is None
                and re.search(r"放入|置于|装进|推入", a.raw)):
            a.action, a.device_type, a.duration_min = "处理", "人工", 2
            a.needs_human, a.parallel_safe, a.source = True, False, "rule"


def _link_dependencies(steps: list[ParsedStep]) -> None:
    """菜内默认前后依赖；明确写有“同时”的步骤从前一步开始即可执行。"""
    for i, s in enumerate(steps):
        s.depends_on = [i - 1] if i > 0 else []
        s.start_dep_only = i > 0 and "同时" in s.raw
        s.parallel_safe = (not s.needs_human) or s.action in nz.WAIT_ACTIONS
    for i, s in enumerate(steps):
        # 模式归一（菜谱旧模式名 → 设备清单枚举，仅内部校验用，输出保留原名）
        if s.device_mode == "常规烘焙" or s.device_mode == "分控烘焙":
            s.device_mode = s.device_mode  # 保留原名用于输出
    # 越界钳制告警在外层统一收集


def _contextual_steps(steps: list[ParsedStep]) -> None:
    """当前步骤省略设备时，使用紧邻步骤的明确设备上下文。"""
    for previous, current in zip(steps, steps[1:]):
        if nz.is_blackbox(current.raw) and nz.map_device(current.raw) is None:
            if previous.device_type == "烤箱" or "烤架" in previous.raw:
                current.action, current.device_type = "烤制", "烤箱"
                current.needs_human = False
        if (previous.device_type == "灶具" and nz.map_device(current.raw) is None
                and re.search(r"翻搅|翻炒|继续炒", current.raw)):
            current.action, current.device_type = "炒制", "灶具"
            current.needs_human = True


def _demote_early_finish(steps: list[ParsedStep]) -> None:
    """前置步骤里的“装盘/摆盘”（如“斩开虾头，装盘”）不是收尾 → 降级为处理。"""
    n = len(steps)
    for i, s in enumerate(steps):
        if s.action == "出锅" and i < n - 2 and not re.search(r"烹饪结束|取出|出锅", s.raw):
            s.action, s.device_type, s.needs_human = "处理", "人工", True



def apply_source_corrections(parsed: ParsedRecipe) -> None:
    """修复新解析及旧缓存；保留无关的 LLM 参数和依赖，不触发云端重解析。"""
    for s, following in zip(parsed.steps, parsed.steps[1:]):
        if (is_oven_load(s.raw) and following.device_type == "烤箱"
                and following.action == "烤制" and following.depends_on == [s.index]):
            s.action, s.device_type = "处理", "人工"
            s.needs_human, s.parallel_safe = True, False
            s.device_mode, s.temperature_c, s.fire_level = None, None, None
            s.duration_min, s.source = 2, "source-correction-v2"

    for s in parsed.steps:
        if s.device_type == "烤箱" and s.action == "预热":
            if NO_PREHEAT.search(s.raw) and nz.extract_duration_min(s.raw)[0]:
                s.action = "烤制"
            elif EXPLICIT_PREHEAT.search(s.raw):
                s.duration_min = nz.extract_duration_min(s.raw)[0] or DEFAULT_DURATION[("烤箱", "预热")]

        if (parsed.name == "椰香苹果香蕉烤燕麦"
                and re.fullmatch(r"烤碗底部抹上一层椰子油，将一半糊状物倒入烤碗中，将其铺平[。]?", s.raw)):
            s.action, s.device_type = "处理", "人工"
            s.needs_human, s.parallel_safe = True, False
            s.device_mode, s.temperature_c, s.fire_level = None, None, None
            s.duration_min = DEFAULT_DURATION[("人工", "处理")]
            s.source = "source-correction-v2"

        # “蒸时”说明下一工序的加水条件，并非本步正在蒸制。
        if (re.search(r"(?:提前|预先).*?(?:浸泡|泡发)", s.raw) and "蒸时" in s.raw
                and not re.search(r"蒸箱|蒸制|然后蒸|再蒸|蒸\s*\d+", s.raw)):
            s.action, s.device_type = "腌制", "人工"
            s.needs_human, s.parallel_safe = False, True
            s.device_mode, s.temperature_c, s.fire_level = None, None, None
            s.duration_min = nz.extract_duration_min(s.raw)[0] or s.duration_min
            s.source = "source-correction-v1"
        for device, pattern, modes in (
            ("烟机", r"(?:开启|打开|启动|设置|调节).{0,8}(?:油烟机|烟机)|(?:油烟机|烟机).{0,8}(?:开启|强档|弱档|强挡|弱挡)", ("弱挡", "强档")),
            ("洗碗机", r"洗碗机.{0,20}(?:启动|清洗|日常洗|母婴洗|超净洗)|(?:启动|开启).{0,8}洗碗机", ("日常洗", "母婴洗", "超净洗")),
            ("净咖一体机", r"(?:净咖一体机|净水机).{0,20}(?:出水|取水|制作|萃取)|(?:启动|开启).{0,8}(?:净咖一体机|净水机)", ("浓缩", "美式", "拿铁", "卡布奇诺", "澳白")),
        ):
            if re.search(pattern, s.raw):
                s.device_type, s.action = device, "处理"
                s.device_mode = next((m for m in modes if m in s.raw), None)
                s.temperature_c = nz.extract_temperature(s.raw) if device == "净咖一体机" else None
                s.fire_level = None
                s.duration_min = nz.extract_duration_min(s.raw)[0] or max(1, s.duration_min)
                s.needs_human, s.parallel_safe = False, True
                s.source = "source-correction-v1"
                break

    if parsed.name == "蒜蓉粉丝烤茄子" and len(parsed.steps) >= 2:
        # The cut aubergine and soaked noodles only meet at assembly.
        soak, cut, *_ = parsed.steps
        assembly = next((s for s in parsed.steps if "在茄子上铺上粉丝" in s.raw), None)
        if ("粉丝放入温水浸泡" in soak.raw and cut.raw.startswith("将茄子洗净")
                and cut.depends_on in ([soak.index], []) and assembly and not assembly.start_dep_only):
            soak.source = "source-correction-v2"
            cut.depends_on = []
            if soak.index not in assembly.depends_on:
                assembly.depends_on.append(soak.index)


def parse_recipe_row(row: Recipe, use_llm: bool = False) -> ParsedRecipe:
    steps_text = split_steps(row.steps_raw)
    major, minor = parse_ingredients(row.ingredients_raw)
    steps = [_parse_step_rule(i, t) for i, t in enumerate(steps_text)]
    _contextual_steps(steps)
    _link_dependencies(steps)
    _dedupe_place_steps(steps)
    _demote_early_finish(steps)
    parsed = ParsedRecipe(
        recipe_id=row.id, name=row.name, source=row.source,
        ingredients=major + minor, major=major, minor=minor, steps=steps,
        confidence=0.0, warnings=[],
    )
    backfill_recipe(parsed, use_llm=False)
    if use_llm:
        backfill_recipe(parsed, use_llm=True)  # LLM 只复核低置信步骤
    apply_source_corrections(parsed)
    _validate_caps(parsed)
    confs = [s.confidence for s in steps] or [0.5]
    parsed.confidence = round(sum(confs) / len(confs), 3)
    return parsed


def _validate_caps(parsed: ParsedRecipe) -> None:
    for s in parsed.steps:
        if s.temperature_c and s.device_type == "烤箱":
            lo, hi = nz.DEVICE_CAPS["烤箱"]["temp"]
            if not (lo <= s.temperature_c <= hi):
                parsed.warnings.append(f"步骤{s.index + 1}温度{s.temperature_c}℃超烤箱范围，已钳制")
                s.temperature_c = min(hi, max(lo, s.temperature_c))
        if s.fire_level and s.device_type == "灶具":
            lo, hi = nz.DEVICE_CAPS["灶具"]["fire"]
            if not (lo <= s.fire_level <= hi):
                parsed.warnings.append(f"步骤{s.index + 1}火力{s.fire_level}档越界，已钳制")
                s.fire_level = min(hi, max(lo, s.fire_level))


def get_parsed_recipe(name_or_id: str) -> tuple[Recipe, ParsedRecipe] | None:
    """带缓存获取解析结果（MySQL parsed_recipes 表；优先 LLM 增强版本）。"""
    engine = get_engine()
    from sqlalchemy import or_, select
    from sqlalchemy.orm import Session

    with Session(engine) as sess:
        row = sess.scalar(
            select(Recipe).where(or_(Recipe.name == name_or_id, Recipe.id == name_or_id))
            .order_by(Recipe.source != "fine100").limit(1)
        )
        if row is None:
            return None
        rows = sess.scalars(
            select(ParsedRecipeRow)
            .where(ParsedRecipeRow.recipe_id == row.id,
                   or_(ParsedRecipeRow.parser_version.in_((PARSER_VERSION, PREVIOUS_PARSER_VERSION)),
                       ParsedRecipeRow.parser_version.like(LLM_CACHE_PREFIX + "%"),
                       ParsedRecipeRow.parser_version.like(PREVIOUS_LLM_CACHE_PREFIX + "%")))
            .order_by(ParsedRecipeRow.id.desc())
        ).all()
        pick = next((r for prefix in (LLM_CACHE_PREFIX, PREVIOUS_LLM_CACHE_PREFIX)
                     for r in rows if r.parser_version.startswith(prefix)), rows[0] if rows else None)
        if pick:
            parsed = ParsedRecipe.model_validate(pick.payload)
            # 食材标准化会随解析规则修正；旧缓存中的步骤可复用，食材需从原文刷新。
            parsed.major, parsed.minor = parse_ingredients(row.ingredients_raw)
            parsed.ingredients = parsed.major + parsed.minor
            apply_source_corrections(parsed)
            return row, parsed
        parsed = parse_recipe_row(row, use_llm=False)
        sess.add(ParsedRecipeRow(recipe_id=row.id, parser_version=PARSER_VERSION,
                                 parser_source="rule",
                                 confidence=parsed.confidence, payload=parsed.model_dump()))
        sess.commit()
        return row, parsed


def llm_enhance_cache(limit: int | None = None) -> dict:
    """后台增温：对低置信度菜谱用 LLM 复核并升级解析缓存（真·模型调用）。

    每菜一次批量调用（该菜全部低置信步骤打包）；进度写入 llm_client.status()。
    """
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from . import llm_client

    if not llm_client.available():
        return {"skipped": "llm 不可用"}
    backend = llm_client.resolve_backend()
    llm_version = f"{LLM_CACHE_PREFIX}{backend['model']}"
    previous_llm_version = f"{PREVIOUS_LLM_CACHE_PREFIX}{backend['model']}"
    engine = get_engine()
    targets: list[Recipe] = []
    with Session(engine) as sess:
        rows = sess.scalars(select(Recipe).where(Recipe.source == "fine100")).all()
        cached = sess.scalars(select(ParsedRecipeRow).where(
            ParsedRecipeRow.parser_version.in_((llm_version, previous_llm_version)))).all()
        done_ids = {entry.recipe_id for entry in cached}
        enhanced = len({entry.recipe_id for entry in cached
                        if any(step.get("source") == "llm"
                               for step in (entry.payload or {}).get("steps", []))})
        for row in rows:
            if row.id in done_ids:
                continue
            targets.append(row)
    if limit:
        targets = targets[:limit]
    llm_client._warmup.update({"running": True, "done": len(done_ids),
                               "total": len(done_ids) + len(targets),
                               "enhanced": enhanced})
    for row in targets:
        try:
            parsed = parse_recipe_row(row, use_llm=True)
            applied = any(step.source == "llm" for step in parsed.steps)
            with Session(engine) as sess:
                exists = sess.scalar(select(ParsedRecipeRow.id).where(
                    ParsedRecipeRow.recipe_id == row.id,
                    ParsedRecipeRow.parser_version == llm_version).limit(1))
                if not exists:
                    sess.add(ParsedRecipeRow(
                        recipe_id=row.id, parser_version=llm_version,
                        parser_source="llm" if applied else "rule",
                        confidence=parsed.confidence,
                        payload=parsed.model_dump()))
                    sess.commit()
            if applied:
                enhanced += 1
                llm_client._warmup["enhanced"] = enhanced
        except Exception:
            pass
        finally:
            llm_client._warmup["done"] += 1
    llm_client._warmup["running"] = False
    return {"enhanced": enhanced, "total": llm_client._warmup["total"],
            "version": llm_version}


def start_llm_warmup_background() -> bool:
    """lifespan 调用：LLM 可用时起守护线程增强缓存；API 立即可用（先用规则结果）。"""
    import threading

    from . import llm_client

    if not (config.LLM_WARMUP and llm_client.available()):
        return False
    th = threading.Thread(target=llm_enhance_cache, name="llm-warmup", daemon=True)
    th.start()
    return True


def preparse_all() -> dict:
    """启动时批量预解析全部 100 道精细菜谱（性能线根基）。"""
    engine = get_engine()
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    done = failed = 0
    with Session(engine) as sess:
        rows = sess.scalars(select(Recipe).where(Recipe.source == "fine100")).all()
        for row in rows:
            try:
                cached = sess.scalars(
                    select(ParsedRecipeRow)
                    .where(ParsedRecipeRow.recipe_id == row.id,
                           ParsedRecipeRow.parser_version.in_((PARSER_VERSION, PREVIOUS_PARSER_VERSION)))
                    .order_by(ParsedRecipeRow.id.desc())
                ).all()
                if any(entry.parser_version == PARSER_VERSION for entry in cached):
                    done += 1
                    continue
                if cached:
                    # v7 applies source corrections to the v6 payload and retains calibrated parameters.
                    parsed = ParsedRecipe.model_validate(cached[0].payload)
                    apply_source_corrections(parsed)
                else:
                    parsed = parse_recipe_row(row, use_llm=False)
                sess.add(ParsedRecipeRow(recipe_id=row.id, parser_version=PARSER_VERSION,
                                         parser_source="rule",
                                         confidence=parsed.confidence, payload=parsed.model_dump()))
                sess.commit()
                done += 1
            except Exception:
                sess.rollback()
                failed += 1
    return {"preparsed": done, "failed": failed}
