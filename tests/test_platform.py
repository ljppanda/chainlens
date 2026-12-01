"""平台能力测试：可观测性、安全响应头、限流、密码策略。"""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.main import app
from app.ratelimit import RateLimiter


def test_request_id_and_security_headers() -> None:
    with TestClient(app) as client:
        response = client.get("/healthz", headers={"X-Request-ID": "trace-abc"})
        assert response.status_code == 200
        assert response.headers["X-Request-ID"] == "trace-abc"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"


def test_request_id_generated_when_absent() -> None:
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        assert len(response.headers["X-Request-ID"]) == 32


def test_readyz_and_metrics() -> None:
    with TestClient(app) as client:
        readiness = client.get("/readyz")
        assert readiness.status_code in (200, 503)
        assert "checks" in readiness.json()

        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert "chainlens_http_requests_total" in metrics.text
        assert "# TYPE chainlens_http_requests_total counter" in metrics.text


def test_error_envelope_contains_request_id() -> None:
    with TestClient(app) as client:
        response = client.get("/api/graph", params={"names": "宁德时代"})
        assert response.status_code == 401
        body = response.json()
        assert "detail" in body
        assert body["request_id"] == response.headers["X-Request-ID"]


def test_rate_limiter_blocks_after_limit() -> None:
    limiter = RateLimiter("")
    key = f"test:{uuid4().hex}"
    assert limiter.hit(key, limit=2, window=60)[0] is True
    assert limiter.hit(key, limit=2, window=60)[0] is True
    allowed, retry_after = limiter.hit(key, limit=2, window=60)
    assert allowed is False
    assert retry_after > 0


def test_weak_password_rejected() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/register",
            json={"username": f"weak_{uuid4().hex[:6]}", "password": "12345678"},
        )
        assert response.status_code == 400
        assert "密码" in response.json()["detail"]

        response = client.post(
            "/api/auth/register",
            json={"username": f"weak_{uuid4().hex[:6]}", "password": "onlyletters"},
        )
        assert response.status_code == 400


def test_change_password_flow() -> None:
    username = f"pwd_{uuid4().hex[:8]}"
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/auth/register",
                json={"username": username, "password": "pass12345"},
            ).status_code
            == 201
        )
        token = client.post(
            "/api/auth/login",
            data={"username": username, "password": "pass12345"},
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        changed = client.post(
            "/api/auth/password",
            json={"old_password": "pass12345", "new_password": "newpass123"},
            headers=headers,
        )
        assert changed.status_code == 200, changed.text

        assert (
            client.post(
                "/api/auth/login",
                data={"username": username, "password": "pass12345"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/auth/login",
                data={"username": username, "password": "newpass123"},
            ).status_code
            == 200
        )
