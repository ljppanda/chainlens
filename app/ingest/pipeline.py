"""知识构建流水线：文本 → 本体约束抽取 → 校验 → 入图 + 入向量库 + 落业务库。"""

from __future__ import annotations

import hashlib
import json

from ..config import get_settings
from ..industry import get_industry_pack
from ..llm import get_llm
from ..ontology.loader import Ontology, get_ontology
from ..store import mysql
from ..store.graph import get_graph_store
from ..store.vector import get_vector_store

EXTRACTION_SYSTEM = """你是{label}产业链的知识抽取引擎。
你必须严格使用给定本体中的实体类型和关系类型，不允许创造新类型。
只抽取文本中明确出现或可直接支持的事实；每条关系必须给出原文证据句。
无法确定时宁可不抽取。只输出 JSON，不要输出任何解释。"""


def chunk_text(text: str, size: int = 400, overlap: int = 80) -> list[str]:
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        chunks.append(text[start:end])
        if end == len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def extract(text: str, ontology: Ontology) -> dict:
    llm = get_llm()
    pack = get_industry_pack()
    user = f"""【本体】
{ontology.prompt_summary()}

【输出 JSON Schema】
{json.dumps(ontology.extraction_schema(), ensure_ascii=False, indent=2)}

【待抽取文本】
{text[:6000]}
"""
    return llm.chat_json(EXTRACTION_SYSTEM.format(label=pack.label), user)


def validate_extraction(data: dict, ontology: Ontology) -> tuple[list[dict], list[dict], dict[str, int]]:
    """过滤本体不允许的实体与关系，并统计丢弃原因。"""
    stats = {"entities_dropped": 0, "relations_dropped": 0, "unsupported_evidence": 0}

    entities: dict[str, dict] = {}
    for item in data.get("entities", []):
        name = str(item.get("name", "")).strip()
        entity_type = str(item.get("type", "")).strip()
        if not name or not ontology.validate_entity(entity_type):
            stats["entities_dropped"] += 1
            continue
        entities.setdefault(
            name,
            {"name": name, "type": entity_type, "description": str(item.get("description", ""))},
        )

    relations: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in data.get("relations", []):
        head = str(item.get("head", "")).strip()
        tail = str(item.get("tail", "")).strip()
        head_type = str(item.get("head_type", "")).strip()
        tail_type = str(item.get("tail_type", "")).strip()
        relation = str(item.get("relation", "")).strip()

        if not head or not tail or head == tail:
            stats["relations_dropped"] += 1
            continue
        if not ontology.validate_relation(head_type, relation, tail_type):
            stats["relations_dropped"] += 1
            continue

        # 关系两端的实体必须在本体允许的类型内；必要时补进实体集合
        entities.setdefault(
            head,
            {"name": head, "type": head_type, "description": ""},
        )
        entities.setdefault(
            tail,
            {"name": tail, "type": tail_type, "description": ""},
        )

        key = (head, relation, tail)
        if key in seen:
            continue
        seen.add(key)

        evidence = str(item.get("evidence", "")).strip()
        if not evidence:
            stats["unsupported_evidence"] += 1

        try:
            confidence = float(item.get("confidence", 0.6))
        except (TypeError, ValueError):
            confidence = 0.6

        relations.append(
            {
                "head": head,
                "head_type": head_type,
                "relation": relation,
                "tail": tail,
                "tail_type": tail_type,
                "evidence": evidence,
                "confidence": max(0.0, min(1.0, confidence)),
            }
        )

    return list(entities.values()), relations, stats


def ingest_text(
    text: str,
    source: str = "manual",
    title: str = "",
    uri: str = "",
    *,
    source_key: str = "",
) -> dict:
    settings = get_settings()
    pack = get_industry_pack()
    ontology = get_ontology()
    llm = get_llm()

    doc_id = hashlib.sha1(f"{pack.name}:{source}:{text}".encode()).hexdigest()[:16]
    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

    raw = extract(text, ontology)
    entities, relations, stats = validate_extraction(raw, ontology)

    graph_result = get_graph_store().upsert(entities, relations)

    chunks = chunk_text(text)
    if chunks:
        embeddings = llm.embed(chunks)
        metadatas = [
            {
                "doc_id": doc_id,
                "title": title or source,
                "source": source,
                "uri": uri,
                "industry": pack.name,
                "chunk_index": index,
            }
            for index in range(len(chunks))
        ]
        get_vector_store().add(
            [f"{doc_id}:{index}" for index in range(len(chunks))],
            chunks,
            embeddings,
            metadatas,
        )
        try:
            mysql.save_document(
                doc_id,
                title or source,
                source,
                uri,
                content_hash,
                chunks,
                industry=pack.name,
                source_key=source_key,
            )
        except Exception:
            # 业务库不可用时不阻塞知识入库
            pass

    return {
        "doc_id": doc_id,
        "industry": pack.name,
        "title": title or source,
        "chunks": len(chunks),
        "entities": len(entities),
        "relations": len(relations),
        "graph": graph_result,
        "filtered": stats,
        "vector_backend": get_vector_store().backend,
        "graph_backend": settings.graph_backend,
        "ontology_version": ontology.version,
    }


def load_seed_entities() -> dict:
    """载入当前行业包的种子实体与关系。"""
    pack = get_industry_pack()
    if not pack.has_seed:
        return {"entities_added": 0, "relations_added": 0}
    data = json.loads(pack.seed_path.read_text(encoding="utf-8"))
    return get_graph_store().upsert(data.get("entities", []), data.get("relations", []))


def bootstrap() -> dict:
    """启动时初始化：建表 + 若图谱为空则载入种子数据。"""
    try:
        mysql.init_db()
        database = "ok"
    except Exception as exc:  # pragma: no cover - 依赖外部服务
        database = f"unavailable: {exc}"

    graph = get_graph_store()
    stats = graph.stats()
    seeded = {"entities_added": 0, "relations_added": 0}
    if stats.get("nodes", 0) == 0:
        seeded = load_seed_entities()

    return {
        "database": database,
        "graph": graph.stats(),
        "seeded": seeded,
        "vector": get_vector_store().backend,
    }
