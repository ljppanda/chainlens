"""测试环境隔离：在导入 app 之前覆盖数据库等配置。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / ".data"
DATA_DIR.mkdir(exist_ok=True)

TEST_DB = DATA_DIR / "test_chainlens.db"
if TEST_DB.exists():
    TEST_DB.unlink()

os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
os.environ["GRAPH_BACKEND"] = "networkx"
os.environ["VECTOR_BACKEND"] = "chroma"
os.environ["CHROMA_DIR"] = (DATA_DIR / "test_chroma").as_posix()
os.environ["INDUSTRY"] = "lithium"
os.environ["INDUSTRY_NAMESPACE"] = "test"
os.environ["REDIS_URL"] = ""
os.environ["JWT_SECRET"] = "test-only-secret-0123456789abcdef"
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "admin12345"
os.environ["ALLOW_REGISTRATION"] = "true"
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["ENVIRONMENT"] = "test"
os.environ["METRICS_ENABLED"] = "true"


@pytest.fixture(scope="session", autouse=True)
def _prepare_database() -> None:
    """建表：不依赖 TestClient 生命周期的测试也需要业务表存在。"""
    from app.store.mysql import init_db

    init_db()
