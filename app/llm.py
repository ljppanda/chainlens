"""LLM 与 Embedding 客户端，统一走 OpenAI 兼容协议，便于在 DeepSeek / 通义 / vLLM 间切换。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any

from openai import OpenAI

from .config import get_settings
from .metrics import METRICS

_JSON_BLOCK = re.compile(r"\{.*\}", re.S)


@dataclass
class Usage:
    """单次请求内的 token 与成本累计，用于运行账本。

    通过 ContextVar 注入：同步调用直接读取；LangGraph 在线程池中执行节点时，
    复制的是上下文映射而不是对象本身，因此多个节点仍然累加到同一个实例。
    """

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    embedding_tokens: int = 0
    cost: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


_usage_var: ContextVar[Usage | None] = ContextVar("chainlens_usage", default=None)


@contextmanager
def usage_scope() -> Iterator[Usage]:
    """采集一段代码内所有 LLM / Embedding 调用的用量。"""
    usage = Usage()
    token = _usage_var.set(usage)
    try:
        yield usage
    finally:
        _usage_var.reset(token)


def _accumulate(kind: str, total: int, prompt: int, completion: int) -> None:
    usage = _usage_var.get()
    if usage is None:
        return
    settings = get_settings()
    usage.calls += 1
    usage.total_tokens += total
    usage.prompt_tokens += prompt
    usage.completion_tokens += completion
    if kind == "embedding":
        usage.embedding_tokens += total
        usage.cost += total * settings.embedding_price_per_million / 1_000_000
    else:
        usage.cost += prompt * settings.llm_input_price_per_million / 1_000_000
        usage.cost += completion * settings.llm_output_price_per_million / 1_000_000


def _record(
    kind: str,
    model: str,
    started: float,
    tokens: int = 0,
    status: str = "ok",
    *,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
) -> None:
    METRICS.inc("chainlens_llm_requests_total", {"kind": kind, "model": model, "status": status})
    METRICS.observe(
        "chainlens_llm_request_duration_seconds",
        time.perf_counter() - started,
        {"kind": kind, "model": model},
    )
    if tokens:
        METRICS.inc("chainlens_llm_tokens_total", {"kind": kind, "model": model}, tokens)
    if status != "error":
        _accumulate(kind, tokens, prompt_tokens, completion_tokens)


def extract_json(text: str) -> dict[str, Any]:
    """从模型输出里提取 JSON，兼容 ```json 代码块与前后解释性文字。"""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    match = _JSON_BLOCK.search(text)
    if not match:
        raise ValueError(f"模型未返回 JSON: {text[:200]}")
    return json.loads(match.group(0))


class LLMClient:
    def __init__(self) -> None:
        settings = get_settings()
        self.model = settings.llm_model
        self.embedding_model = settings.embedding_model
        self.temperature = settings.llm_temperature
        self._chat = OpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key or "not-configured",
            timeout=120,
            max_retries=2,
        )
        self._embed = OpenAI(
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key or settings.llm_api_key or "not-configured",
            timeout=120,
            max_retries=2,
        )

    def chat(
        self,
        system: str,
        user: str,
        *,
        temperature: float | None = None,
        json_mode: bool = False,
    ) -> str:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.temperature if temperature is None else temperature,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        started = time.perf_counter()
        try:
            try:
                response = self._chat.chat.completions.create(**kwargs)
            except Exception:
                # 部分 OpenAI 兼容服务不支持 response_format，降级为纯提示词约束
                kwargs.pop("response_format", None)
                response = self._chat.chat.completions.create(**kwargs)
        except Exception:
            _record("chat", self.model, started, status="error")
            raise
        usage = getattr(response, "usage", None)
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        _record(
            "chat",
            self.model,
            started,
            int(getattr(usage, "total_tokens", 0) or 0),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        return (response.choices[0].message.content or "").strip()

    def chat_json(self, system: str, user: str) -> dict[str, Any]:
        text = self.chat(system, user, json_mode=True)
        return extract_json(text)

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        # DashScope 等服务的单次 batch 上限较小，取保守值
        batch_size = 10
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            started = time.perf_counter()
            try:
                response = self._embed.embeddings.create(model=self.embedding_model, input=batch)
            except Exception:
                _record("embedding", self.embedding_model, started, status="error")
                raise
            usage = getattr(response, "usage", None)
            total_tokens = int(getattr(usage, "total_tokens", 0) or 0)
            _record(
                "embedding",
                self.embedding_model,
                started,
                total_tokens,
                prompt_tokens=total_tokens,
            )
            vectors.extend(item.embedding for item in response.data)
        return vectors

    def embed_one(self, text: str) -> list[float]:
        return self.embed([text])[0]


@lru_cache
def get_llm() -> LLMClient:
    return LLMClient()
