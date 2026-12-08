"""本体加载与校验。

本体的三个用途（也是本项目的核心差异化）：
1. 编译成 JSON Schema，约束 LLM 只能抽取白名单内的实体/关系；
2. 作为图写入前的 schema 校验（domain / range / 子类闭包）；
3. 作为查询与推理的约束（关系类型白名单、传递关系）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from rdflib import OWL, RDF, RDFS, Graph, URIRef

from ..industry import get_industry_pack


def _local(uri: Any) -> str:
    text = str(uri)
    return text.rsplit("#", 1)[-1].rsplit("/", 1)[-1]


@dataclass(frozen=True)
class EntityType:
    name: str
    label: str
    comment: str


@dataclass
class RelationType:
    name: str
    label: str
    comment: str
    domain: tuple[str, ...] = ()
    range: tuple[str, ...] = ()


@dataclass
class Ontology:
    entity_types: dict[str, EntityType] = field(default_factory=dict)
    relation_types: dict[str, RelationType] = field(default_factory=dict)
    parents: dict[str, set[str]] = field(default_factory=dict)
    version: str = ""

    # ---------- 构建 ----------

    @classmethod
    def load(cls, path: str | Path) -> Ontology:
        graph = Graph()
        graph.parse(str(path), format="turtle")
        ontology = cls()

        for subject in graph.subjects(RDF.type, OWL.Class):
            if not isinstance(subject, URIRef):
                continue
            name = _local(subject)
            if name in {"Thing", "Class", "Ontology"}:
                continue
            ontology.entity_types[name] = EntityType(
                name=name,
                label=ontology._label(graph, subject) or name,
                comment=ontology._comment(graph, subject),
            )

        for child, _, parent in graph.triples((None, RDFS.subClassOf, None)):
            if isinstance(child, URIRef) and isinstance(parent, URIRef):
                ontology.parents.setdefault(_local(child), set()).add(_local(parent))

        for subject in graph.subjects(RDF.type, OWL.ObjectProperty):
            if not isinstance(subject, URIRef):
                continue
            name = _local(subject)
            domain = tuple(_local(o) for o in graph.objects(subject, RDFS.domain) if isinstance(o, URIRef))
            range_ = tuple(_local(o) for o in graph.objects(subject, RDFS.range) if isinstance(o, URIRef))
            ontology.relation_types[name] = RelationType(
                name=name,
                label=ontology._label(graph, subject) or name,
                comment=ontology._comment(graph, subject),
                domain=domain,
                range=range_,
            )

        version = next(iter(graph.objects(None, OWL.versionInfo)), None)
        ontology.version = str(version) if version else ""
        return ontology

    @staticmethod
    def _label(graph: Graph, subject: URIRef) -> str:
        value = graph.value(subject, RDFS.label)
        return str(value).strip() if value else ""

    @staticmethod
    def _comment(graph: Graph, subject: URIRef) -> str:
        value = graph.value(subject, RDFS.comment)
        return str(value).strip() if value else ""

    # ---------- 推理 ----------

    def is_a(self, child: str, parent: str) -> bool:
        """基于 rdfs:subClassOf 传递闭包判断类型归属。"""
        if child == parent:
            return True
        seen: set[str] = set()
        stack = [child]
        while stack:
            current = stack.pop()
            for ancestor in self.parents.get(current, ()):
                if ancestor == parent:
                    return True
                if ancestor not in seen:
                    seen.add(ancestor)
                    stack.append(ancestor)
        return False

    # ---------- 校验 ----------

    def validate_entity(self, entity_type: str) -> bool:
        return entity_type in self.entity_types

    def validate_relation(self, head_type: str, relation: str, tail_type: str) -> bool:
        rel = self.relation_types.get(relation)
        if rel is None:
            return False
        if not self.validate_entity(head_type) or not self.validate_entity(tail_type):
            return False
        if rel.domain and not any(self.is_a(head_type, d) for d in rel.domain):
            return False
        if rel.range and not any(self.is_a(tail_type, r) for r in rel.range):
            return False
        return True

    # ---------- 给 LLM 的约束 ----------

    @property
    def entity_names(self) -> list[str]:
        return sorted(self.entity_types)

    @property
    def relation_names(self) -> list[str]:
        return sorted(self.relation_types)

    def prompt_summary(self) -> str:
        entities = "\n".join(f"- {t.name}（{t.label}）：{t.comment}" for t in self.entity_types.values())
        relations = "\n".join(
            f"- {r.name}（{r.label}）：{r.domain or ('*',)} -> {r.range or ('*',)}；{r.comment}"
            for r in self.relation_types.values()
        )
        return f"实体类型：\n{entities}\n\n关系类型：\n{relations}"

    def extraction_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "entities": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "type": {"type": "string", "enum": self.entity_names},
                            "description": {"type": "string"},
                        },
                        "required": ["name", "type"],
                    },
                },
                "relations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "head": {"type": "string"},
                            "head_type": {"type": "string", "enum": self.entity_names},
                            "relation": {"type": "string", "enum": self.relation_names},
                            "tail": {"type": "string"},
                            "tail_type": {"type": "string", "enum": self.entity_names},
                            "evidence": {"type": "string"},
                            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                        },
                        "required": ["head", "head_type", "relation", "tail", "tail_type"],
                    },
                },
            },
            "required": ["entities", "relations"],
        }


@lru_cache(maxsize=32)
def _load_ontology(path: str) -> Ontology:
    return Ontology.load(Path(path))


def get_ontology(industry: str | None = None) -> Ontology:
    """加载指定行业（默认当前上下文）的本体，按文件路径缓存。"""
    pack = get_industry_pack(industry)
    return _load_ontology(str(pack.ontology_path))


def clear_ontology_cache() -> None:
    _load_ontology.cache_clear()
