"""评测指标函数的单元测试：不依赖 LLM 与外部服务。"""

from __future__ import annotations

from scripts.evaluate import (
    answer_entity_coverage,
    citation_validity,
    context_precision,
    entity_recall,
    evidence_recall,
    normalize,
    percentile,
)

DOCS = [
    {
        "text": "赣锋锂业和天齐锂业是锂盐环节的代表企业。赣锋锂业总部位于江西。",
        "metadata": {"title": "lithium"},
    },
    {"text": "光伏产业链上游为硅料与硅片。", "metadata": {"title": "distractor"}},
]


def test_normalize_removes_punctuation_and_spaces() -> None:
    assert normalize("2024 年，碳酸锂价格下跌。") == "2024年碳酸锂价格下跌"


def test_evidence_recall_matches_paraphrase() -> None:
    recall, matched = evidence_recall(["赣锋锂业和天齐锂业是锂盐环节的代表企业。"], DOCS)
    assert recall == 1.0
    assert matched

    recall, _ = evidence_recall(["完全不相关的一句话"], DOCS)
    assert recall == 0.0


def test_context_precision_counts_relevant_docs() -> None:
    score = context_precision(["赣锋锂业和天齐锂业是锂盐环节的代表企业。"], DOCS)
    assert score == 0.5


def test_entity_recall_and_answer_coverage() -> None:
    assert entity_recall(["赣锋锂业", "锂盐加工"], ["赣锋锂业", "碳酸锂"]) == 0.5
    assert answer_entity_coverage(["赣锋锂业", "锂盐加工"], "赣锋锂业处于锂盐加工环节") == 1.0
    assert answer_entity_coverage(["宁德时代"], "赣锋锂业") == 0.0


def test_citation_validity() -> None:
    assert citation_validity("结论见 [S1] 与 [S2]", 2) == 1.0
    assert citation_validity("结论见 [S3]", 2) == 0.0
    assert citation_validity("没有引用", 2) == 0.0


def test_percentile() -> None:
    values = [10, 20, 30, 40, 50]
    assert percentile(values, 0.0) == 10
    assert percentile(values, 0.95) >= 40
    assert percentile([], 0.95) == 0.0
