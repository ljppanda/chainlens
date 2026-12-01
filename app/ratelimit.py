"""限流：Redis 固定窗口计数，Redis 不可用时退化为进程内计数。

用法：
    @router.post("/api/ask", dependencies=[Depends(user_rate_limit("ask", 20, 60))])

企业部署建议：
- 多实例共享 Redis，保证集群维度一致；
- 登录 / 注册按 IP 限流，问答按用户限流；
- 被拦截时返回 429 + Retry-After。
"""

from __future__ import annotations

import threading
import time
from functools import lru_cache
from typing import Any

from fastapi import Depends, HTTPException, Request, status

from .auth.deps import get_current_user
from .auth.models import User
from .config import get_settings
from .metrics import METRICS
from .observability import get_logger

logger = get_logger(__name__)


class RateLimiter:
    def __init__(self, redis_url: str = "") -> None:
        self._redis: Any = None
        self._memory: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()
        if redis_url:
            try:
                import redis

                client = redis.Redis.from_url(redis_url, decode_responses=True, socket_timeout=1)
                client.ping()
                self._redis = client
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Redis 不可用，限流退化为进程内计数",
                    extra={"extra_fields": {"error": str(exc)}},
                )

    @property
    def backend(self) -> str:
        return "redis" if self._redis is not None else "memory"

    def hit(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        """返回 (是否允许, 建议重试秒数)。"""
        if self._redis is not None:
            return self._hit_redis(key, limit, window)
        return self._hit_memory(key, limit, window)

    def _hit_redis(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        try:
            pipe = self._redis.pipeline()
            pipe.incr(key, 1)
            pipe.expire(key, window, nx=True)
            count = int(pipe.execute()[0])
            if count > limit:
                ttl = int(self._redis.ttl(key) or window)
                return False, max(1, ttl)
            return True, 0
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Redis 限流失败，降级到进程内计数",
                extra={"extra_fields": {"error": str(exc)}},
            )
            self._redis = None
            return self._hit_memory(key, limit, window)

    def _hit_memory(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        now = int(time.time())
        bucket = now // window
        composite = f"{key}:{bucket}"
        with self._lock:
            count, _ = self._memory.get(composite, (0, bucket))
            count += 1
            self._memory[composite] = (count, bucket)
            if len(self._memory) > 10_000:
                self._memory = {item: value for item, value in self._memory.items() if value[1] >= bucket - 1}
        if count > limit:
            return False, window - (now % window) or 1
        return True, 0


@lru_cache
def get_rate_limiter() -> RateLimiter:
    return RateLimiter(get_settings().redis_url)


def _enforce(key: str, scope: str, limit: int, window: int) -> None:
    if not get_settings().rate_limit_enabled:
        return
    if limit <= 0:
        return
    allowed, retry_after = get_rate_limiter().hit(f"rl:{scope}:{key}", limit, window)
    if allowed:
        return
    METRICS.inc("chainlens_rate_limit_blocked_total", {"scope": scope})
    logger.warning(
        "请求被限流",
        extra={"extra_fields": {"scope": scope, "key": key, "retry_after": retry_after}},
    )
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="请求过于频繁，请稍后重试",
        headers={"Retry-After": str(retry_after)},
    )


def ip_rate_limit(scope: str, limit: int, window: int = 60):
    def checker(request: Request) -> None:
        client = request.client.host if request.client else "unknown"
        _enforce(client, scope, limit, window)

    return checker


def user_rate_limit(scope: str, limit: int, window: int = 60):
    def checker(request: Request, user: User = Depends(get_current_user)) -> None:
        _enforce(f"user:{user.id}", scope, limit, window)

    return checker
