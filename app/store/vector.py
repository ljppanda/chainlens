"""向量存储抽象：Chroma（本地开发）与 Milvus（生产演示）。

embedding 统一由外部 API 生成后显式写入，避免不同后端内置模型不一致。
"""

from __future__ import annotations

import json
import logging
import math
from abc import ABC, abstractmethod
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..config import get_settings

logger = logging.getLogger(__name__)


class VectorStore(ABC):
    @abstractmethod
    def add(
        self,
        ids: list[str],
        texts: list[str],
        embeddings: list[list[float]],
        metadatas: list[dict[str, Any]],
    ) -> int: ...

    @abstractmethod
    def delete(self, ids: list[str]) -> int: ...

    @abstractmethod
    def reset(self) -> None: ...

    @abstractmethod
    def search(self, query_embedding: list[float], top_k: int = 6) -> list[dict[str, Any]]: ...

    @abstractmethod
    def count(self) -> int: ...

    @property
    @abstractmethod
    def backend(self) -> str: ...


def _clean_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for key, value in metadata.items():
        if isinstance(value, (str, int, float, bool)):
            cleaned[key] = value
        elif value is not None:
            cleaned[key] = json.dumps(value, ensure_ascii=False)
    return cleaned


class ChromaVectorStore(VectorStore):
    def __init__(self, path: Path, collection: str = "chainlens_chunks") -> None:
        import chromadb

        path.mkdir(parents=True, exist_ok=True)
        self.client = chromadb.PersistentClient(path=str(path))
        self.collection_name = collection
        self.collection = self._ensure_collection()

    def _ensure_collection(self):
        return self.client.get_or_create_collection(
            name=self.collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    @property
    def backend(self) -> str:
        return "chroma"

    def add(self, ids, texts, embeddings, metadatas) -> int:
        if not ids:
            return 0
        self.collection.upsert(
            ids=ids,
            documents=texts,
            embeddings=embeddings,
            metadatas=[_clean_metadata(item) for item in metadatas],
        )
        return len(ids)

    def delete(self, ids: list[str]) -> int:
        if not ids:
            return 0
        self.collection.delete(ids=ids)
        return len(ids)

    def reset(self) -> None:
        """删除并重建集合，供全量重建使用。"""
        try:
            self.client.delete_collection(self.collection_name)
        except Exception:  # noqa: BLE001 - 集合可能已不存在
            pass
        self.collection = self._ensure_collection()

    def search(self, query_embedding, top_k=6) -> list[dict[str, Any]]:
        if self.collection.count() == 0:
            return []
        result = self.collection.query(
            query_embeddings=[query_embedding],
            n_results=min(top_k, self.collection.count()),
            include=["documents", "metadatas", "distances"],
        )
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        ids = (result.get("ids") or [[]])[0]

        items = []
        for index, text in enumerate(documents):
            distance = float(distances[index]) if index < len(distances) else 1.0
            items.append(
                {
                    "id": ids[index] if index < len(ids) else "",
                    "text": text,
                    "metadata": metadatas[index] if index < len(metadatas) else {},
                    "score": round(1.0 - distance, 4),
                }
            )
        return items

    def count(self) -> int:
        return int(self.collection.count())


class MilvusVectorStore(VectorStore):
    def __init__(self, uri: str, collection: str, dimension: int) -> None:
        from pymilvus import MilvusClient

        self.collection = collection
        self.dimension = dimension
        self.client = MilvusClient(uri=uri)
        if not self.client.has_collection(collection):
            self._create_collection()

    def _create_collection(self) -> None:
        self.client.create_collection(
            collection_name=self.collection,
            dimension=self.dimension,
            primary_field_name="id",
            id_type="string",
            max_length=256,
            vector_field_name="vector",
            metric_type="COSINE",
            auto_id=False,
            consistency_level="Strong",
        )

    @property
    def backend(self) -> str:
        return "milvus"

    def add(self, ids, texts, embeddings, metadatas) -> int:
        if not ids:
            return 0
        if len(embeddings[0]) != self.dimension:
            raise ValueError(
                f"Embedding 维度 {len(embeddings[0])} 与 Milvus 集合维度 {self.dimension} 不一致，"
                "请检查 EMBEDDING_DIM 配置。"
            )
        rows = [
            {
                "id": ids[index],
                "vector": embeddings[index],
                "text": texts[index],
                "metadata": json.dumps(_clean_metadata(metadatas[index]), ensure_ascii=False),
            }
            for index in range(len(ids))
        ]
        self.client.upsert(collection_name=self.collection, data=rows)
        # demo 规模下用 flush + Strong consistency 保证写后即查
        self.client.flush(collection_name=self.collection)
        return len(rows)

    def delete(self, ids: list[str]) -> int:
        if not ids:
            return 0
        self.client.delete(collection_name=self.collection, ids=ids)
        self.client.flush(collection_name=self.collection)
        return len(ids)

    def reset(self) -> None:
        """删除并重建集合，供全量重建使用。"""
        try:
            self.client.drop_collection(collection_name=self.collection)
        except Exception:  # noqa: BLE001 - 集合可能已不存在
            pass
        self._create_collection()

    def search(self, query_embedding, top_k=6) -> list[dict[str, Any]]:
        results = self.client.search(
            collection_name=self.collection,
            data=[query_embedding],
            limit=top_k,
            output_fields=["text", "metadata"],
            consistency_level="Strong",
        )
        items = []
        for hit in results[0] if results else []:
            entity = hit.get("entity", {})
            metadata = entity.get("metadata", "{}")
            try:
                metadata = json.loads(metadata)
            except (TypeError, json.JSONDecodeError):
                metadata = {}
            items.append(
                {
                    "id": hit.get("id", ""),
                    "text": entity.get("text", ""),
                    "metadata": metadata,
                    "score": round(float(hit.get("distance", 0.0)), 4),
                }
            )
        return items

    def count(self) -> int:
        try:
            stats = self.client.get_collection_stats(collection_name=self.collection)
            return int(stats.get("row_count", 0))
        except Exception:
            return 0


@lru_cache(maxsize=32)
def _build_vector_store(backend: str, namespace: str) -> VectorStore:
    settings = get_settings()
    collection = settings.vector_collection_for(namespace)
    try:
        if backend == "milvus":
            return MilvusVectorStore(
                settings.milvus_uri,
                collection,
                settings.embedding_dim,
            )
        from ..config import resolve_path

        return ChromaVectorStore(resolve_path(settings.chroma_dir), collection)
    except Exception as exc:  # 依赖缺失或服务不可用时降级，保证本地 demo 可启动
        logger.warning("向量库初始化失败（%s），已降级为内存向量库。", exc)
        return MemoryVectorStore()


def get_vector_store(industry: str | None = None) -> VectorStore:
    """按行业（命名空间）取向量库，切换行业无需重启。"""
    from ..industry import get_industry_pack

    settings = get_settings()
    namespace = settings.namespace_for(get_industry_pack(industry).name)
    return _build_vector_store(settings.vector_backend.lower(), namespace)


def clear_vector_cache() -> None:
    _build_vector_store.cache_clear()


class MemoryVectorStore(VectorStore):
    """进程内向量库，仅用于依赖缺失时的降级与单元测试。"""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    @property
    def backend(self) -> str:
        return "memory"

    def add(self, ids, texts, embeddings, metadatas) -> int:
        for index, item_id in enumerate(ids):
            self._items[item_id] = {
                "id": item_id,
                "text": texts[index],
                "embedding": embeddings[index],
                "metadata": metadatas[index],
            }
        return len(ids)

    def delete(self, ids: list[str]) -> int:
        removed = 0
        for item_id in ids:
            if self._items.pop(item_id, None) is not None:
                removed += 1
        return removed

    def reset(self) -> None:
        self._items.clear()

    def search(self, query_embedding, top_k=6) -> list[dict[str, Any]]:
        def cosine(vector: list[float]) -> float:
            dot = sum(a * b for a, b in zip(vector, query_embedding, strict=False))
            norm_a = math.sqrt(sum(a * a for a in vector))
            norm_b = math.sqrt(sum(b * b for b in query_embedding))
            return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0

        ranked = sorted(
            self._items.values(),
            key=lambda item: cosine(item["embedding"]),
            reverse=True,
        )
        return [
            {
                "id": item["id"],
                "text": item["text"],
                "metadata": item["metadata"],
                "score": round(cosine(item["embedding"]), 4),
            }
            for item in ranked[:top_k]
        ]

    def count(self) -> int:
        return len(self._items)
