"""图存储抽象：NetworkX（本地零依赖）与 Neo4j（生产）两套实现。

统一接口便于本地开发与线上部署切换，也方便做"图检索 vs 纯向量"的消融实验。
"""

from __future__ import annotations

import pickle
import re
from abc import ABC, abstractmethod
from functools import lru_cache
from pathlib import Path
from typing import Any

import networkx as nx

from ..config import BASE_DIR, get_settings

_REL_TYPE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class GraphStore(ABC):
    @abstractmethod
    def upsert(self, entities: list[dict], relations: list[dict]) -> dict[str, int]: ...

    @abstractmethod
    def find_entities(self, text: str, limit: int = 8) -> list[str]: ...

    @abstractmethod
    def search(self, names: list[str], hops: int = 2, limit: int = 80) -> dict[str, Any]: ...

    @abstractmethod
    def clear(self) -> int: ...

    @abstractmethod
    def stats(self) -> dict[str, Any]: ...


class NetworkXGraphStore(GraphStore):
    def __init__(self, path: Path | None = None, industry: str = "") -> None:
        self.path = path
        self.industry = industry
        self.graph = nx.MultiDiGraph()
        if path and path.exists():
            try:
                with path.open("rb") as handle:
                    loaded = pickle.load(handle)
                if isinstance(loaded, nx.MultiDiGraph):
                    self.graph = loaded
            except Exception:
                self.graph = nx.MultiDiGraph()

    def _in_industry(self, name: str) -> bool:
        """未打标的旧数据归入当前行业，避免升级后图谱突然变空。"""
        if not self.industry:
            return True
        return self.graph.nodes[name].get("industry", self.industry) == self.industry

    def _persist(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("wb") as handle:
            pickle.dump(self.graph, handle)

    def upsert(self, entities: list[dict], relations: list[dict]) -> dict[str, int]:
        added_nodes = 0
        for entity in entities:
            name = entity["name"]
            if self.graph.has_node(name):
                if not self._in_industry(name):
                    continue
                node = self.graph.nodes[name]
                node["description"] = entity.get("description") or node.get("description", "")
                node.setdefault("industry", self.industry)
                continue
            self.graph.add_node(
                name,
                type=entity.get("type", "Unknown"),
                description=entity.get("description", ""),
                industry=self.industry,
            )
            added_nodes += 1

        added_edges = 0
        for relation in relations:
            head, tail, rel = relation["head"], relation["tail"], relation["relation"]
            if not (self.graph.has_node(head) and self.graph.has_node(tail)):
                continue
            if not (self._in_industry(head) and self._in_industry(tail)):
                continue
            if not _REL_TYPE.match(rel):
                continue
            if self.graph.has_edge(head, tail, key=rel):
                continue
            self.graph.add_edge(
                head,
                tail,
                key=rel,
                relation=rel,
                evidence=relation.get("evidence", ""),
                confidence=float(relation.get("confidence", 0.0)),
                industry=self.industry,
            )
            added_edges += 1

        if added_nodes or added_edges:
            self._persist()
        return {"entities_added": added_nodes, "relations_added": added_edges}

    def find_entities(self, text: str, limit: int = 8) -> list[str]:
        hits = [name for name in self.graph.nodes if name in text and self._in_industry(name)]
        hits.sort(key=len, reverse=True)
        return hits[:limit]

    def search(self, names: list[str], hops: int = 2, limit: int = 80) -> dict[str, Any]:
        seeds = [name for name in names if self.graph.has_node(name) and self._in_industry(name)]
        if not seeds:
            return {"seeds": [], "nodes": [], "edges": []}

        order: list[str] = list(dict.fromkeys(seeds))
        visited: set[str] = set(order)
        frontier: list[str] = list(order)
        for _ in range(max(1, hops)):
            if len(order) >= limit:
                break
            next_frontier: list[str] = []
            for node in frontier:
                for neighbor in list(self.graph.successors(node)) + list(self.graph.predecessors(node)):
                    if neighbor in visited or not self._in_industry(neighbor):
                        continue
                    visited.add(neighbor)
                    order.append(neighbor)
                    next_frontier.append(neighbor)
            frontier = next_frontier

        nodes = order[:limit]
        node_set = set(nodes)
        edges = []
        for head, tail, key, data in self.graph.edges(keys=True, data=True):
            if head in node_set and tail in node_set:
                edges.append(
                    {
                        "head": head,
                        "tail": tail,
                        "relation": data.get("relation", key),
                        "evidence": data.get("evidence", ""),
                        "confidence": data.get("confidence", 0.0),
                    }
                )

        return {
            "seeds": seeds,
            "nodes": [
                {
                    "name": name,
                    "type": self.graph.nodes[name].get("type", "Unknown"),
                    "description": self.graph.nodes[name].get("description", ""),
                }
                for name in nodes
            ],
            "edges": edges,
        }

    def stats(self) -> dict[str, Any]:
        types: dict[str, int] = {}
        nodes = 0
        for name, data in self.graph.nodes(data=True):
            if not self._in_industry(name):
                continue
            nodes += 1
            key = data.get("type", "Unknown")
            types[key] = types.get(key, 0) + 1
        edges = sum(1 for head, tail in self.graph.edges() if self._in_industry(head) and self._in_industry(tail))
        return {
            "backend": "networkx",
            "industry": self.industry,
            "nodes": nodes,
            "edges": edges,
            "types": types,
        }

    def clear(self) -> int:
        """清空当前行业节点；无 industry 标记的旧节点一并清理。"""
        targets = [name for name in self.graph.nodes if self._in_industry(name)]
        if targets:
            self.graph.remove_nodes_from(targets)
            self._persist()
        return len(targets)


class Neo4jGraphStore(GraphStore):
    def __init__(self, uri: str, user: str, password: str, industry: str = "") -> None:
        from neo4j import GraphDatabase

        self.industry = industry
        self.driver = GraphDatabase.driver(uri, auth=(user, password))

    def upsert(self, entities: list[dict], relations: list[dict]) -> dict[str, int]:
        added_nodes = 0
        added_edges = 0
        with self.driver.session() as session:
            result = session.run(
                """
                UNWIND $rows AS row
                MERGE (n:Entity {name: row.name, industry: $industry})
                ON CREATE SET n.type = row.type,
                              n.description = coalesce(row.description, '')
                ON MATCH SET n.description =
                    CASE WHEN row.description IS NULL OR row.description = ''
                         THEN n.description ELSE row.description END
                """,
                rows=entities,
                industry=self.industry,
            )
            added_nodes = result.consume().counters.nodes_created

            for relation in relations:
                rel = relation["relation"]
                if not _REL_TYPE.match(rel):
                    continue
                result = session.run(
                    f"""
                    MATCH (a:Entity {{name: $head, industry: $industry}})
                    MATCH (b:Entity {{name: $tail, industry: $industry}})
                    MERGE (a)-[r:`{rel}`]->(b)
                    SET r.evidence = $evidence,
                        r.confidence = $confidence,
                        r.industry = $industry
                    """,
                    head=relation["head"],
                    tail=relation["tail"],
                    evidence=relation.get("evidence", ""),
                    confidence=float(relation.get("confidence", 0.0)),
                    industry=self.industry,
                )
                added_edges += result.consume().counters.relationships_created

        return {"entities_added": added_nodes, "relations_added": added_edges}

    def find_entities(self, text: str, limit: int = 8) -> list[str]:
        with self.driver.session() as session:
            rows = session.run(
                """
                MATCH (n:Entity {industry: $industry})
                WHERE $text CONTAINS n.name
                RETURN n.name AS name
                ORDER BY size(n.name) DESC
                LIMIT $limit
                """,
                text=text,
                limit=limit,
                industry=self.industry,
            )
            return [row["name"] for row in rows]

    def search(self, names: list[str], hops: int = 2, limit: int = 80) -> dict[str, Any]:
        seeds = list(names)
        if not seeds:
            return {"seeds": [], "nodes": [], "edges": []}

        with self.driver.session() as session:
            path_rows = session.run(
                f"""
                MATCH p = (s:Entity {{industry: $industry}})-[*1..{max(1, hops)}]-
                          (t:Entity {{industry: $industry}})
                WHERE s.name IN $names
                RETURN p
                LIMIT $limit
                """,
                names=seeds,
                industry=self.industry,
                limit=limit,
            )
            paths = [row["p"] for row in path_rows]

            seed_rows = session.run(
                "MATCH (n:Entity {industry: $industry}) WHERE n.name IN $names RETURN n",
                names=seeds,
                industry=self.industry,
            )
            seed_nodes = [row["n"] for row in seed_rows]

        nodes: dict[str, dict[str, Any]] = {}
        edges: dict[tuple[str, str, str], dict[str, Any]] = {}

        for node in seed_nodes:
            nodes[node.get("name")] = {
                "name": node.get("name"),
                "type": node.get("type", "Unknown"),
                "description": node.get("description", ""),
            }

        for path in paths:
            for node in path.nodes:
                nodes[node.get("name")] = {
                    "name": node.get("name"),
                    "type": node.get("type", "Unknown"),
                    "description": node.get("description", ""),
                }
            for relationship in path.relationships:
                start = relationship.start_node.get("name")
                end = relationship.end_node.get("name")
                key = (start, end, relationship.type)
                edges[key] = {
                    "head": start,
                    "tail": end,
                    "relation": relationship.type,
                    "evidence": relationship.get("evidence", ""),
                    "confidence": relationship.get("confidence", 0.0),
                }

        return {
            "seeds": [name for name in seeds if name in nodes],
            "nodes": list(nodes.values()),
            "edges": list(edges.values()),
        }

    def stats(self) -> dict[str, Any]:
        with self.driver.session() as session:
            nodes = session.run(
                "MATCH (n:Entity {industry: $industry}) RETURN count(n) AS c",
                industry=self.industry,
            ).single()["c"]
            edges = session.run(
                """
                MATCH (:Entity {industry: $industry})-[r]->(:Entity {industry: $industry})
                RETURN count(r) AS c
                """,
                industry=self.industry,
            ).single()["c"]
            type_rows = session.run(
                "MATCH (n:Entity {industry: $industry}) RETURN n.type AS type, count(*) AS c",
                industry=self.industry,
            )
            types = {(row["type"] or "Unknown"): row["c"] for row in type_rows}
        return {"backend": "neo4j", "industry": self.industry, "nodes": nodes, "edges": edges, "types": types}

    def clear(self) -> int:
        """清空当前行业的所有实体与关系，返回删除的节点数。"""
        with self.driver.session() as session:
            count = session.run(
                "MATCH (n:Entity {industry: $industry}) RETURN count(n) AS c",
                industry=self.industry,
            ).single()["c"]
            if count:
                session.run(
                    "MATCH (n:Entity {industry: $industry}) DETACH DELETE n",
                    industry=self.industry,
                )
            return int(count or 0)


@lru_cache(maxsize=32)
def _build_graph_store(backend: str, namespace: str) -> GraphStore:
    settings = get_settings()
    if backend == "neo4j":
        return Neo4jGraphStore(
            settings.neo4j_uri,
            settings.neo4j_user,
            settings.neo4j_password,
            namespace,
        )
    return NetworkXGraphStore(BASE_DIR / ".data" / f"graph_{namespace}.pkl", namespace)


def get_graph_store(industry: str | None = None) -> GraphStore:
    """按行业（命名空间）取图存储，切换行业无需重启。"""
    from ..industry import get_industry_pack

    settings = get_settings()
    namespace = settings.namespace_for(get_industry_pack(industry).name)
    return _build_graph_store(settings.graph_backend.lower(), namespace)


def clear_graph_cache() -> None:
    _build_graph_store.cache_clear()
