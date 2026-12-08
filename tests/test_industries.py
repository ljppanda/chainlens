"""行业运行上下文测试：列表、切换、新建、权限与数据隔离。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import app.industry as industry_module
from app.api.main import app
from app.config import get_settings
from app.industry import clear_industry_cache, create_industry_pack
from app.store.conversations import create_conversation, list_conversations
from app.store.runs import list_runs, save_run, usage_summary

settings = get_settings()


@pytest.fixture()
def industry_root(tmp_path, monkeypatch):
    """把行业目录指向临时目录，避免测试污染仓库内的 industries/。"""
    root = tmp_path / "industries"
    source = industry_module.BASE_DIR / "industries" / "lithium"
    target = root / "lithium"
    target.mkdir(parents=True)
    shutil.copyfile(source / "ontology.ttl", target / "ontology.ttl")
    (target / "meta.json").write_text(
        json.dumps({"label": "锂电", "description": "测试模板"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (target / "documents").mkdir()
    monkeypatch.setattr(industry_module, "INDUSTRIES_DIR", root)
    clear_industry_cache()
    yield root
    clear_industry_cache()


def _add_pack(root: Path, name: str, label: str) -> None:
    target = root / name
    target.mkdir(parents=True)
    shutil.copyfile(root / "lithium" / "ontology.ttl", target / "ontology.ttl")
    (target / "meta.json").write_text(
        json.dumps({"label": label}, ensure_ascii=False),
        encoding="utf-8",
    )
    (target / "documents").mkdir()


def _admin_headers() -> dict[str, str]:
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/login",
            data={"username": settings.admin_username, "password": settings.admin_password},
        )
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_meta_lists_industries_and_permissions(industry_root) -> None:
    headers = _admin_headers()
    _add_pack(industry_root, "photovoltaic", "光伏")
    with TestClient(app) as client:
        meta = client.get("/api/meta", headers=headers).json()
    names = {item["name"] for item in meta["industries"]}
    assert {"lithium", "photovoltaic"} <= names
    assert meta["industry"]["name"] == "lithium"
    assert meta["can_manage_industry"] is True


def test_switch_industry_via_header(industry_root) -> None:
    headers = _admin_headers()
    _add_pack(industry_root, "photovoltaic", "光伏")
    headers["X-Industry"] = "photovoltaic"
    with TestClient(app) as client:
        meta = client.get("/api/meta", headers=headers)
        assert meta.status_code == 200, meta.text
        body = meta.json()
        assert body["industry"] == {"name": "photovoltaic", "label": "光伏"}

        status = client.get("/api/knowledge/status", headers=headers)
        assert status.status_code == 200, status.text
        assert status.json()["industry"] == "photovoltaic"


def test_unknown_industry_header_rejected(industry_root) -> None:
    headers = _admin_headers()
    headers["X-Industry"] = "does-not-exist"
    with TestClient(app) as client:
        response = client.get("/api/conversations", headers=headers)
    assert response.status_code == 400
    assert "未知行业" in response.json()["detail"]


def test_create_industry_requires_permission(industry_root) -> None:
    with TestClient(app) as client:
        username = "viewer_" + settings.admin_username
        client.post("/api/auth/register", json={"username": username, "password": "pass12345"})
        token = client.post(
            "/api/auth/login",
            data={"username": username, "password": "pass12345"},
        ).json()["access_token"]
        response = client.post(
            "/api/industries",
            json={"name": "semiconductor", "label": "半导体"},
            headers={"Authorization": f"Bearer {token}", "X-Industry": "lithium"},
        )
    assert response.status_code == 403


def test_create_industry_clones_template_and_persists(industry_root) -> None:
    headers = _admin_headers()
    with TestClient(app) as client:
        response = client.post(
            "/api/industries",
            json={
                "name": "semiconductor",
                "label": "半导体",
                "description": "晶圆制造与设备材料",
                "template": "lithium",
            },
            headers=headers,
        )
        assert response.status_code == 201, response.text
        created = response.json()
        assert created["name"] == "semiconductor"
        assert created["label"] == "半导体"

        target = industry_root / "semiconductor"
        assert (target / "ontology.ttl").read_text(encoding="utf-8") == (
            industry_root / "lithium" / "ontology.ttl"
        ).read_text(encoding="utf-8")
        seed = json.loads((target / "entities.json").read_text(encoding="utf-8"))
        assert seed == {"entities": [], "relations": []}
        assert (target / "golden_set.json").read_text(encoding="utf-8").strip() == "[]"

        headers["X-Industry"] = "semiconductor"
        meta = client.get("/api/meta", headers=headers).json()
        assert meta["industry"] == {"name": "semiconductor", "label": "半导体"}
        assert "semiconductor" in {item["name"] for item in meta["industries"]}

        duplicate = client.post(
            "/api/industries",
            json={"name": "semiconductor"},
            headers=headers,
        )
        assert duplicate.status_code == 409

        invalid = client.post(
            "/api/industries",
            json={"name": "Bad Name!"},
            headers=headers,
        )
        assert invalid.status_code == 400


def test_blank_template_creates_minimal_ontology(tmp_path, monkeypatch) -> None:
    root = tmp_path / "industries"
    root.mkdir()
    monkeypatch.setattr(industry_module, "INDUSTRIES_DIR", root)
    clear_industry_cache()
    try:
        pack = create_industry_pack("blank-industry", label="空白行业", template=None)
        assert pack.has_ontology
        assert "owl:Class" in pack.ontology_path.read_text(encoding="utf-8")
        assert pack.name == "blank-industry"
    finally:
        clear_industry_cache()


def test_semantic_cache_is_namespaced() -> None:
    from app.store.cache import SemanticCache

    cache = SemanticCache("", threshold=0.9)
    cache.set([1.0, 0.0], "锂电答案", namespace="lithium")
    assert cache.get([1.0, 0.0], namespace="photovoltaic") is None
    assert cache.get([1.0, 0.0], namespace="lithium") == "锂电答案"


def test_conversations_and_runs_are_filtered_by_industry(industry_root) -> None:
    lithium = f"ind-{uuid4().hex[:8]}"
    photovoltaic = f"ind-{uuid4().hex[:8]}"
    user_id = 900000 + int(uuid4().hex[:5], 16)
    li_conv = create_conversation(user_id, "tester", lithium, title="锂电会话")
    pv_conv = create_conversation(user_id, "tester", photovoltaic, title="光伏会话")

    lithium_items = list_conversations(user_id, industry=lithium)["items"]
    assert [item["id"] for item in lithium_items] == [li_conv["id"]]
    photovoltaic_items = list_conversations(user_id, industry=photovoltaic)["items"]
    assert [item["id"] for item in photovoltaic_items] == [pv_conv["id"]]

    save_run(
        thread_id="t1",
        conversation_id=li_conv["id"],
        request_id="r1",
        user_id=user_id,
        username="tester",
        industry=lithium,
        question="锂电问题",
        status="ok",
        tokens=10,
    )
    save_run(
        thread_id="t2",
        conversation_id=pv_conv["id"],
        request_id="r2",
        user_id=user_id,
        username="tester",
        industry=photovoltaic,
        question="光伏问题",
        status="ok",
        tokens=20,
    )

    assert list_runs(user_id, industry=lithium)["total"] == 1
    assert list_runs(user_id, industry=photovoltaic)["total"] == 1
    assert usage_summary(user_id, industry=lithium)["tokens"] == 10
    assert usage_summary(user_id, industry=photovoltaic)["tokens"] == 20
