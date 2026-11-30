"""全栈冒烟测试：MySQL / Redis / Neo4j / Milvus / RBAC。

用法（先 docker compose up -d，并配置 .env）：
    python scripts/smoke_test.py
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from pymilvus import MilvusClient  # noqa: E402
from sqlalchemy import inspect  # noqa: E402

from app.api.main import app  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.store.cache import SemanticCache  # noqa: E402
from app.store.graph import get_graph_store  # noqa: E402
from app.store.mysql import engine  # noqa: E402

settings = get_settings()
results: list[tuple[str, str, str]] = []


def check(name: str, func) -> None:
    try:
        detail = func()
        results.append((name, "OK", str(detail)))
    except Exception as exc:  # noqa: BLE001
        results.append((name, "FAIL", str(exc)))


def check_mysql() -> str:
    tables = set(inspect(engine).get_table_names())
    required = {"users", "roles", "permissions", "audit_logs", "documents"}
    missing = required - tables
    if missing:
        raise RuntimeError(f"缺少表: {sorted(missing)}")
    return f"{len(tables)} 张表"


def check_redis() -> str:
    cache = SemanticCache(settings.redis_url, threshold=0.9)
    cache.set([1.0, 0.0, 0.0], "cached-answer")
    hit = cache.get([0.99, 0.01, 0.0])
    if hit != "cached-answer":
        raise RuntimeError(f"缓存未命中: {hit}")
    return f"backend={cache.backend}"


def check_neo4j() -> str:
    stats = get_graph_store().stats()
    if stats.get("nodes", 0) <= 0:
        raise RuntimeError("图谱为空，请先运行 bootstrap")
    return f"{stats['nodes']} 节点 / {stats['edges']} 边"


def check_milvus() -> str:
    collection = "chainlens_selftest"
    client = MilvusClient(uri=settings.milvus_uri)
    if client.has_collection(collection):
        client.drop_collection(collection)

    from app.store.vector import MilvusVectorStore

    store = MilvusVectorStore(settings.milvus_uri, collection, 4)
    store.add(
        ["1", "2"],
        ["宁德时代", "比亚迪"],
        [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]],
        [{"kind": "company"}, {"kind": "company"}],
    )
    hits = store.search([1.0, 0.0, 0.0, 0.0], top_k=2)
    client.drop_collection(collection)
    if not hits or hits[0]["id"] != "1":
        raise RuntimeError(f"Milvus 检索异常: {hits}")
    return f"insert/search ok, score={hits[0]['score']}"


def check_rbac() -> str:
    with TestClient(app) as client:
        username = f"smoke_{uuid.uuid4().hex[:8]}"
        registered = client.post(
            "/api/auth/register",
            json={"username": username, "password": "pass12345"},
        )
        if registered.status_code != 201:
            raise RuntimeError(registered.text)

        login = client.post("/api/auth/login", data={"username": username, "password": "pass12345"})
        if login.status_code != 200:
            raise RuntimeError(login.text)
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        me = client.get("/api/auth/me", headers=headers)
        if me.status_code != 200 or me.json()["roles"] != ["viewer"]:
            raise RuntimeError(me.text)

        forbidden = client.post(
            "/api/ingest",
            json={"text": "这是一段用于验证权限拦截的文本，长度必须超过二十个字符。"},
            headers=headers,
        )
        if forbidden.status_code != 403:
            raise RuntimeError(f"viewer 未被拦截: {forbidden.status_code}")

        graph = client.get(
            "/api/graph",
            params={"names": "宁德时代,赣锋锂业", "hops": 2},
            headers=headers,
        )
        if graph.status_code != 200 or not graph.json()["nodes"]:
            raise RuntimeError(graph.text)

        admin_login = client.post(
            "/api/auth/login",
            data={"username": settings.admin_username, "password": settings.admin_password},
        )
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
        audit = client.get("/api/admin/audit?limit=5", headers=admin_headers)
        if audit.status_code != 200 or not audit.json():
            raise RuntimeError(audit.text)

        return f"register/login/403/graph/audit ok (user={username})"


check("MySQL", check_mysql)
check("Redis", check_redis)
check("Neo4j", check_neo4j)
check("Milvus", check_milvus)
check("RBAC", check_rbac)

width = max(len(name) for name, _, _ in results)
failed = 0
for name, status, detail in results:
    print(f"{name.ljust(width)}  {status:4}  {detail}")
    failed += status == "FAIL"

print(f"\n{len(results) - failed}/{len(results)} passed")
sys.exit(1 if failed else 0)
