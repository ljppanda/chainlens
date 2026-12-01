"""结构化日志与请求上下文。

- 所有日志输出为单行 JSON，便于 ELK / Loki 采集；
- 通过 contextvar 传递 request_id，业务代码无需显式传参；
- 敏感字段（password / token / api_key）统一脱敏。
"""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

request_id_var: ContextVar[str] = ContextVar("request_id", default="")

_SENSITIVE = re.compile(r"(password|token|secret|api_key|authorization)", re.I)


def current_request_id() -> str:
    return request_id_var.get()


def mask(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: ("***" if _SENSITIVE.search(str(key)) else mask(item)) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask(item) for item in value]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        request_id = getattr(record, "request_id", "") or current_request_id()
        if request_id:
            payload["request_id"] = request_id
        extra = getattr(record, "extra_fields", None)
        if extra:
            payload.update(mask(extra))
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())

    # 降低第三方库噪音
    for noisy in ("httpx", "httpcore", "openai", "neo4j", "pymilvus", "chromadb", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
