"""评测趋势：落库、列表、趋势序列、门禁明细与权限。"""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.main import app
from app.store.evals import save_eval_run


def _login(client: TestClient, username: str = "admin", password: str = "admin12345") -> dict[str, str]:
    response = client.post("/api/auth/login", data={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _metrics(correctness: float, evidence: float = 1.0) -> dict:
    return {
        "mode": "hybrid",
        "samples": 8,
        "evidence_recall": evidence,
        "context_precision": 0.2,
        "entity_recall": 0.55,
        "answer_entity_coverage": 1.0,
        "citation_validity": 1.0,
        "faithfulness": 0.84,
        "relevance": 0.86,
        "correctness": correctness,
        "latency_avg_ms": 13000,
        "latency_p95_ms": 21000,
    }


def _gate(passed: bool) -> dict:
    return {
        "passed": passed,
        "failed": [] if passed else ["correctness"],
        "checks": [
            {"name": "correctness", "status": "pass" if passed else "fail", "actual": 0.8, "threshold": {"min": 0.81}}
        ],
    }


def test_eval_runs_persist_and_render_trend() -> None:
    industry = f"test-{uuid4().hex[:8]}"
    with TestClient(app) as client:
        headers = _login(client)
        first = save_eval_run(
            industry=industry,
            mode="hybrid",
            samples=8,
            metrics=_metrics(0.82),
            thresholds={"correctness": {"min": 0.8}},
            gate=_gate(True),
            passed=True,
            source="data/eval/results/test/hybrid.json",
            notes="first run",
        )
        second = save_eval_run(
            industry=industry,
            mode="hybrid",
            samples=8,
            metrics=_metrics(0.78),
            thresholds={"correctness": {"min": 0.8}},
            gate=_gate(False),
            passed=False,
            source="data/eval/results/test/hybrid.json",
            notes="second run",
        )

        listing = client.get(f"/api/evals?industry={industry}&limit=10", headers=headers)
        assert listing.status_code == 200, listing.text
        body = listing.json()
        assert body["total"] == 2
        assert [item["id"] for item in body["items"]] == [second["id"], first["id"]]
        assert body["items"][0]["passed"] is False
        assert body["items"][0]["metrics"]["correctness"] == 0.78

        trend = client.get(f"/api/evals/trend?industry={industry}&limit=10", headers=headers)
        assert trend.status_code == 200, trend.text
        points = trend.json()["points"]
        assert [point["id"] for point in points] == [first["id"], second["id"]]
        assert points[0]["passed"] is True and points[1]["passed"] is False

        detail = client.get(f"/api/evals/{second['id']}", headers=headers)
        assert detail.status_code == 200, detail.text
        assert detail.json()["gate"]["failed"] == ["correctness"]
        assert detail.json()["notes"] == "second run"

        missing = client.get("/api/evals/999999", headers=headers)
        assert missing.status_code == 404


def test_eval_trend_requires_permission() -> None:
    username = f"viewer_{uuid4().hex[:8]}"
    with TestClient(app) as client:
        register = client.post(
            "/api/auth/register",
            json={"username": username, "password": "pass12345", "email": "viewer@example.com"},
        )
        assert register.status_code == 201, register.text
        headers = _login(client, username, "pass12345")

        me = client.get("/api/auth/me", headers=headers)
        assert "eval:view" not in me.json()["permissions"]

        response = client.get("/api/evals", headers=headers)
        assert response.status_code == 403
        assert "eval:view" in response.json()["detail"]
