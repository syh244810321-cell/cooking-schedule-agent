"""Independent menu advice API; does not change the official plan response."""
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from ..agent.parse_agent import get_parsed_recipe
from ..services.name_resolver import resolve_name
from ..services.cooking_advice import cooking_advice, issued_tip
from ..schemas import RecipeProfile
from ..services.recipe_profiles import apply_profiles

router = APIRouter(prefix="/api/ui", tags=["菜单烹饪顾问"])


class AdviceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    names: list[str] = Field(min_length=1, max_length=5)
    preference: Literal["原味", "清淡", "浓郁"] = "原味"
    useAI: StrictBool = False
    operatorCount: int = Field(default=1, ge=1, le=4, strict=True)
    recipeOptions: dict[str, RecipeProfile] = Field(default_factory=dict)

    @field_validator("names")
    @classmethod
    def names_valid(cls, names):
        cleaned = [n.strip() for n in names]
        if any(not n or len(n) > 128 for n in cleaned) or len(set(cleaned)) != len(cleaned):
            raise ValueError("菜名应为1至5个不同的完整名称")
        return cleaned


def _recipes(body):
    recipes = []
    for name in body.names:
        if resolve_name.exact(name) is None:
            raise HTTPException(422, "所选菜谱不存在，请重新选择")
        got = get_parsed_recipe(name)
        if got is None:
            raise HTTPException(422, "所选菜谱暂时无法读取")
        recipes.append(got[1].model_copy(deep=True))
    try:
        recipes = apply_profiles(recipes, {name:p.model_dump() for name,p in body.recipeOptions.items()}, require_confirmation=False)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return recipes


@router.post("/cooking-advice")
def advice(body: AdviceBody):
    return cooking_advice(_recipes(body), body.preference, body.useAI, body.operatorCount)


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adviceId: str = Field(pattern=r"^[a-f0-9]{64}$")
    tipId: str = Field(pattern=r"^[a-f0-9]{64}$")
    rating: Literal["helpful","not_helpful","tasted_good","tasted_poor"]
    actualTried: StrictBool = False


@router.post("/cooking-advice/feedback")
def feedback(body: FeedbackBody, request: Request, response: Response):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from sqlalchemy.exc import IntegrityError
    from .. import config
    from ..models import AdviceFeedback, get_engine
    from .access import session_token, token_hash, COOKIE_NAME
    record=issued_tip(body.adviceId,body.tipId)
    if record is None:
        raise HTTPException(422,"建议已过期或不存在，请重新分析后反馈")
    if body.rating.startswith("tasted_") and not body.actualTried:
        raise HTTPException(422,"试做口感评价需先确认实际制作过")
    identity=getattr(request.state,"login",{})
    token=session_token(request)
    user_key=token_hash(identity.get("id") or token)
    with Session(get_engine()) as db:
        query=select(AdviceFeedback).where(AdviceFeedback.user_key==user_key,
            AdviceFeedback.advice_id==body.adviceId,AdviceFeedback.tip_id==body.tipId)
        row=db.scalar(query)
        if row is None:
            row=AdviceFeedback(user_key=user_key,advice_id=body.adviceId,tip_id=body.tipId,
                context=record["context"],suggestion=record["tip"])
            db.add(row)
        row.rating=body.rating;row.actual_tried=body.actualTried
        try:db.commit()
        except IntegrityError:
            db.rollback();row=db.scalar(query)
            if row is None:raise
            row.rating=body.rating;row.actual_tried=body.actualTried;db.commit()
    if not config.AUTH_ENABLED:
        response.set_cookie(COOKIE_NAME,token,httponly=True,samesite="lax",secure=config.SESSION_COOKIE_SECURE,max_age=14*86400)
    return {"ok":True,"rating":body.rating,"actualTried":body.actualTried,
            "evidenceClass":"user_report","message":"反馈已保存；用户自报评价与独立试做验收分开统计"}


class ChatTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=3000)

    @field_validator("content")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():raise ValueError("消息不能为空")
        return value.strip()


class ChatBody(AdviceBody):
    names: list[str] = Field(default_factory=list, max_length=5)
    message: str = Field(min_length=1, max_length=1200)
    history: list[ChatTurn] = Field(default_factory=list, max_length=8)

    @field_validator("message")
    @classmethod
    def message_nonblank(cls, value):
        if not value.strip():raise ValueError("请先输入做饭问题")
        return value.strip()

    @field_validator("history")
    @classmethod
    def bounded_history(cls, values):
        if sum(len(v.content) for v in values)>12000:raise ValueError("对话过长，请开启新对话")
        if any(v.role != ("user" if i%2==0 else "assistant") for i,v in enumerate(values)) or len(values)%2:
            raise ValueError("历史消息须由完整的提问与回答组成")
        return values


@router.post("/cooking-advice/chat")
def chat(body: ChatBody):
    from ..services.cooking_chat import cooking_chat
    return cooking_chat(_recipes(body), body.message, [m.model_dump() for m in body.history], body.preference, body.operatorCount)
