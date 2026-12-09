"""核心数据结构：解析结果 / 任务 / 排程结果。"""
from pydantic import BaseModel, Field, ConfigDict, StrictBool, field_validator
from typing import Literal


class Ingredient(BaseModel):
    name: str
    qty: str = ""            # 归一后的用量串，如 "500g" / "2个"
    category: str = "素菜"   # 荤菜 / 素菜 / 调味品


class ParsedStep(BaseModel):
    index: int                       # 菜内步骤序号（0 起）
    raw: str
    action: str = "处理"             # 处理/腌制/焯水/炒制/煎炸/炖煮/蒸制/烤制/预热/等待/出锅
    device_type: str = "人工"        # 灶具/蒸箱/烤箱/冰箱/洗碗机/净咖一体机/人工
    device_mode: str | None = None   # 普通蒸/常规烘焙/完全烧烤/发酵...
    temperature_c: int | None = None
    fire_level: int | None = None    # 1~7 档
    duration_min: int = 0            # 0 表示未定（回填后再定）
    needs_human: bool = False        # 该步骤进行中是否需人值守
    mid_intervention: bool = False   # 中途需介入（翻面/翻拌等）
    depends_on: list[int] = Field(default_factory=list)  # 菜内前置步骤 index
    start_dep_only: bool = False     # 本步只依赖前置步骤开始（文本明确标注“同时”）
    parallel_safe: bool = False      # 无人值守或等待类，可与他菜并行
    ingredients_hint: list[str] = Field(default_factory=list)
    confidence: float = 0.5
    source: str = "rule"             # rule / llm / backfill / prior


class RecipeProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity_scale: float = Field(default=1, ge=.5, le=3, strict=True)
    thickness: Literal["unchanged", "thicker", "thinner"] = "unchanged"
    capacity_units: int = Field(default=1, ge=1, le=8, strict=True)
    step_durations: dict[str, int] = Field(default_factory=dict)
    confirmed: StrictBool = False

    @field_validator("step_durations", mode="before")
    @classmethod
    def duration_values(cls, value):
        if not isinstance(value, dict) or any(not isinstance(k, str) or not k.isdigit() or type(v) is not int or not 1 <= v <= 720 for k,v in value.items()):
            raise ValueError("时长须为有效步骤号对应的1至720整数分钟")
        return value


class HumanSegment(BaseModel):
    offset: int = Field(ge=0)
    duration: int = Field(gt=0)
    label: str
    estimated: bool = True


class ParsedRecipe(BaseModel):
    recipe_id: str
    name: str
    source: str = "fine100"
    ingredients: list[Ingredient] = Field(default_factory=list)
    major: list[Ingredient] = Field(default_factory=list)
    minor: list[Ingredient] = Field(default_factory=list)
    steps: list[ParsedStep] = Field(default_factory=list)
    confidence: float = 0.5
    warnings: list[str] = Field(default_factory=list)
    portion_profile: dict = Field(default_factory=dict)


class TaskSpec(BaseModel):
    """送入求解器的任务。dish 为菜谱名，kind 决定资源占用方式。"""
    id: str
    dish: str
    seq: int                  # 菜内序号
    action: str
    kind: str = "device"      # device / wait / prep / preheat / finish
    device_type: str          # 灶具/蒸箱/烤箱/冰箱/人工
    device_mode: str | None = None
    temperature_c: int | None = None
    fire_level: int | None = None
    duration: int             # 分钟
    needs_human: bool = False
    human_minutes: int = 0    # 人工占用分钟（needs_human=全程；蒸烤放入=1；腌制操作=2）
    resource_units: int = 1
    process_duration: int | None = None
    oven_preheat_id: str | None = None
    oven_load_id: str | None = None
    not_before: int = 0
    human_segments: list[HumanSegment] = Field(default_factory=list)
    shared_ok: bool = False   # 蒸烤箱同温层是否允许共享
    deps: list[str] = Field(default_factory=list)
    start_dep_only: bool = False  # True: 本任务只依赖前置开始
    start_dep: bool = False       # 本任务只依赖前置的开始（“同时”并行）
    text: str = ""            # 原始步骤描述（生成话术用）


class SolvedTask(BaseModel):
    id: str
    dish: str
    seq: int
    action: str
    kind: str
    device_type: str
    device_mode: str | None = None
    temperature_c: int | None = None
    fire_level: int | None = None
    duration: int
    needs_human: bool = False
    start: int                # 相对规划起点分钟
    end: int
    resource: str = ""        # 分配到的资源实例，如 "灶眼-1" / "蒸箱-层2"
    text: str = ""            # 原始步骤描述
    deps: list[str] = Field(default_factory=list)
    start_dep_only: bool = False
    human_minutes: int = 0

    operator_id: int | None = None
    resource_units: int = 1
    process_duration: int | None = None
    oven_preheat_id: str | None = None
    oven_load_id: str | None = None
    human_segments: list[HumanSegment] = Field(default_factory=list)

    def human_intervals(self) -> list[tuple[int, int]]:
        if self.human_segments:
            return [(self.start + s.offset, self.start + s.offset + s.duration) for s in self.human_segments]
        span = self.human_interval()
        return [span] if span else []

    def human_interval(self) -> tuple[int, int] | None:
        """该任务占用"人"的分钟区间（与设备占用解耦：放入/腌制操作远短于设备时长）。"""
        if self.needs_human:
            return (self.start, self.end)
        if self.kind in ("device", "preheat") and self.human_minutes > 0:
            return (self.start, self.start + self.human_minutes)
        if self.kind == "wait" and self.human_minutes > 0:
            return (self.start, self.start + self.human_minutes)
        return None


class ScheduleResult(BaseModel):
    tasks: list[SolvedTask]
    makespan: int
    dish_end: dict[str, int]             # 菜名 -> 完成分钟
    dish_start: dict[str, int]
    dish_serial_sum: int                 # 各菜串行总时长（算 timeSave 用）
    dish_main_device: dict[str, str]     # 菜名 -> 主要设备
    spread: int                          # 同出锅时间差
    solve_ms: int
    objective_note: str = ""
    optimal_proven: bool = False
    operator_count: int = 1
    human_detail: bool = False
    advance_preparation: list[dict] = Field(default_factory=list)
    preparation_notes: list[dict] = Field(default_factory=list)
    timing_policy: str = "legacy"
    oven_policy: str = "legacy"
