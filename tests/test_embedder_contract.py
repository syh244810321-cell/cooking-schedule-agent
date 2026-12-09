"""Ollama 向量接口的批量请求与维度校验。"""
import json

import httpx
import pytest

from app.rag import embedder


def test_ollama_embed_batches_and_checks_dimensions(monkeypatch):
    calls = []
    original_client = httpx.Client

    def handler(request):
        assert request.url.path == "/api/embed"
        payload = json.loads(request.content)
        calls.append(len(payload["input"]))
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0, 0.0]
                                                      for _ in payload["input"]]})

    monkeypatch.setattr(embedder.config, "EMBED_DIM", 3)
    monkeypatch.setattr(embedder.httpx, "Client",
                        lambda **kwargs: original_client(transport=httpx.MockTransport(handler)))
    result = embedder.OllamaEmbedder().embed(["菜"] * 33)
    assert len(result) == 33 and calls == [32, 1]

    def bad_handler(request):
        return httpx.Response(200, json={"embeddings": [[1.0]]})

    monkeypatch.setattr(embedder.httpx, "Client",
                        lambda **kwargs: original_client(transport=httpx.MockTransport(bad_handler)))
    with pytest.raises(RuntimeError, match="维度"):
        embedder.OllamaEmbedder().embed(["菜"])
