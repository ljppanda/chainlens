"""评测门禁与基线契约测试。"""

from __future__ import annotations

from typing import Any

from app.eval.gate import (
    BASELINE_VERSION,
    build_baseline,
    check_gate,
    format_gate,
    validate_baseline,
)


def _baseline(**overrides: Any) -> dict[str, Any]:
    baseline: dict[str, Any] = {
        "schema_version": BASELINE_VERSION,
        "industry": "lithium",
        "mode": "hybrid",
        "samples": 2,
        "case_ids": ["q01", "q02"],
        "thresholds": {
            "evidence_recall": {"min": 0.9},
            "context_precision": {"min": 0.1},
            "entity_recall": {"min": 0.5},
            "answer_entity_coverage": {"min": 0.9},
            "citation_validity": {"min": 0.9},
            "correctness": {"min": 0.8, "optional": True},
            "latency_p95_ms": {"max": 30000},
        },
    }
    baseline.update(overrides)
    return baseline


def _summary(**overrides: Any) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "mode": "hybrid",
        "samples": 2,
        "evidence_recall": 0.95,
        "context_precision": 0.2,
        "entity_recall": 0.6,
        "answer_entity_coverage": 1.0,
        "citation_validity": 1.0,
        "correctness": 0.85,
        "latency_p95_ms": 20000,
    }
    summary.update(overrides)
    return summary


def _records() -> list[dict[str, Any]]:
    return [{"id": "q01"}, {"id": "q02"}]


def test_gate_passes_when_metrics_meet_baseline() -> None:
    result = check_gate(_summary(), _records(), _baseline())
    assert result["passed"] is True
    assert result["failed"] == []


def test_gate_fails_when_quality_metric_regresses() -> None:
    result = check_gate(_summary(evidence_recall=0.8), _records(), _baseline())
    assert result["passed"] is False
    assert "evidence_recall" in result["failed"]


def test_tolerance_absorbs_small_regression() -> None:
    summary = _summary(evidence_recall=0.88)
    assert check_gate(summary, _records(), _baseline())["passed"] is False
    assert check_gate(summary, _records(), _baseline(), tolerance=0.05)["passed"] is True


def test_gate_fails_when_latency_exceeds_ceiling() -> None:
    result = check_gate(_summary(latency_p95_ms=35000), _records(), _baseline())
    assert result["passed"] is False
    assert "latency_p95_ms" in result["failed"]


def test_tolerance_scales_latency_ceiling() -> None:
    summary = _summary(latency_p95_ms=30500)
    assert check_gate(summary, _records(), _baseline())["passed"] is False
    assert check_gate(summary, _records(), _baseline(), tolerance=0.02)["passed"] is True


def test_optional_metric_missing_is_skipped_by_default() -> None:
    summary = _summary()
    summary.pop("correctness")
    result = check_gate(summary, _records(), _baseline())
    assert result["passed"] is True
    statuses = {check["name"]: check["status"] for check in result["checks"]}
    assert statuses["correctness"] == "skip"


def test_strict_mode_fails_on_missing_optional_metric() -> None:
    summary = _summary()
    summary.pop("correctness")
    result = check_gate(summary, _records(), _baseline(), strict=True)
    assert result["passed"] is False
    assert "correctness" in result["failed"]


def test_gate_detects_case_set_drift() -> None:
    missing = check_gate(_summary(), [{"id": "q01"}], _baseline())
    assert missing["passed"] is False
    assert "case_ids" in missing["failed"]

    extra = check_gate(_summary(), [{"id": "q01"}, {"id": "q02"}, {"id": "q03"}], _baseline())
    assert extra["passed"] is False


def test_gate_detects_mode_and_sample_mismatch() -> None:
    wrong_mode = check_gate(_summary(mode="vector_only"), _records(), _baseline())
    assert "mode" in wrong_mode["failed"]

    fewer = check_gate(_summary(samples=1), _records(), _baseline())
    assert "samples" in fewer["failed"]


def test_format_gate_renders_status_and_failures() -> None:
    text = format_gate(check_gate(_summary(evidence_recall=0.1), _records(), _baseline()))
    assert "未通过" in text
    assert "FAIL" in text
    assert "evidence_recall" in text


def test_build_baseline_applies_margin_and_marks_judge_optional() -> None:
    baseline = build_baseline(
        _summary(),
        _records(),
        industry="lithium",
        margin=0.02,
        latency_margin=0.3,
        source="data/eval/results/lithium/hybrid.json",
        notes="test",
    )
    assert baseline["samples"] == 2
    assert baseline["case_ids"] == ["q01", "q02"]
    assert baseline["thresholds"]["evidence_recall"]["min"] == 0.93
    assert baseline["thresholds"]["correctness"]["min"] == 0.83
    assert baseline["thresholds"]["correctness"]["optional"] is True
    assert baseline["thresholds"]["latency_p95_ms"]["max"] == 26000
    assert baseline["notes"] == "test"


def test_validate_baseline_accepts_consistent_files() -> None:
    golden = [{"id": "q01", "question": "问题一"}, {"id": "q02", "question": "问题二"}]
    assert validate_baseline(_baseline(), golden, "lithium") == []


def test_validate_baseline_reports_contract_errors() -> None:
    golden = [{"id": "q01", "question": "问题一"}, {"id": "q02", "question": "问题二"}]
    broken = _baseline(
        schema_version=0,
        industry="photovoltaic",
        mode="unknown",
        samples=3,
        case_ids=["q01", "q01", "q03"],
        thresholds={
            "evidence_recall": {"min": 1.2, "max": 0.5},
            "citation_validity": {"min": "high"},
            "entity_recall": "0.5",
            "answer_entity_coverage": {},
        },
    )
    errors = validate_baseline(broken, golden, "lithium")
    joined = "\n".join(errors)
    assert "schema_version" in joined
    assert "industry" in joined
    assert "mode" in joined
    assert "重复" in joined
    assert "缺少题目" in joined
    assert "之外" in joined
    assert "samples" in joined
    assert "min 大于 max" in joined
    assert "不是数字" in joined
    assert "至少需要" in joined
    assert "缺少必需指标阈值" in joined


def test_validate_baseline_requires_case_fields() -> None:
    errors = validate_baseline(_baseline(), [{"id": "q01"}, {"id": "q02"}], "lithium")
    assert any("缺少 id / question" in error for error in errors)
