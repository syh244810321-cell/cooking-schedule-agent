"""LLM 客户端：双后端自动选择，保证"智能体默认真调模型"。

- cloud ：OpenAI 兼容云 API（DeepSeek/GLM/Qwen，需 LLM_API_KEY）——精度优先
- ollama：本地 Ollama 容器的 OpenAI 兼容端点（qwen2.5:3b-instruct，无需 key/无需外网）
          ——零配置默认，赛题"基于大语言模型"开箱即真
- none  ：两者皆不可达时，规则引擎兜底（解析链路永不阻塞）

选择策略 LLM_BACKEND=auto：有云 key 用云；否则探测本地 Ollama；都无则 none。
"""
import json
import threading

import httpx

from .. import config

_usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "failures": 0}
_backend_lock = threading.Lock()
_backend: dict | None = None          # {"kind": "cloud"|"ollama", "model": str}
_warmup = {"running": False, "done": 0, "total": 0, "enhanced": 0}


def _probe_ollama() -> bool:
    try:
        with httpx.Client(timeout=3) as cli:
            r = cli.get(f"{config.OLLAMA_URL}/api/tags")
            r.raise_for_status()
            return any(model.get("name") == config.LLM_OLLAMA_MODEL or
                       model.get("model") == config.LLM_OLLAMA_MODEL
                       for model in r.json().get("models", []))
    except Exception:
        return False


def resolve_backend() -> dict | None:
    """按配置解析当前可用后端（结果缓存，失败自动降级）。"""
    global _backend
    with _backend_lock:
        if _backend is not None:
            return _backend
        mode = getattr(config, "LLM_BACKEND", "auto")
        if mode in ("auto", "cloud") and config.LLM_API_KEY:
            _backend = {"kind": "cloud", "model": config.LLM_MODEL}
        elif mode in ("auto", "ollama") and _probe_ollama():
            _backend = {"kind": "ollama", "model": config.LLM_OLLAMA_MODEL}
        else:
            _backend = {"kind": "none", "model": ""}
        return _backend


def reset_backend() -> None:
    """后端变更后手动重置（如运行中放好 .env）。"""
    global _backend
    with _backend_lock:
        _backend = None


def status() -> dict:
    b = resolve_backend()
    return {"backend": b["kind"], "model": b["model"], "usage": dict(_usage),
            "warmup": dict(_warmup)}


def available() -> bool:
    return resolve_backend()["kind"] != "none"


def chat_json(system: str, user: str, max_tokens: int = 2000, *, timeout: float | None = None, attempts: int = 2) -> dict | list | None:
    """调用当前后端并解析 JSON 输出；失败返回 None（调用方回退规则解析）。"""
    b = resolve_backend()
    if b["kind"] == "none":
        return None
    if b["kind"] == "ollama":
        body = {
            "model": b["model"],
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "format": "json",
            "temperature": 0.1,
            "options": {"num_predict": max_tokens},
            "stream": False,
        }
        url = f"{config.OLLAMA_URL}/api/chat"
        headers = {}
    else:
        body = {
            "model": b["model"],
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.1,
            "max_tokens": max_tokens,
        }
        url = f"{config.LLM_BASE_URL}/chat/completions"
        headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"}

    for _ in range(attempts):
        try:
            with httpx.Client(timeout=config.LLM_TIMEOUT if timeout is None else timeout) as cli:
                r = cli.post(url, json=body, headers=headers)
                r.raise_for_status()
                data = r.json()
            _usage["calls"] += 1
            if b["kind"] == "ollama":
                content = data.get("message", {}).get("content", "")
                _usage["prompt_tokens"] += data.get("prompt_eval_count", 0)
                _usage["completion_tokens"] += data.get("eval_count", 0)
            else:
                u = data.get("usage") or {}
                _usage["prompt_tokens"] += u.get("prompt_tokens", 0)
                _usage["completion_tokens"] += u.get("completion_tokens", 0)
                content = data["choices"][0]["message"]["content"]
            return json.loads(content)
        except Exception:
            _usage["failures"] += 1
    return None
