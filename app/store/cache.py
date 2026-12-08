"""语义缓存：命中相似问题的历史答案，降低重复查询的 token 成本。

演示实现使用线性扫描；生产可替换为 RediSearch KNN 或向量库中的缓存集合。
"""

from __future__ import annotations

import json
import math
from functools import lru_cache

from ..config import get_settings

_KEY = "chainlens:semcache"
_MAX_ITEMS = 500


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=False))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    if norm_left == 0 or norm_right == 0:
        return 0.0
    return dot / (norm_left * norm_right)


class SemanticCache:
    def __init__(self, redis_url: str = "", threshold: float = 0.92) -> None:
        self.threshold = threshold
        self._memory: list[tuple[str, list[float], str]] = []
        self._redis = None
        if redis_url:
            try:
                import redis

                client = redis.from_url(redis_url, decode_responses=True)
                client.ping()
                self._redis = client
            except Exception:
                self._redis = None

    def _load(self) -> list[tuple[str, list[float], str]]:
        if not self._redis:
            return self._memory
        try:
            raw_items = self._redis.lrange(_KEY, 0, -1)
            return [
                (item.get("namespace", ""), item["vector"], item["answer"])
                for item in (json.loads(raw) for raw in raw_items)
            ]
        except Exception:
            return []

    def get(self, vector: list[float], namespace: str = "") -> str | None:
        best_answer: str | None = None
        best_score = 0.0
        for item_namespace, cached_vector, answer in self._load():
            if item_namespace != namespace:
                continue
            score = _cosine(vector, cached_vector)
            if score > best_score:
                best_score, best_answer = score, answer
        return best_answer if best_score >= self.threshold else None

    def set(self, vector: list[float], answer: str, namespace: str = "") -> None:
        if self._redis:
            try:
                self._redis.rpush(
                    _KEY,
                    json.dumps({"vector": vector, "answer": answer, "namespace": namespace}, ensure_ascii=False),
                )
                self._redis.ltrim(_KEY, -_MAX_ITEMS, -1)
                return
            except Exception:
                pass
        self._memory.append((namespace, vector, answer))
        self._memory = self._memory[-_MAX_ITEMS:]

    @property
    def backend(self) -> str:
        return "redis" if self._redis else "memory"


@lru_cache
def get_cache() -> SemanticCache:
    settings = get_settings()
    return SemanticCache(settings.redis_url, settings.cache_threshold)
