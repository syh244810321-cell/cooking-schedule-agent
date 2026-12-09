"""三数据源入库：CSV 菜谱 → MySQL（SQLAlchemy 自动建表）+ Chroma 步骤块。

数据治理：UTF-8 净化（2000 库文件含二进制字符）、步骤切分、设备知识切块。
"""
import csv
import json
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..models import Recipe, get_engine
from ..services.normalize import clean
from . import chroma_store

STEP_RE = re.compile(r"第\d+步[：:]")


def split_steps(raw: str) -> list[str]:
    raw = clean(raw)
    if not STEP_RE.search(raw):
        parts = [p for p in re.split(r"[；;]", raw) if p.strip()]
        return [p.strip().strip("；;") for p in parts if p.strip()]
    pos = [(m.start(), m.end()) for m in STEP_RE.finditer(raw)]
    out = []
    for i, (s, e) in enumerate(pos):
        end = pos[i + 1][0] if i + 1 < len(pos) else len(raw)
        body = raw[e:end].strip().strip("；;。")
        if body:
            out.append(body)
    return out


def _read_csv_text(path) -> str:
    """鲁棒读取：UTF-8 / GBK(2000库实为GB2312) / UTF-16 自动探测，并去除 NUL 字符。"""
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            text = raw.decode(enc)
        except Exception:
            continue
        if "名称" in text[:200]:
            return text.replace("\x00", "")
    return raw.decode("utf-8", errors="replace").replace("\x00", "")


def load_csv(path, source: str) -> list[dict]:
    rows = []
    seen: dict[str, int] = {}
    text = _read_csv_text(path)
    reader = csv.DictReader(text.splitlines())
    for r in reader:
        r = {clean(k): v for k, v in r.items() if k}
        name = clean(r.get("名称", "") or "")
        if not name:
            continue
        n = seen.get(name, 0)
        seen[name] = n + 1
        # 同名菜谱（如"麻辣对虾"出现两次）用序号区分，首条作为该名称的权威版本
        key = f"{source}{name}" if n == 0 else f"{source}{name}#{n}"
        rows.append({
            "id": f"{source}:{uuid.uuid5(uuid.NAMESPACE_URL, key)}",
            "name": name,
            "source": source,
            "labels": clean(r.get("label", "") or ""),
            "ingredients_raw": clean(r.get("食材清单", "")),
            "steps_raw": clean(r.get("烹饪步骤", "")),
        })
    return rows


def ingest_all(force: bool = False) -> dict:
    """全量入库（幂等）。返回统计。"""
    stats = {"recipes": 0, "steps_100": 0, "steps_2000": 0, "device_kb": 0, "skipped": False}
    recipes = load_csv(config.CSV_100, "fine100") + load_csv(config.CSV_2000, "std2000")
    expected_100 = sum(len(split_steps(r["steps_raw"])) for r in recipes if r["source"] == "fine100")
    expected_2000 = sum(len(split_steps(r["steps_raw"])) for r in recipes if r["source"] == "std2000")
    engine = get_engine()
    with Session(engine) as sess:
        existing = sess.scalar(select(Recipe.id).limit(1))
        if existing and not force and chroma_store.index_ready(expected_100, expected_2000):
            stats["skipped"] = True
            return stats
        for r in recipes:
            sess.merge(Recipe(**r))
        sess.commit()
        stats["recipes"] = len(recipes)
        chroma_store.reset_collections()

        # 步骤块入向量库
        ids100, docs100, meta100 = [], [], []
        ids2k, docs2k, meta2k = [], [], []
        for r in recipes:
            steps = split_steps(r["steps_raw"])
            for i, s in enumerate(steps):
                meta = {"recipe": r["name"], "step_no": i, "source": r["source"]}
                if r["source"] == "fine100":
                    ids100.append(f"{r['id']}:{i}"); docs100.append(s); meta100.append(meta)
                else:
                    ids2k.append(f"{r['id']}:{i}"); docs2k.append(s); meta2k.append(meta)
        if ids100:
            chroma_store.upsert(chroma_store.COLL_STEPS_100, ids100, docs100, meta100)
            stats["steps_100"] = len(ids100)
        if ids2k:
            chroma_store.upsert(chroma_store.COLL_STEPS_2000, ids2k, docs2k, meta2k)
            stats["steps_2000"] = len(ids2k)

        # 设备知识块
        dev = json.loads(config.DEVICE_PARAMS.read_text(encoding="utf-8"))
        kb_ids, kb_docs, kb_meta = [], [], []
        for d in dev.get("设备清单", []):
            name = d["设备名称"]
            for p in d.get("参数", []):
                text = f"设备「{name}」参数「{p['参数名']}」：{json.dumps(p, ensure_ascii=False)}"
                kb_ids.append("kb:" + uuid.uuid5(uuid.NAMESPACE_URL, text).hex[:16])
                kb_docs.append(text)
                kb_meta.append({"device": name, "param": p["参数名"]})
        if kb_ids:
            chroma_store.upsert(chroma_store.COLL_DEVICE_KB, kb_ids, kb_docs, kb_meta)
            stats["device_kb"] = len(kb_ids)
    return stats
