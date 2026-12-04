"""LangGraph 多 Agent 编排。

拓扑：
    START → planner ─┬→ graph_scout ─┐
                     └→ doc_scout   ─┴→ analyst → critic ─┬→ writer → END
                                                          └→ planner（证据不足时重规划）

设计要点：
- graph_scout / doc_scout 并行执行，状态用 reducer 合并；
- analyst ↔ critic 构成生成-批判循环，最多 MAX_ROUNDS 轮；
- checkpointer 支持同一 thread_id 的会话恢复（后续可换 Redis saver）。
"""

from __future__ import annotations

import re
import uuid
from functools import lru_cache
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from ..llm import get_llm
from ..ontology.loader import get_ontology
from ..retrieval.hybrid import (
    doc_context,
    format_doc_context,
    format_graph_context,
    graph_context,
    link_entities,
)
from .state import AgentState

MAX_ROUNDS = 2
MAX_EVIDENCE_CHARS = 6000
MAX_CITATION_DOCS = 12

PLANNER_SYSTEM = """你是产业链投研任务的规划器。
给定用户问题，拆解为 2-4 个递进的子问题，围绕：分析对象、传导路径、影响结果、证据缺口。
同时识别问题中涉及的产业链实体，实体类型必须来自给定本体。
如果上一轮评审指出了证据缺口，本轮必须针对缺口生成新的子问题。
只输出 JSON：{"sub_questions": ["..."], "entities": [{"name": "...", "type": "..."}]}"""

ANALYST_SYSTEM = """你是严谨的产业链分析师。
只能依据给定证据作答，禁止引入外部知识或常识补全。
要求：
1. 先给出明确结论，再展开推理；
2. 每个关键事实后用 [S1] 形式标注文档证据编号；
3. 明确区分"图谱关系"与"文档陈述"；
4. 多跳关系要写清传导路径；
5. 证据不足时直接说明缺口，不要编造。
输出 markdown，300-600 字。"""

CRITIC_SYSTEM = """你是严格的事实核查员。
检查分析是否满足：每个关键结论都有证据支撑；没有混淆公司/环节；覆盖了必要的多跳关系；没有无依据推断。
只输出 JSON：{"needs_revision": true/false, "critique": "具体问题", "missing": ["需要补充的证据"]}
证据已足够时 needs_revision 必须为 false。"""

WRITER_SYSTEM = """你是产业链研究报告撰写人。
基于分析草稿、评审意见和证据，输出最终中文报告，结构固定：
## 结论
## 产业链位置
## 关键证据
## 风险与不确定性

每个事实后标注 [S1] 形式的引用，引用编号必须来自给定文档证据，禁止编造。
如果证据不足，在"风险与不确定性"中明确写出。"""

_REPORT_SECTIONS = ("## 结论", "## 产业链位置", "## 关键证据", "## 风险与不确定性")


def _truncate(text: str, limit: int = MAX_EVIDENCE_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + "\n...(证据已截断)"


def _merge_graph_contexts(contexts: list[dict[str, Any]]) -> dict[str, Any]:
    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[tuple[str, str, str], dict[str, Any]] = {}
    for context in contexts:
        for node in context.get("nodes", []):
            nodes[node["name"]] = node
        for edge in context.get("edges", []):
            edges[(edge["head"], edge["relation"], edge["tail"])] = edge
    return {"nodes": list(nodes.values()), "edges": list(edges.values())}


def _evidence_block(state: AgentState) -> str:
    graph_text = format_graph_context(_merge_graph_contexts(state.get("graph_evidence", [])))
    doc_text = format_doc_context(state.get("doc_evidence", [])[-MAX_CITATION_DOCS:])
    return _truncate(f"【图谱证据】\n{graph_text}\n\n【文档证据】\n{doc_text}")


def planner_node(state: AgentState) -> dict[str, Any]:
    llm = get_llm()
    ontology = get_ontology()
    critique = state.get("critique") or ""
    user = f"""【本体实体类型】{ontology.entity_names}
【用户问题】{state["question"]}
【上一轮评审意见】{critique or "无"}
【已有子问题】{state.get("plan", [])}
"""
    data = llm.chat_json(PLANNER_SYSTEM, user)

    sub_questions = [str(item) for item in data.get("sub_questions", []) if str(item).strip()]
    llm_entities = [
        str(item.get("name", "")).strip() for item in data.get("entities", []) if str(item.get("name", "")).strip()
    ]
    # 图谱名称匹配优先，避免 LLM 漏掉问题里明确出现的实体；纯向量消融不做实体链接
    linked_entities = [] if state.get("retrieval_mode") == "vector_only" else link_entities(state["question"])
    entities = list(dict.fromkeys(linked_entities + llm_entities))
    merged = list(dict.fromkeys(state.get("seed_entities", []) + entities))
    return {
        "plan": sub_questions or [state["question"]],
        "seed_entities": merged,
        "rounds": state.get("rounds", 0) + 1,
    }


def graph_scout_node(state: AgentState) -> dict[str, Any]:
    if state.get("retrieval_mode") == "vector_only":
        return {"graph_evidence": [{"nodes": [], "edges": []}]}
    context = graph_context(state.get("seed_entities", []), hops=2, limit=30)
    update: dict[str, Any] = {"graph_evidence": [context]}
    if context.get("degraded"):
        update["degraded"] = ["graph"]
    return update


def doc_scout_node(state: AgentState) -> dict[str, Any]:
    if state.get("retrieval_mode") == "graph_only":
        return {"doc_evidence": []}
    docs = doc_context(state["question"], boost_terms=state.get("seed_entities", []), top_k=6)
    return {"doc_evidence": docs}


def analyst_node(state: AgentState) -> dict[str, Any]:
    llm = get_llm()
    user = f"""【用户问题】{state["question"]}
【子问题】{state.get("plan", [])}
【证据】
{_evidence_block(state)}
"""
    analysis = llm.chat(ANALYST_SYSTEM, user)
    return {"analysis": analysis}


def critic_node(state: AgentState) -> dict[str, Any]:
    llm = get_llm()
    user = f"""【用户问题】{state["question"]}
【分析草稿】
{state.get("analysis", "")}

【证据】
{_evidence_block(state)}
"""
    data = llm.chat_json(CRITIC_SYSTEM, user)
    return {
        "needs_revision": bool(data.get("needs_revision", False)),
        "critique": str(data.get("critique", "")),
        "missing": [str(item) for item in data.get("missing", [])],
    }


def writer_node(state: AgentState) -> dict[str, Any]:
    llm = get_llm()
    user = f"""【用户问题】{state["question"]}
【分析草稿】
{state.get("analysis", "")}

【评审意见】
{state.get("critique", "") or "无"}

【证据】
{_evidence_block(state)}
"""
    # 通过 LangGraph 的 custom stream 逐段推送，前端可以边生成边渲染；
    # 非流式调用（invoke）时 writer 是 no-op，逻辑保持不变。
    writer = get_stream_writer()
    chunks: list[str] = []
    report_tokens = 0

    def _capture(tokens: int) -> None:
        nonlocal report_tokens
        report_tokens = tokens

    try:
        for delta in llm.stream(WRITER_SYSTEM, user, on_usage=_capture):
            chunks.append(delta)
            writer({"type": "token", "node": "writer", "content": delta})
    except Exception:  # noqa: BLE001 - 流式中断时回退为整段生成，保证报告完整
        chunks = []
    report = "".join(chunks).strip()
    if not report:
        report = llm.chat(WRITER_SYSTEM, user)
        report_tokens = 0
    if not any(section in report for section in _REPORT_SECTIONS):
        report = "## 结论\n" + report
    return {"final_report": report, "report_tokens": report_tokens}


def route_after_critic(state: AgentState) -> str:
    if not state.get("use_critic", True):
        return "write"
    if state.get("needs_revision") and state.get("rounds", 0) < MAX_ROUNDS:
        return "revise"
    return "write"


def build_agent():
    builder = StateGraph(AgentState)
    builder.add_node("planner", planner_node)
    builder.add_node("graph_scout", graph_scout_node)
    builder.add_node("doc_scout", doc_scout_node)
    builder.add_node("analyst", analyst_node)
    builder.add_node("critic", critic_node)
    builder.add_node("writer", writer_node)

    builder.add_edge(START, "planner")
    # 并行 fan-out
    builder.add_edge("planner", "graph_scout")
    builder.add_edge("planner", "doc_scout")
    # 两个检索分支都完成后才进入分析
    builder.add_edge("graph_scout", "analyst")
    builder.add_edge("doc_scout", "analyst")
    builder.add_edge("analyst", "critic")
    builder.add_conditional_edges(
        "critic",
        route_after_critic,
        {"revise": "planner", "write": "writer"},
    )
    builder.add_edge("writer", END)

    return builder.compile(checkpointer=MemorySaver())


@lru_cache
def get_agent():
    return build_agent()


def run_agent(
    question: str,
    thread_id: str | None = None,
    *,
    retrieval_mode: str = "hybrid",
    use_critic: bool = True,
) -> dict[str, Any]:
    agent = get_agent()
    thread = thread_id or uuid.uuid4().hex[:12]
    config = {"configurable": {"thread_id": thread}}
    result = agent.invoke(
        {
            "question": question,
            "retrieval_mode": retrieval_mode,
            "use_critic": use_critic,
        },
        config=config,
    )
    result["thread_id"] = thread
    return result


def extract_citations(report: str) -> list[str]:
    return sorted(set(re.findall(r"\[S\d+\]", report)))


def build_citations(report: str, doc_evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把报告中的 [S1] 映射回文档证据，供前端做引用溯源。

    编号口径必须与 Writer 看到的证据一致：doc_evidence 的最后 MAX_CITATION_DOCS 条，
    从 S1 开始编号。越界编号（模型编造）直接丢弃。
    """
    docs = doc_evidence[-MAX_CITATION_DOCS:]
    citations: list[dict[str, Any]] = []
    for raw_label in extract_citations(report):
        label = raw_label.strip("[]")
        try:
            index = int(label[1:]) - 1
        except ValueError:  # pragma: no cover - 正则已保证是数字
            continue
        if not 0 <= index < len(docs):
            continue
        doc = docs[index]
        metadata = doc.get("metadata") or {}
        citations.append(
            {
                "label": label,
                "title": str(metadata.get("title") or "未知来源"),
                "snippet": str(doc.get("text") or "")[:300],
                "score": round(float(doc.get("score") or 0.0), 3),
                "doc_id": str(doc.get("id") or metadata.get("id") or ""),
                "source": str(metadata.get("source") or metadata.get("url") or ""),
            }
        )
    return citations
