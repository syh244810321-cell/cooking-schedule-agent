"""SQLAlchemy 模型 —— 启动时 create_all 自动建表（MySQL/SQLite 均可）。"""
from datetime import datetime, timezone
from functools import lru_cache

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, UniqueConstraint, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from . import config


class Base(DeclarativeBase):
    pass


class AdviceFeedback(Base):
    __tablename__ = "advice_feedback"
    __table_args__ = (UniqueConstraint("user_key", "advice_id", "tip_id", name="uq_advice_vote"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_key: Mapped[str] = mapped_column(String(64), index=True)
    advice_id: Mapped[str] = mapped_column(String(64))
    tip_id: Mapped[str] = mapped_column(String(64))
    context: Mapped[dict] = mapped_column(JSON)
    suggestion: Mapped[dict] = mapped_column(JSON)
    rating: Mapped[str] = mapped_column(String(20))
    actual_tried: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class Recipe(Base):
    __tablename__ = "recipes"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    source: Mapped[str] = mapped_column(String(16), index=True)  # fine100 / std2000
    labels: Mapped[str] = mapped_column(Text, default="")
    ingredients_raw: Mapped[str] = mapped_column(Text, default="")
    steps_raw: Mapped[str] = mapped_column(Text, default="")


class ParsedRecipe(Base):
    """解析缓存：payload 为 ParsedRecipe 结构化 JSON，版本化便于重跑。"""
    __tablename__ = "parsed_recipes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    recipe_id: Mapped[str] = mapped_column(String(64), index=True)
    parser_version: Mapped[str] = mapped_column(String(64))
    parser_source: Mapped[str] = mapped_column(String(16))  # rule / llm
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Schedule(Base):
    __tablename__ = "schedules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    start_clock: Mapped[str] = mapped_column(String(8))  # 规划起点 HH:mm
    request_json: Mapped[dict] = mapped_column(JSON)
    plan_json: Mapped[dict] = mapped_column(JSON)        # 官方契约五段式
    gantt_json: Mapped[dict] = mapped_column(JSON)       # 前端甘特图数据
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)  # ScheduleResult（重排用）
    metrics_json: Mapped[dict] = mapped_column(JSON)


class ScheduleAccess(Base):
    """匿名浏览器会话的排程归属，不改变既有 schedules 表结构。"""
    __tablename__ = "schedule_access"
    schedule_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_hash: Mapped[str] = mapped_column(String(64), index=True)


class LoginSession(Base):
    """只保存登录令牌摘要；每个浏览器独立，服务重启不丢失。"""
    __tablename__ = "login_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(128))
    credential_stamp: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class ScheduleEvent(Base):
    __tablename__ = "schedule_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    schedule_id: Mapped[int] = mapped_column(Integer, index=True)
    type: Mapped[str] = mapped_column(String(32))  # add_dish / device_fault / delay
    payload_json: Mapped[dict] = mapped_column(JSON)
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    schedule_id: Mapped[int] = mapped_column(Integer, index=True)
    offset_min: Mapped[int] = mapped_column(Integer)  # 相对规划起点的分钟
    level: Mapped[str] = mapped_column(String(16))    # info / warn / done
    title: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(128), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(16), default="member")
    password_hash: Mapped[str] = mapped_column(String(256))
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    bootstrap_stamp: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ScheduleOwner(Base):
    __tablename__ = "schedule_owners"
    schedule_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)


class ScheduleState(Base):
    __tablename__ = "schedule_states"
    schedule_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    active_revision: Mapped[int] = mapped_column(Integer, default=0)
    progress_version: Mapped[int] = mapped_column(Integer, default=0)
    elapsed: Mapped[float] = mapped_column(Float, default=0)
    advance_ready: Mapped[bool] = mapped_column(Boolean, default=False)


class PlanRevision(Base):
    __tablename__ = "plan_revisions"
    __table_args__ = (UniqueConstraint("schedule_id", "number", name="uq_plan_revision_number"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    schedule_id: Mapped[int] = mapped_column(Integer, index=True)
    number: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(100))
    parent_id: Mapped[int] = mapped_column(Integer, default=0)
    base_progress: Mapped[int] = mapped_column(Integer, default=0)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ConfigRevision(Base):
    __tablename__ = "config_revisions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    payload: Mapped[dict] = mapped_column(JSON)
    note: Mapped[str] = mapped_column(String(300))
    actor: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ConfigHead(Base):
    __tablename__ = "config_heads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision_id: Mapped[int] = mapped_column(Integer)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(128), index=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str] = mapped_column(String(128), default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


class SchemaMigration(Base):
    __tablename__ = "schema_migrations"
    version: Mapped[str] = mapped_column(String(32), primary_key=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


@lru_cache(maxsize=1)
def get_engine():
    return create_engine(config.DATABASE_URL, pool_pre_ping=True, future=True)


def init_db() -> None:
    engine = get_engine()
    if config.DATABASE_URL.startswith("mysql"):
        with engine.connect() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS _utf8_probe (id INT) DEFAULT CHARSET=utf8mb4"
            )
            conn.commit()
    Base.metadata.create_all(engine)
    from .services.workspace import migrate_workspace
    migrate_workspace()
