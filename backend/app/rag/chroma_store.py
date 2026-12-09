"""ChromaDB 嵌入式封装：菜谱步骤块 / 解析范例 / 设备知识三个集合。"""
import threading

import chromadb

from .. import config
from .embedder import HashEmbedder, get_embedder

_lock = threading.Lock()
_client = None

COLL_STEPS_100 = "steps_fine100"    # 100 道精细菜谱步骤（few-shot / 同名回填）
COLL_STEPS_2000 = "steps_std2000"   # 2000 道标准库步骤（参数回填语料）
COLL_DEVICE_KB = "device_kb"        # 设备能力知识块


def get_client() -> "chromadb.api.ClientAPI":
    global _client
    with _lock:
        if _client is None:
            config.CHROMA_DIR.mkdir(parents=True, exist_ok=True)
            _client = chromadb.PersistentClient(path=str(config.CHROMA_DIR))
        return _client


def collection(name: str, create: bool = True):
    emb = get_embedder()
    signature = "hash:512" if isinstance(emb, HashEmbedder) else f"ollama:{config.EMBED_MODEL}:{emb.dim}"
    try:
        coll = get_client().get_collection(name, embedding_function=None)
    except Exception:
        if not create:
            raise
        coll = get_client().create_collection(name, embedding_function=None,
                                              metadata={"hnsw:space": "cosine",
                                                        "embedder": signature})
    if (coll.metadata or {}).get("embedder") != signature:
        raise RuntimeError(f"向量索引 {name} 与当前嵌入模型不匹配，需重建")
    return coll


def reset_collections() -> None:
    client = get_client()
    for name in (COLL_STEPS_100, COLL_STEPS_2000, COLL_DEVICE_KB):
        try:
            client.delete_collection(name)
        except Exception:
            pass


def index_ready(fine_steps: int, standard_steps: int) -> bool:
    sizes = counts()
    return (sizes[COLL_STEPS_100] == fine_steps and
            sizes[COLL_STEPS_2000] == standard_steps and
            sizes[COLL_DEVICE_KB] > 0)


def upsert(name: str, ids: list[str], docs: list[str], metas: list[dict], batch: int = 2000) -> None:
    coll = collection(name)
    emb = get_embedder()
    for i in range(0, len(ids), batch):
        b_ids, b_docs, b_metas = ids[i:i + batch], docs[i:i + batch], metas[i:i + batch]
        vecs = emb.embed(b_docs)
        coll.upsert(ids=b_ids, documents=b_docs, metadatas=b_metas, embeddings=vecs)


def query(name: str, text: str, top_k: int = 3, where: dict | None = None) -> list[dict]:
    try:
        coll = collection(name, create=False)
    except Exception:
        return []
    if coll.count() == 0:
        return []
    if where and len(where) > 1:
        where = {"$and": [{k: v} for k, v in where.items()]}
    emb = get_embedder()
    vec = emb.embed([text])
    res = coll.query(query_embeddings=vec, n_results=min(top_k, coll.count()),
                     where=where, include=["documents", "metadatas", "distances"])
    hits = []
    for i in range(len(res["ids"][0])):
        hits.append({
            "id": res["ids"][0][i],
            "doc": res["documents"][0][i],
            "meta": res["metadatas"][0][i],
            "score": 1.0 - float(res["distances"][0][i]),
        })
    return hits


def counts() -> dict[str, int]:
    out = {}
    for name in (COLL_STEPS_100, COLL_STEPS_2000, COLL_DEVICE_KB):
        try:
            out[name] = collection(name, create=False).count()
        except Exception:
            out[name] = 0
    return out
