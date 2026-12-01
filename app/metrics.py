"""轻量 Prometheus 指标。

不引入 prometheus_client，保持依赖精简；输出符合 Prometheus 文本格式，
可直接被 /metrics 抓取。
"""

from __future__ import annotations

import threading
from collections import defaultdict
from typing import Any

_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)


def _labels_text(labels: dict[str, Any] | None) -> str:
    if not labels:
        return ""
    body = ",".join(f'{key}="{str(value)}"' for key, value in sorted(labels.items()))
    return "{" + body + "}"


class _Histogram:
    __slots__ = ("count", "total", "buckets")

    def __init__(self) -> None:
        self.count = 0
        self.total = 0.0
        self.buckets = [0] * len(_BUCKETS)

    def observe(self, value: float) -> None:
        self.count += 1
        self.total += value
        for index, upper in enumerate(_BUCKETS):
            if value <= upper:
                self.buckets[index] += 1


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, dict[tuple, float]] = defaultdict(dict)
        self._histograms: dict[str, dict[tuple, _Histogram]] = defaultdict(dict)
        self._gauges: dict[str, dict[tuple, float]] = defaultdict(dict)
        self._help: dict[str, str] = {}

    def describe(self, name: str, help_text: str) -> None:
        self._help[name] = help_text

    def inc(self, name: str, labels: dict[str, Any] | None = None, amount: float = 1.0) -> None:
        key = tuple(sorted((labels or {}).items()))
        with self._lock:
            self._counters[name][key] = self._counters[name].get(key, 0.0) + amount

    def observe(self, name: str, value: float, labels: dict[str, Any] | None = None) -> None:
        key = tuple(sorted((labels or {}).items()))
        with self._lock:
            histogram = self._histograms[name].get(key)
            if histogram is None:
                histogram = _Histogram()
                self._histograms[name][key] = histogram
            histogram.observe(value)

    def gauge(self, name: str, value: float, labels: dict[str, Any] | None = None) -> None:
        key = tuple(sorted((labels or {}).items()))
        with self._lock:
            self._gauges[name][key] = value

    def render(self) -> str:
        lines: list[str] = []
        with self._lock:
            counters = {name: dict(values) for name, values in self._counters.items()}
            histograms = {
                name: {key: (item.count, item.total, list(item.buckets)) for key, item in values.items()}
                for name, values in self._histograms.items()
            }
            gauges = {name: dict(values) for name, values in self._gauges.items()}

        for name, values in sorted(counters.items()):
            lines.append(f"# HELP {name} {self._help.get(name, name)}")
            lines.append(f"# TYPE {name} counter")
            for key, value in sorted(values.items()):
                lines.append(f"{name}{_labels_text(dict(key))} {value}")

        for name, values in sorted(histograms.items()):
            lines.append(f"# HELP {name} {self._help.get(name, name)}")
            lines.append(f"# TYPE {name} histogram")
            for key, (count, total, buckets) in sorted(values.items()):
                label_dict = dict(key)
                for index, upper in enumerate(_BUCKETS):
                    lines.append(f"{name}_bucket{_labels_text({**label_dict, 'le': upper})} {buckets[index]}")
                lines.append(f"{name}_bucket{_labels_text({**label_dict, 'le': '+Inf'})} {count}")
                lines.append(f"{name}_sum{_labels_text(label_dict)} {total}")
                lines.append(f"{name}_count{_labels_text(label_dict)} {count}")

        for name, values in sorted(gauges.items()):
            lines.append(f"# HELP {name} {self._help.get(name, name)}")
            lines.append(f"# TYPE {name} gauge")
            for key, value in sorted(values.items()):
                lines.append(f"{name}{_labels_text(dict(key))} {value}")

        return "\n".join(lines) + "\n"


METRICS = MetricsRegistry()
METRICS.describe("chainlens_http_requests_total", "HTTP 请求总数")
METRICS.describe("chainlens_http_request_duration_seconds", "HTTP 请求耗时")
METRICS.describe("chainlens_llm_requests_total", "LLM / Embedding 调用总数")
METRICS.describe("chainlens_llm_request_duration_seconds", "LLM / Embedding 调用耗时")
METRICS.describe("chainlens_llm_tokens_total", "LLM 消耗 token 数")
METRICS.describe("chainlens_rate_limit_blocked_total", "被限流拦截的请求数")
METRICS.describe("chainlens_retrieval_degraded_total", "检索降级次数")
