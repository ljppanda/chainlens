"""评测门禁：把一次评测结果与基线阈值对比，判断是否发生回归。

设计取舍：
- 基线只保存「阈值」而不是某次运行的原始数值，阈值可读、可评审；
- 质量指标用下限（min），延迟用上限（max），支持可选指标（judge 未开启时跳过）；
- 门禁是纯函数，CI 与本地脚本共用，避免把判定逻辑散落在脚本里。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

QUALITY_METRICS = (
    "evidence_recall",
    "context_precision",
    "entity_recall",
    "answer_entity_coverage",
    "citation_validity",
    "faithfulness",
    "relevance",
    "correctness",
)
LATENCY_METRICS = ("latency_avg_ms", "latency_p95_ms")
JUDGE_METRICS = ("faithfulness", "relevance", "correctness")
REQUIRED_METRICS = (
    "evidence_recall",
    "context_precision",
    "entity_recall",
    "answer_entity_coverage",
    "citation_validity",
    "latency_p95_ms",
)
VALID_MODES = ("hybrid", "vector_only", "graph_only")
BASELINE_VERSION = 1


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def check_gate(
    summary: dict[str, Any],
    records: list[dict[str, Any]],
    baseline: dict[str, Any],
    tolerance: float = 0.0,
    strict: bool = False,
) -> dict[str, Any]:
    """对比评测结果与基线。

    tolerance 只放宽质量指标下限与延迟上限，用于吸收 LLM 采样波动；
    strict=True 时，基线条目中标记为 optional 但结果缺失的指标也判失败。
    """
    checks: list[dict[str, Any]] = []

    expected_mode = baseline.get("mode")
    actual_mode = summary.get("mode") or summary.get("retrieval_mode")
    checks.append(
        {
            "name": "mode",
            "status": "pass" if actual_mode == expected_mode else "fail",
            "actual": actual_mode,
            "threshold": expected_mode,
            "detail": "检索模式需与基线一致",
        }
    )

    expected_samples = int(baseline.get("samples") or 0)
    actual_samples = int(summary.get("samples") or 0)
    checks.append(
        {
            "name": "samples",
            "status": "pass" if actual_samples >= expected_samples else "fail",
            "actual": actual_samples,
            "threshold": expected_samples,
            "detail": "样本数不得少于基线",
        }
    )

    expected_ids = [str(item) for item in baseline.get("case_ids") or []]
    actual_ids = [str(item.get("id")) for item in records if item.get("id") is not None]
    if expected_ids:
        missing = sorted(set(expected_ids) - set(actual_ids))
        extra = sorted(set(actual_ids) - set(expected_ids))
        ok = not missing and not extra
        detail = "题目集合与基线一致"
        if missing:
            detail = f"缺少题目：{', '.join(missing)}"
        elif extra:
            detail = f"多出题目：{', '.join(extra)}"
        checks.append(
            {
                "name": "case_ids",
                "status": "pass" if ok else "fail",
                "actual": len(actual_ids),
                "threshold": len(expected_ids),
                "detail": detail,
            }
        )

    for metric, rule in (baseline.get("thresholds") or {}).items():
        if not isinstance(rule, dict):
            continue
        optional = bool(rule.get("optional"))
        actual = _as_float(summary.get(metric))
        if actual is None:
            status = "fail" if strict or not optional else "skip"
            checks.append(
                {
                    "name": metric,
                    "status": status,
                    "actual": None,
                    "threshold": rule,
                    "detail": "结果缺少该指标" + ("（可选）" if optional else ""),
                }
            )
            continue

        failures: list[str] = []
        if "min" in rule:
            floor = float(rule["min"]) - tolerance
            if actual < floor:
                failures.append(f"低于下限 {floor:.3f}")
        if "max" in rule:
            ceiling = float(rule["max"]) * (1 + tolerance)
            if actual > ceiling:
                failures.append(f"高于上限 {ceiling:.0f}")
        checks.append(
            {
                "name": metric,
                "status": "fail" if failures else "pass",
                "actual": round(actual, 3),
                "threshold": rule,
                "detail": "；".join(failures) or "达标",
            }
        )

    passed = all(check["status"] != "fail" for check in checks)
    return {
        "passed": passed,
        "mode": actual_mode,
        "baseline_version": baseline.get("schema_version", BASELINE_VERSION),
        "checks": checks,
        "failed": [check["name"] for check in checks if check["status"] == "fail"],
    }


def format_gate(result: dict[str, Any]) -> str:
    """把门禁结果渲染成便于终端 / CI 日志阅读的表格。"""
    lines = [
        f"评测门禁：{'通过' if result.get('passed') else '未通过'} （mode={result.get('mode') or '-'}）",
        "",
        "| 检查项 | 实际 | 阈值 | 结果 | 说明 |",
        "|---|---|---|---|---|",
    ]
    status_label = {"pass": "PASS", "fail": "FAIL", "skip": "SKIP"}
    for check in result.get("checks", []):
        threshold = check.get("threshold")
        if isinstance(threshold, dict):
            threshold_text = " ".join(f"{key}={value}" for key, value in threshold.items())
        else:
            threshold_text = str(threshold)
        lines.append(
            f"| {check['name']} | {check.get('actual')} | {threshold_text} | "
            f"{status_label.get(check['status'], check['status'])} | {check.get('detail', '')} |"
        )
    if result.get("failed"):
        lines += ["", f"未通过项：{', '.join(result['failed'])}"]
    return "\n".join(lines)


def build_baseline(
    summary: dict[str, Any],
    records: list[dict[str, Any]],
    industry: str,
    mode: str | None = None,
    margin: float = 0.02,
    latency_margin: float = 0.3,
    source: str = "",
    notes: str = "",
) -> dict[str, Any]:
    """从一次评测结果生成基线，阈值 = 观测值 - margin（延迟按比例放宽）。"""
    thresholds: dict[str, dict[str, Any]] = {}
    for metric in QUALITY_METRICS:
        value = _as_float(summary.get(metric))
        if value is None:
            continue
        rule: dict[str, Any] = {"min": round(max(0.0, value - margin), 3)}
        if metric in JUDGE_METRICS:
            rule["optional"] = True
        thresholds[metric] = rule
    for metric in LATENCY_METRICS:
        value = _as_float(summary.get(metric))
        if value is None:
            continue
        thresholds[metric] = {"max": int(round(value * (1 + latency_margin)))}

    case_ids = [str(item.get("id")) for item in records if item.get("id") is not None]
    return {
        "schema_version": BASELINE_VERSION,
        "industry": industry,
        "mode": mode or summary.get("mode") or summary.get("retrieval_mode"),
        "samples": len(case_ids) or int(summary.get("samples") or 0),
        "case_ids": case_ids,
        "thresholds": thresholds,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source": source,
        "notes": notes,
    }


def validate_baseline(
    baseline: dict[str, Any],
    golden_cases: list[dict[str, Any]],
    industry: str | None = None,
) -> list[str]:
    """校验基线文件与评测集是否自洽，返回人类可读的错误列表。"""
    errors: list[str] = []
    if baseline.get("schema_version") != BASELINE_VERSION:
        errors.append(f"schema_version 应为 {BASELINE_VERSION}，实际为 {baseline.get('schema_version')}")
    if industry and baseline.get("industry") != industry:
        errors.append(f"industry 应为 {industry}，实际为 {baseline.get('industry')}")
    if baseline.get("mode") not in VALID_MODES:
        errors.append(f"mode 非法：{baseline.get('mode')}")

    golden_ids = [str(case.get("id")) for case in golden_cases]
    if len(golden_ids) != len(set(golden_ids)):
        errors.append("golden set 存在重复题目 id")
    for case in golden_cases:
        if not case.get("id") or not case.get("question"):
            errors.append("golden set 存在缺少 id / question 的题目")
            break

    case_ids = [str(item) for item in baseline.get("case_ids") or []]
    if len(case_ids) != len(set(case_ids)):
        errors.append("基线 case_ids 存在重复")
    missing = sorted(set(golden_ids) - set(case_ids))
    extra = sorted(set(case_ids) - set(golden_ids))
    if missing:
        errors.append(f"基线缺少题目：{', '.join(missing)}")
    if extra:
        errors.append(f"基线包含评测集之外的题目：{', '.join(extra)}")
    if int(baseline.get("samples") or 0) != len(golden_ids):
        errors.append(f"samples 应为 {len(golden_ids)}，实际为 {baseline.get('samples')}")

    thresholds = baseline.get("thresholds") or {}
    if not thresholds:
        errors.append("thresholds 不能为空")
    for metric in REQUIRED_METRICS:
        if metric not in thresholds:
            errors.append(f"缺少必需指标阈值：{metric}")
    for metric, rule in thresholds.items():
        if not isinstance(rule, dict):
            errors.append(f"{metric} 阈值必须是对象")
            continue
        if "min" not in rule and "max" not in rule:
            errors.append(f"{metric} 至少需要 min 或 max")
            continue
        for key in ("min", "max"):
            if key in rule and _as_float(rule[key]) is None:
                errors.append(f"{metric}.{key} 不是数字")
        if "min" in rule and "max" in rule:
            low, high = _as_float(rule["min"]), _as_float(rule["max"])
            if low is not None and high is not None and low > high:
                errors.append(f"{metric} 的 min 大于 max")
    return errors
