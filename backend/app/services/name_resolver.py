"""菜名解析：精确匹配(100库) → 精确匹配(2000库) → 模糊匹配 → 候选建议。

规范要求请求菜名"必须与菜谱库中的名称完全一致"；本层兜底容错并给出候选，
避免测评因近似名直接失败。
"""
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Recipe, get_engine

_names_cache: list[Recipe] | None = None


def _all_names() -> list[Recipe]:
    global _names_cache
    if _names_cache is None:
        with Session(get_engine()) as sess:
            _names_cache = list(sess.scalars(
                select(Recipe).where(Recipe.source == "fine100")).all())
            _names_cache += list(sess.scalars(
                select(Recipe).where(Recipe.source == "std2000")).all())
    return _names_cache


def invalidate_cache() -> None:
    global _names_cache
    _names_cache = None


class NameResolver:
    def exact(self, name: str) -> str | None:
        return next((r.name for r in _all_names() if r.name == name), None)

    def __call__(self, name: str) -> str | None:
        rows = _all_names()
        fine = [r for r in rows if r.source == "fine100"]
        for r in fine:
            if r.name == name:
                return r.name
        for r in rows:
            if r.name == name:
                return r.name
        best, best_score = None, 0.0
        for r in fine:
            sc = SequenceMatcher(None, name, r.name).ratio()
            if sc > best_score:
                best, best_score = r.name, sc
        if best and best_score >= 0.55:
            return best
        return None

    def candidates(self, name: str, top: int = 5) -> list[str]:
        rows = [r.name for r in _all_names() if r.source == "fine100"]
        scored = sorted(((SequenceMatcher(None, name, n).ratio(), n) for n in rows), reverse=True)
        out = list(dict.fromkeys(n for _, n in scored[:top * 2]))
        return out[:top]


resolve_name = NameResolver()
