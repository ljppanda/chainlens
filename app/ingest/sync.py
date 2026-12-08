"""知识库增量同步与全量重建。

设计取舍：
- 文件以「行业:来源:相对路径」作为稳定 source_key，内容哈希判断是否变化，
  这样文件改名 / 内容更新 / 删除都能被识别；
- 增量模式只对新增和变化的文件调用 LLM，删除文件时同步清理向量与业务库；
- 全量模式清空当前行业图谱与向量后重建，用于消除历史实体 / 关系的残留；
- 同步结果写入 knowledge_jobs，控制台与调度器共用同一份账本。
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import get_settings, resolve_path
from ..industry import IndustryPack, get_industry_pack, use_industry
from ..store import mysql
from ..store.graph import get_graph_store
from ..store.knowledge import finish_job, last_job, running_job, start_job
from ..store.vector import get_vector_store
from .lock import SyncBusy, sync_lock
from .pipeline import ingest_text, load_seed_entities

MODES = ("incremental", "full")


@dataclass(frozen=True)
class SourceFile:
    source_key: str
    path: Path
    text: str
    content_hash: str
    title: str
    source: str
    uri: str


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _legacy_hash(industry: str, source: str, text: str) -> str:
    """旧版 ingest_text 使用的内容标识，用于认领历史文档时不重复入库。"""
    return hashlib.sha1(f"{industry}:{source}:{text}".encode()).hexdigest()[:16]


def _iter_markdown(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(path for path in root.rglob("*.md") if path.is_file() and not path.name.startswith("."))


def _make_source(path: Path, industry: str, kind: str, root: Path) -> SourceFile | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not text:
        return None
    relative = path.relative_to(root).as_posix()
    source_key = f"{industry}:{kind}:{relative}"
    return SourceFile(
        source_key=source_key,
        path=path,
        text=text,
        content_hash=_hash(text),
        title=path.stem,
        source=f"{kind}:{industry}",
        uri=str(path.resolve()),
    )


def watch_root(industry: str, override: str | Path | None = None) -> Path:
    base = resolve_path(str(override)) if override else resolve_path(get_settings().knowledge_watch_dir)
    return base / industry


def scan_sources(
    pack: IndustryPack | None = None,
    watch_dir: str | Path | None = None,
) -> list[SourceFile]:
    """扫描行业包 documents/ 与外部 watch 目录，返回去重后的来源文件。"""
    pack = pack or get_industry_pack()
    sources: dict[str, SourceFile] = {}

    for path in _iter_markdown(pack.documents_dir):
        item = _make_source(path, pack.name, "pack", pack.documents_dir)
        if item:
            sources[item.source_key] = item

    external = watch_root(pack.name, watch_dir)
    for path in _iter_markdown(external):
        item = _make_source(path, pack.name, "inbox", external)
        if item:
            sources[item.source_key] = item

    return sorted(sources.values(), key=lambda item: item.source_key)


def plan_sync(
    sources: list[SourceFile],
    existing: list[dict[str, Any]],
) -> dict[str, list[Any]]:
    """纯函数：对比来源文件与已入库文档，产出新增 / 更新 / 跳过 / 删除计划。"""
    tracked = {str(doc.get("source_key")): doc for doc in existing if doc.get("source_key")}
    source_keys = {item.source_key for item in sources}

    added: list[SourceFile] = []
    updated: list[tuple[SourceFile, dict[str, Any]]] = []
    unchanged: list[tuple[SourceFile, dict[str, Any]]] = []
    for item in sources:
        doc = tracked.get(item.source_key)
        if doc is None:
            added.append(item)
        elif str(doc.get("content_hash") or "") != item.content_hash:
            updated.append((item, doc))
        else:
            unchanged.append((item, doc))

    removed = [doc for key, doc in tracked.items() if key not in source_keys]
    untracked = [doc for doc in existing if not doc.get("source_key")]
    return {
        "added": added,
        "updated": updated,
        "unchanged": unchanged,
        "removed": removed,
        "untracked": untracked,
    }


def _adopt_legacy(sources: list[SourceFile], existing: list[dict[str, Any]], industry: str) -> None:
    """按 uri 认领历史文档；内容未变时同步升级哈希，避免首次同步重复调用 LLM。"""
    tracked = {str(doc.get("source_key")) for doc in existing if doc.get("source_key")}
    legacy = {str(doc.get("uri") or ""): doc for doc in existing if not doc.get("source_key")}
    for item in sources:
        if item.source_key in tracked:
            continue
        doc = legacy.get(item.uri)
        if doc is None:
            continue
        unchanged = str(doc.get("content_hash") or "") == _legacy_hash(
            industry, str(doc.get("source") or ""), item.text
        )
        mysql.adopt_document_source(
            item.source_key,
            industry,
            item.uri,
            content_hash=item.content_hash if unchanged else "",
        )
        doc["source_key"] = item.source_key
        if unchanged:
            doc["content_hash"] = item.content_hash


def _vector_ids(doc: dict[str, Any]) -> list[str]:
    return [f"{doc.get('external_id')}:{index}" for index in range(int(doc.get("chunks") or 0))]


def _drop_document(doc: dict[str, Any], industry: str) -> None:
    """删除文档的向量、分块与业务记录。"""
    vector_ids = _vector_ids(doc)
    if vector_ids:
        get_vector_store().delete(vector_ids)
    mysql.delete_document_by_source(str(doc.get("source_key") or ""), industry)


def _drop_stale_vectors(doc: dict[str, Any], new_external_id: str) -> None:
    """内容变更后文档 ID 会变，删除旧 ID 下的向量，避免重复召回。"""
    if str(doc.get("external_id") or "") == new_external_id:
        return
    vector_ids = _vector_ids(doc)
    if vector_ids:
        get_vector_store().delete(vector_ids)


def _ingest(item: SourceFile) -> dict[str, Any]:
    return ingest_text(
        item.text,
        source=item.source,
        title=item.title,
        uri=item.uri,
        source_key=item.source_key,
    )


def _counts(items: list[SourceFile]) -> dict[str, int]:
    return {
        "documents_added": len(items),
        "documents_updated": 0,
        "documents_skipped": 0,
        "documents_removed": 0,
        "documents_failed": 0,
        "chunks_added": 0,
        "entities_added": 0,
        "relations_added": 0,
    }


def sync_industry(
    *,
    mode: str = "incremental",
    trigger: str = "manual",
    created_by: int | None = None,
    dry_run: bool = False,
    sources: list[SourceFile] | None = None,
    watch_dir: str | Path | None = None,
    force: bool = False,
    industry: str | None = None,
) -> dict[str, Any]:
    """在指定行业（默认当前上下文）内执行一次知识同步。"""
    with use_industry(industry):
        return _sync_current_industry(
            mode=mode,
            trigger=trigger,
            created_by=created_by,
            dry_run=dry_run,
            sources=sources,
            watch_dir=watch_dir,
            force=force,
        )


def _sync_current_industry(
    *,
    mode: str = "incremental",
    trigger: str = "manual",
    created_by: int | None = None,
    dry_run: bool = False,
    sources: list[SourceFile] | None = None,
    watch_dir: str | Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """执行一次知识同步，返回任务账本记录；dry_run 只返回计划。"""
    if mode not in MODES:
        raise ValueError(f"未知同步模式：{mode}")
    pack = get_industry_pack()
    industry = pack.name
    sources = sources if sources is not None else scan_sources(pack, watch_dir)

    if dry_run:
        existing = mysql.list_documents(industry)
        _adopt_legacy(sources, existing, industry)
        plan = plan_sync(sources, existing)
        return {
            "dry_run": True,
            "industry": industry,
            "mode": mode,
            "planned": {
                "added": len(plan["added"]),
                "updated": len(plan["updated"]),
                "skipped": len(plan["unchanged"]),
                "removed": len(plan["removed"]),
                "untracked": len(plan["untracked"]),
                "sources": [item.source_key for item in plan["added"] + [pair[0] for pair in plan["updated"]]],
            },
        }

    if not force and running_job(industry):
        raise SyncBusy("已有同步任务在运行，请稍后再试")

    with sync_lock(industry):
        if not force and running_job(industry):
            raise SyncBusy("已有同步任务在运行，请稍后再试")

        existing = mysql.list_documents(industry)
        _adopt_legacy(sources, existing, industry)
        plan = plan_sync(sources, existing)

        job = start_job(
            industry=industry,
            mode=mode,
            trigger=trigger,
            created_by=created_by,
            detail={
                "planned": {
                    "added": len(plan["added"]),
                    "updated": len(plan["updated"]),
                    "skipped": len(plan["unchanged"]),
                    "removed": len(plan["removed"]),
                },
                "watch_dir": str(watch_root(industry, watch_dir)),
            },
        )
        started = time.perf_counter()
        errors: list[dict[str, str]] = []
        counts = _counts([])
        status = "success"
        message = ""

        try:
            if mode == "full":
                counts["documents_added"] = 0
                cleared_nodes = get_graph_store().clear()
                get_vector_store().reset()
                removed_docs = mysql.delete_industry_documents(industry)
                seeded = load_seed_entities()
                counts["documents_removed"] = removed_docs
                counts["entities_added"] = int(seeded.get("entities_added") or 0)
                counts["relations_added"] = int(seeded.get("relations_added") or 0)
                for item in sources:
                    try:
                        result = _ingest(item)
                    except Exception as exc:  # noqa: BLE001 - 单篇失败不阻塞整体重建
                        counts["documents_failed"] += 1
                        errors.append({"source": item.source_key, "error": str(exc)[:300]})
                        continue
                    counts["documents_added"] += 1
                    counts["chunks_added"] += int(result.get("chunks") or 0)
                    counts["entities_added"] += int(result.get("entities") or 0)
                    counts["relations_added"] += int(result.get("relations") or 0)
                message = f"全量重建：清理 {cleared_nodes} 个节点，重建 {counts['documents_added']} 篇文档"
            else:
                counts["documents_skipped"] = len(plan["unchanged"])
                for doc in plan["removed"]:
                    try:
                        _drop_document(doc, industry)
                        counts["documents_removed"] += 1
                    except Exception as exc:  # noqa: BLE001
                        counts["documents_failed"] += 1
                        errors.append({"source": str(doc.get("source_key") or ""), "error": str(exc)[:300]})

                for item, doc in plan["updated"]:
                    try:
                        result = _ingest(item)
                        _drop_stale_vectors(doc, str(result.get("doc_id") or ""))
                    except Exception as exc:  # noqa: BLE001
                        counts["documents_failed"] += 1
                        errors.append({"source": item.source_key, "error": str(exc)[:300]})
                        continue
                    counts["documents_updated"] += 1
                    counts["chunks_added"] += int(result.get("chunks") or 0)
                    counts["entities_added"] += int(result.get("entities") or 0)
                    counts["relations_added"] += int(result.get("relations") or 0)

                for item in plan["added"]:
                    try:
                        result = _ingest(item)
                    except Exception as exc:  # noqa: BLE001
                        counts["documents_failed"] += 1
                        errors.append({"source": item.source_key, "error": str(exc)[:300]})
                        continue
                    counts["documents_added"] += 1
                    counts["chunks_added"] += int(result.get("chunks") or 0)
                    counts["entities_added"] += int(result.get("entities") or 0)
                    counts["relations_added"] += int(result.get("relations") or 0)

                message = (
                    f"增量同步：新增 {counts['documents_added']}，更新 {counts['documents_updated']}，"
                    f"跳过 {counts['documents_skipped']}，删除 {counts['documents_removed']}"
                )
        except Exception as exc:  # noqa: BLE001 - 同步失败要落账本后再抛出
            status = "failed"
            message = str(exc)[:500]
            errors.append({"source": "sync", "error": str(exc)[:300]})
            finish_job(
                job["id"],
                status=status,
                message=message,
                detail={"errors": errors},
                duration_ms=int((time.perf_counter() - started) * 1000),
                **counts,
            )
            raise

        if counts["documents_failed"]:
            status = "partial"
            message = f"{message}；失败 {counts['documents_failed']} 篇"

        return finish_job(
            job["id"],
            status=status,
            message=message,
            detail={"errors": errors},
            duration_ms=int((time.perf_counter() - started) * 1000),
            **counts,
        )


def knowledge_status(industry: str | None = None) -> dict[str, Any]:
    """控制台概览：文档、图谱、向量与最近一次同步。"""
    with use_industry(industry):
        return _knowledge_status()


def _knowledge_status() -> dict[str, Any]:
    pack = get_industry_pack()
    industry = pack.name
    settings = get_settings()
    documents = mysql.document_stats(industry)
    try:
        graph = get_graph_store().stats()
    except Exception as exc:  # noqa: BLE001 - 状态查询不应因外部依赖失败而中断
        graph = {"nodes": 0, "edges": 0, "error": str(exc)[:200]}
    try:
        vector_store = get_vector_store()
        vectors = vector_store.count()
        vector_backend = vector_store.backend
    except Exception as exc:  # noqa: BLE001
        vectors = 0
        vector_backend = ""
        graph.setdefault("vector_error", str(exc)[:200])
    sources = scan_sources(pack)
    return {
        "industry": industry,
        "documents": documents["documents"],
        "chunks": documents["chunks"],
        "sources": len(sources),
        "vectors": vectors,
        "vector_backend": vector_backend,
        "graph": graph,
        "watch_dir": str(watch_root(industry)),
        "schedule": {
            "interval_seconds": settings.knowledge_refresh_interval_seconds,
            "full_rebuild_hours": settings.knowledge_full_rebuild_hours,
        },
        "last_job": last_job(industry),
        "running_job": running_job(industry),
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }
