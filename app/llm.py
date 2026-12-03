"""LLM 与 Embedding 客户端，统一走 OpenAI 兼容协议，便于在 DeepSeek / 通义 / vLLM 间切换。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator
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


def _estimate_tokens(*texts: str) -> int:
    """粗略估算 token 数，仅在服务端未返回 usage 时兜底。"""
    chars = sum(len(text or "") for text in texts)
    return max(1, chars // 2)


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

    def stream(
        self,
        system: str,
        user: str,
        *,
        temperature: float | None = None,
        on_usage: Callable[[int], None] | None = None,
    ) -> Iterator[str]:
        """流式对话：逐段产出增量文本，结束后统一记账。

        优先请求 `stream_options.include_usage`；部分 OpenAI 兼容服务不支持时
        自动去掉该参数重试，并用字符数估算 token，保证运行账本仍有数据。
        `on_usage` 用于把本次调用的 completion token 回传给调用方，
        计算报告生成吞吐（token/s）。
        """
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.temperature if temperature is None else temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        started = time.perf_counter()
        try:
            try:
                response = self._chat.chat.completions.create(**kwargs)
            except Exception:
                # 部分 OpenAI 兼容服务不支持 stream_options，降级为不返回 usage
                kwargs.pop("stream_options", None)
                response = self._chat.chat.completions.create(**kwargs)
        except Exception:
            _record("chat", self.model, started, status="error")
            raise

        pieces: list[str] = []
        usage = None
        completed = False
        try:
            for chunk in response:
                usage = getattr(chunk, "usage", None) or usage
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                content = getattr(delta, "content", None) if delta else None
                if content:
                    pieces.append(content)
                    yield content
            completed = True
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 - 关闭底层连接失败不影响已产出内容
                    pass
            text = "".join(pieces)
            prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
            completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
            total_tokens = int(getattr(usage, "total_tokens", 0) or 0)
            if total_tokens == 0 and text:
                prompt_tokens = prompt_tokens or _estimate_tokens(system, user)
                completion_tokens = completion_tokens or _estimate_tokens(text)
                total_tokens = prompt_tokens + completion_tokens
            if on_usage is not None:
                on_usage(completion_tokens)
            _record(
                "chat",
                self.model,
                started,
                total_tokens,
                status="ok" if completed or text else "error",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )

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
