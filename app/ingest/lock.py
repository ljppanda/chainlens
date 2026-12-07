"""知识同步互斥锁。

单机用进程内锁，多进程 / 多容器用 Redis SET NX 做分布式锁；
Redis 不可用时退化为进程内锁，并由任务账本中的 running 记录兜底。
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from ..config import get_settings


class SyncBusy(RuntimeError):
    """已有同步任务在执行。"""


_LOCKS: dict[str, threading.Lock] = {}
_REGISTRY = threading.Lock()
_REDIS_PREFIX = "chainlens:knowledge:lock:"
_LOCK_TTL_SECONDS = 3600


def _local_lock(name: str) -> threading.Lock:
    with _REGISTRY:
        return _LOCKS.setdefault(name, threading.Lock())


@contextmanager
def sync_lock(name: str) -> Iterator[None]:
    local = _local_lock(name)
    if not local.acquire(blocking=False):
        raise SyncBusy("已有同步任务在执行，请稍后再试")
    redis_client = None
    token = uuid.uuid4().hex
    redis_key = f"{_REDIS_PREFIX}{name}"
    try:
        redis_url = get_settings().redis_url
        if redis_url:
            try:
                import redis

                redis_client = redis.from_url(redis_url, decode_responses=True)
                if not redis_client.set(redis_key, token, nx=True, ex=_LOCK_TTL_SECONDS):
                    raise SyncBusy("其他实例正在同步知识库，请稍后再试")
            except SyncBusy:
                raise
            except Exception:  # noqa: BLE001 - Redis 不可用时退回进程内锁
                redis_client = None
        yield
    finally:
        if redis_client is not None:
            try:
                if redis_client.get(redis_key) == token:
                    redis_client.delete(redis_key)
            except Exception:  # noqa: BLE001 - 释放失败不阻塞主流程，等待 TTL 过期
                pass
        local.release()
