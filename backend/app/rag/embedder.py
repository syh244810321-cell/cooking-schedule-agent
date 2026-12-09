"""嵌入后端：ollama(bge-m3) 为主，hash 词面回退保证无 GPU/无网络也能全流程运行。"""
import hashlib
import math
import re

import httpx

from .. import config


class HashEmbedder:
    """字符 n-gram 哈希嵌入：零依赖词面相似度，中文友好，用于开发/离线兜底。"""

    dim = 512

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        text = re.sub(r"\s+", "", text)
        grams = [text[i:i + n] for n in (1, 2, 3) for i in range(max(1, len(text) - n + 1))]
        for g in grams:
            h = int(hashlib.md5(g.encode("utf-8")).hexdigest(), 16)
            vec[h % self.dim] += 1.0 / math.sqrt(len(grams))
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]


class OllamaEmbedder:
    def __init__(self) -> None:
        self.dim = config.EMBED_DIM

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        with httpx.Client(timeout=120) as cli:
            for i in range(0, len(texts), 32):
                chunk = texts[i:i + 32]
                r = cli.post(f"{config.OLLAMA_URL}/api/embed",
                             json={"model": config.EMBED_MODEL, "input": chunk})
                r.raise_for_status()
                vectors = r.json()["embeddings"]
                if len(vectors) != len(chunk) or any(len(v) != self.dim for v in vectors):
                    raise RuntimeError("嵌入模型返回的向量数量或维度不符")
                out.extend(vectors)
        return out


_backend = None


def get_embedder():
    global _backend
    if _backend is None:
        if config.EMBED_BACKEND == "ollama":
            try:
                be = OllamaEmbedder()
                be.embed(["连通性探测"])
                _backend = be
            except Exception:
                if config.REQUIRE_EMBED_MODEL:
                    raise RuntimeError(f"嵌入模型 {config.EMBED_MODEL} 未就绪")
                _backend = HashEmbedder()
        else:
            _backend = HashEmbedder()
    return _backend
