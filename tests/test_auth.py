"""RBAC 流程测试：注册、登录、权限拦截、管理员接口、审计。"""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.main import app
from app.config import get_settings

settings = get_settings()


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_register_login_and_permissions() -> None:
    username = f"user_{uuid4().hex[:8]}"
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/register",
            json={"username": username, "password": "pass12345", "email": "user@example.com"},
        )
        assert response.status_code == 201, response.text
        assert response.json()["roles"] == ["viewer"]

        response = client.post(
            "/api/auth/login",
            data={"username": username, "password": "pass12345"},
        )
        assert response.status_code == 200, response.text
        token = response.json()["access_token"]
        headers = _headers(token)

        me = client.get("/api/auth/me", headers=headers)
        assert me.status_code == 200
        assert "chat:ask" in me.json()["permissions"]
        assert "ingest:write" not in me.json()["permissions"]

        # viewer 无入库权限
        response = client.post(
            "/api/ingest",
            json={"text": "这是一段用于测试权限的文本内容，长度必须超过二十个字符。"},
            headers=headers,
        )
        assert response.status_code == 403

        # 未认证访问受保护接口
        assert client.get("/api/graph", params={"names": "宁德时代"}).status_code == 401

        # viewer 访问管理接口
        assert client.get("/api/admin/users", headers=headers).status_code == 403


def test_admin_can_manage_users_and_view_audit() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/login",
            data={"username": settings.admin_username, "password": settings.admin_password},
        )
        assert response.status_code == 200, response.text
        headers = _headers(response.json()["access_token"])

        users = client.get("/api/admin/users", headers=headers)
        assert users.status_code == 200
        assert any(item["username"] == settings.admin_username for item in users.json())

        roles = client.get("/api/admin/roles", headers=headers)
        assert roles.status_code == 200
        assert {item["name"] for item in roles.json()} >= {"admin", "analyst", "viewer"}

        audit = client.get("/api/admin/audit", headers=headers)
        assert audit.status_code == 200
        assert any(item["action"] == "auth.login" for item in audit.json())


def test_refresh_token_and_inactive_user() -> None:
    username = f"user_{uuid4().hex[:8]}"
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"username": username, "password": "pass12345"})
        login = client.post("/api/auth/login", data={"username": username, "password": "pass12345"})
        tokens = login.json()

        refreshed = client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
        assert refreshed.status_code == 200
        new_headers = _headers(refreshed.json()["access_token"])
        assert client.get("/api/auth/me", headers=new_headers).status_code == 200

        admin_login = client.post(
            "/api/auth/login",
            data={"username": settings.admin_username, "password": settings.admin_password},
        )
        admin_headers = _headers(admin_login.json()["access_token"])
        user_id = client.get("/api/auth/me", headers=new_headers).json()["id"]

        disabled = client.patch(
            f"/api/admin/users/{user_id}",
            json={"is_active": False},
            headers=admin_headers,
        )
        assert disabled.status_code == 200
        assert client.get("/api/auth/me", headers=new_headers).status_code == 401
