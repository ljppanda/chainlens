"""知识库同步：变更计划、文档 upsert、增量任务账本与权限。"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.ingest import sync as sync_module
from app.ingest.sync import SourceFile, plan_sync
from app.store import mysql
from app.store.vector import MemoryVectorStore


def _source(key: str, text: str, path: str = "a.md") -> SourceFile:
    return SourceFile(
        source_key=key,
        path=Path(path),
        text=text,
        content_hash=sync_module._hash(text),
        title=Path(path).stem,
        source="pack:test",
        uri=f"/tmp/{key}",
    )


def _doc(key: str, content_hash: str, chunks: int = 1) -> dict:
    return {
        "id": 1,
        "external_id": "abc",
        "source_key": key,
        "title": "a",
        "source": "pack:test",
        "uri": f"/tmp/{key}",
        "content_hash": content_hash,
        "chunks": chunks,
    }


def test_plan_sync_detects_added_updated_skipped_removed() -> None:
    keep = _source("test:pack:keep.md", "same")
    changed = _source("test:pack:changed.md", "new text")
    added = _source("test:pack:added.md", "fresh")
    existing = [
        _doc(keep.source_key, keep.content_hash),
        _doc(changed.source_key, "old-hash"),
        _doc("test:pack:removed.md", "old-hash"),
        {**_doc("", "legacy"), "source_key": ""},
    ]

    plan = plan_sync([keep, changed, added], existing)
    assert [item.source_key for item in plan["added"]] == [added.source_key]
    assert [(item.source_key, doc["source_key"]) for item, doc in plan["updated"]] == [
        (changed.source_key, changed.source_key)
    ]
    assert [item.source_key for item, _ in plan["unchanged"]] == [keep.source_key]
    assert [doc["source_key"] for doc in plan["removed"]] == ["test:pack:removed.md"]
    assert len(plan["untracked"]) == 1


def test_save_document_upserts_by_source_key() -> None:
    industry = f"test-{uuid4().hex[:8]}"
    key = f"{industry}:pack:a.md"
    mysql.save_document("old-id", "旧标题", "pack:test", "/tmp/a.md", "hash-1", ["one", "two"], industry, key)
    items = mysql.list_documents(industry)
    assert len(items) == 1
    assert items[0]["chunks"] == 2
    assert mysql.document_stats(industry) == {"documents": 1, "chunks": 2}

    mysql.save_document("new-id", "新标题", "pack:test", "/tmp/a.md", "hash-2", ["one", "two", "three"], industry, key)
    items = mysql.list_documents(industry)
    assert len(items) == 1
    assert items[0]["external_id"] == "new-id"
    assert items[0]["title"] == "新标题"
    assert items[0]["chunks"] == 3

    deleted = mysql.delete_document_by_source(key, industry)
    assert deleted and deleted["external_id"] == "new-id"
    assert mysql.document_stats(industry) == {"documents": 0, "chunks": 0}


class _Pack:
    def __init__(self, name: str, tmp_path: Path) -> None:
        self.name = name
        self.documents_dir = tmp_path


@pytest.fixture()
def sync_env(monkeypatch, tmp_path):
    industry = f"sync-{uuid4().hex[:8]}"
    pack = _Pack(industry, tmp_path)
    vector = MemoryVectorStore()
    monkeypatch.setattr(sync_module, "get_industry_pack", lambda: pack)
    monkeypatch.setattr(sync_module, "get_vector_store", lambda: vector)

    def fake_ingest(item: SourceFile) -> dict:
        mysql.save_document(
            item.content_hash[:16],
            item.title,
            item.source,
            item.uri,
            item.content_hash,
            [item.text],
            industry=industry,
            source_key=item.source_key,
        )
        return {"chunks": 1, "entities": 1, "relations": 1}

    monkeypatch.setattr(sync_module, "_ingest", fake_ingest)
    return industry, pack, vector


def test_incremental_sync_add_skip_update_remove(sync_env) -> None:
    industry, _pack, _vector = sync_env
    key = f"{industry}:pack:a.md"
    first = _source(key, "第一版")
    second = _source(key, "第二版")

    added = sync_module.sync_industry(mode="incremental", sources=[first], trigger="cli")
    assert added["status"] == "success"
    assert added["documents_added"] == 1
    assert added["documents_updated"] == 0
    assert mysql.document_stats(industry)["documents"] == 1

    skipped = sync_module.sync_industry(mode="incremental", sources=[first], trigger="cli")
    assert skipped["documents_added"] == 0
    assert skipped["documents_skipped"] == 1

    updated = sync_module.sync_industry(mode="incremental", sources=[second], trigger="cli")
    assert updated["documents_updated"] == 1
    assert updated["documents_skipped"] == 0
    items = mysql.list_documents(industry)
    assert len(items) == 1
    assert items[0]["content_hash"] == second.content_hash

    removed = sync_module.sync_industry(mode="incremental", sources=[], trigger="cli")
    assert removed["documents_removed"] == 1
    assert mysql.document_stats(industry)["documents"] == 0

    from app.store.knowledge import list_jobs

    jobs = list_jobs(industry=industry, limit=10)["items"]
    assert len(jobs) == 4
    assert all(job["status"] == "success" for job in jobs)


def test_sync_dry_run_writes_no_job(sync_env) -> None:
    industry, _pack, _vector = sync_env
    source = _source(f"{industry}:pack:a.md", "内容")
    result = sync_module.sync_industry(mode="incremental", sources=[source], dry_run=True)
    assert result["dry_run"] is True
    assert result["planned"]["added"] == 1
    from app.store.knowledge import list_jobs

    assert list_jobs(industry=industry)["total"] == 0


def _login(client: TestClient) -> dict[str, str]:
    response = client.post("/api/auth/login", data={"username": "admin", "password": "admin12345"})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_knowledge_api_status_and_dry_run() -> None:
    with TestClient(app) as client:
        headers = _login(client)
        status_response = client.get("/api/knowledge/status", headers=headers)
        assert status_response.status_code == 200, status_response.text
        body = status_response.json()
        assert {"documents", "chunks", "graph", "schedule", "watch_dir"} <= set(body)

        dry = client.post("/api/knowledge/refresh", json={"mode": "incremental", "dry_run": True}, headers=headers)
        assert dry.status_code == 200, dry.text
        assert dry.json()["dry_run"] is True

        jobs = client.get("/api/knowledge/jobs", headers=headers)
        assert jobs.status_code == 200
        assert "items" in jobs.json()


def test_knowledge_api_requires_ingest_permission() -> None:
    username = f"viewer_{uuid4().hex[:8]}"
    with TestClient(app) as client:
        register = client.post(
            "/api/auth/register",
            json={"username": username, "password": "pass12345", "email": "viewer@example.com"},
        )
        assert register.status_code == 201, register.text
        token = client.post("/api/auth/login", data={"username": username, "password": "pass12345"}).json()[
            "access_token"
        ]
        headers = {"Authorization": f"Bearer {token}"}

        response = client.get("/api/knowledge/status", headers=headers)
        assert response.status_code == 403
        assert "ingest:write" in response.json()["detail"]
