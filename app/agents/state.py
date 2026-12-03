"""Agent 共享状态。证据列表使用 reducer 追加，支持并行检索分支合并。"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class AgentState(TypedDict, total=False):
    question: str
    retrieval_mode: str  # hybrid | vector_only | graph_only，用于消融实验
    use_critic: bool
    plan: list[str]
    seed_entities: list[str]
    graph_evidence: Annotated[list[dict[str, Any]], operator.add]
    doc_evidence: Annotated[list[dict[str, Any]], operator.add]
    analysis: str
    critique: str
    missing: list[str]
    needs_revision: bool
    rounds: int
    final_report: str
    report_tokens: int
    degraded: Annotated[list[str], operator.add]
