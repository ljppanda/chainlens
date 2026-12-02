"""混合检索：实体链接 → 图多跳子图 → 向量召回 → 图感知重排。"""

from __future__ import annotations

import json
from typing import Any

from ..industry import get_industry_pack
from ..llm import get_llm
from ..metrics import METRICS
from ..observability import get_logger
from ..ontology.loader import get_ontology
from ..store.graph import get_graph_store
from ..store.vector import get_vector_store

logger = get_logger(__name__)

LINK_SYSTEM = """你是实体链接器。从问题中识别出产业链相关的实体名称。
只能使用本体中的实体类型；没有把握时返回空数组。只输出 JSON。"""


def link_entities(question: str, limit: int = 8) -> list[str]:
    store = get_graph_store()
    try:
        names = store.find_entities(question, limit)
    except Exception as exc:  # noqa: BLE001 - 图库故障不应阻断问答
        METRICS.inc("chainlens_retrieval_degraded_total", {"component": "graph_link"})
        logger.warning(
            "图谱实体链接失败，降级为 LLM 抽取",
            extra={"extra_fields": {"error": str(exc)}},
        )
        names = []
    if names:
        return names

    # 图谱里没有直接命中时，用 LLM 抽名称，再做一次图内确认
    try:
        ontology = get_ontology()
        data = get_llm().chat_json(
            LINK_SYSTEM,
            f"""实体类型：{ontology.entity_names}
问题：{question}
输出：{{"entities": [{{"name": "", "type": ""}}]}}""",
        )
        candidates = [str(item.get("name", "")).strip() for item in data.get("entities", [])]
        confirmed = [name for name in candidates if store.find_entities(name, 1)]
        return confirmed[:limit] or candidates[:limit]
    except Exception:
        return []


def graph_context(names: list[str], hops: int = 2, limit: int = 80) -> dict[str, Any]:
    try:
        return get_graph_store().search(names, hops=hops, limit=limit)
    except Exception as exc:  # noqa: BLE001 - 图库故障时降级为纯文档证据
        METRICS.inc("chainlens_retrieval_degraded_total", {"component": "graph_search"})
        logger.warning(
            "图谱检索失败，降级为纯文档证据",
            extra={"extra_fields": {"error": str(exc), "names": names}},
        )
        return {"seeds": [], "nodes": [], "edges": [], "degraded": True}


def _fallback_documents(question: str, top_k: int) -> list[dict[str, Any]]:
    """向量库为空或 embedding 不可用时，从当前行业包语料做关键词召回，保证 demo 可跑。"""
    documents_dir = get_industry_pack().documents_dir
    if not documents_dir.is_dir():
        return []

    terms = [term for term in question.replace("？", " ").replace("，", " ").split() if term]
    items: list[dict[str, Any]] = []
    for path in sorted(documents_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        for index, paragraph in enumerate(text.split("\n\n")):
            paragraph = paragraph.strip()
            if len(paragraph) < 40:
                continue
            hits = sum(1 for term in terms if term in paragraph)
            items.append(
                {
                    "id": f"fallback:{path.name}:{index}",
                    "text": paragraph,
                    "metadata": {"title": path.stem, "source": str(path)},
                    "score": float(hits),
                }
            )
    items.sort(key=lambda item: item["score"], reverse=True)
    return items[:top_k]


def doc_context(question: str, boost_terms: list[str] | None = None, top_k: int = 6) -> list[dict[str, Any]]:
    boost_terms = boost_terms or []
    items: list[dict[str, Any]] = []
    try:
        vector = get_llm().embed_one(question)
        items = get_vector_store().search(vector, top_k=top_k)
    except Exception:
        items = []

    if not items:
        items = _fallback_documents(question, top_k)

    # 图感知重排：命中图谱实体的文档优先级更高
    for item in items:
        hits = sum(1 for term in boost_terms if term and term in item.get("text", ""))
        item["graph_hits"] = hits
    items.sort(key=lambda item: (item.get("graph_hits", 0), item.get("score", 0.0)), reverse=True)
    return items[:top_k]


def hybrid_retrieve(question: str, hops: int = 2, top_k: int = 6) -> dict[str, Any]:
    names = link_entities(question)
    graph = graph_context(names, hops=hops)
    docs = doc_context(question, boost_terms=names, top_k=top_k)
    return {"seed_entities": names, "graph": graph, "docs": docs}


def format_graph_context(graph: dict[str, Any]) -> str:
    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])
    if not nodes:
        return "（图谱未命中相关实体）"
    node_lines = [f"- {node['name']}（{node['type']}）：{node.get('description', '')}" for node in nodes]
    edge_lines = [
        f"- {edge['head']} --{edge['relation']}--> {edge['tail']}"
        f"（置信度 {edge.get('confidence', 0):.2f}；证据：{edge.get('evidence', '')}）"
        for edge in edges
    ]
    return "实体：\n" + "\n".join(node_lines) + "\n\n关系：\n" + "\n".join(edge_lines)


def format_doc_context(docs: list[dict[str, Any]]) -> str:
    if not docs:
        return "（未召回文档）"
    blocks = []
    for index, doc in enumerate(docs, start=1):
        metadata = doc.get("metadata", {})
        title = metadata.get("title", "未知来源")
        blocks.append(f"[S{index}] {title}\n{doc.get('text', '')}")
    return "\n\n".join(blocks)


def as_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
