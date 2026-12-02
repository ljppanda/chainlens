"""Web 控制台与运行账本测试：静态资源、历史、反馈、用量与 SSE。"""

from __future__ import annotations

import json
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.agents import graph as graph_module
from app.api import main as main_module
from app.api.main import app
from app.llm import _record, usage_scope


class FakeLLM:
    def chat(self, system: str, user: str, **kwargs) -> str:
        _record("chat", "fake-chat", time.perf_counter(), 12, prompt_tokens=8, completion_tokens=4)
        if "规划器" in system:
            return (
                '{"sub_questions": ["宁德时代的供应商有哪些？"], "entities": [{"name": "宁德时代", "type": "Company"}]}'
            )
        if "事实核查员" in system:
            return '{"needs_revision": false, "critique": "证据充分", "missing": []}'
        if "分析师" in system:
            return "宁德时代位于电芯制造环节，上游包括正极、电解液、隔膜等材料企业。"
        return "## 结论\n宁德时代处于电芯制造环节。\n## 产业链位置\n中游。\n## 关键证据\n[S1]\n## 风险与不确定性\n锂价波动。"

    def chat_json(self, system: str, user: str) -> dict:
        return json.loads(self.chat(system, user))

    def embed_one(self, text: str) -> list[float]:
        return [0.0] * 8


@pytest.fixture()
def fake_pipeline(monkeypatch):
    monkeypatch.setattr(main_module, "get_llm", lambda: FakeLLM())
    monkeypatch.setattr(graph_module, "get_llm", lambda: FakeLLM())
    monkeypatch.setattr(graph_module, "link_entities", lambda question: ["宁德时代"])
    monkeypatch.setattr(
        graph_module,
        "graph_context",
        lambda names, hops=2, limit=30: {
            "seeds": names,
            "nodes": [
                {"name": "宁德时代", "type": "Company", "description": "动力电池龙头"},
                {"name": "赣锋锂业", "type": "Company", "description": "锂盐供应商"},
            ],
            "edges": [{"head": "赣锋锂业", "relation": "SUPPLIES", "tail": "宁德时代"}],
        },
    )
    monkeypatch.setattr(
        graph_module,
        "doc_context",
        lambda question, boost_terms=None, top_k=6: [
            {"id": "d1", "text": "宁德时代处于电芯制造环节。", "metadata": {"title": "demo"}, "score": 0.9}
        ],
    )


def _register_and_login(client: TestClient) -> tuple[str, dict[str, str]]:
    username = f"run_{uuid4().hex[:8]}"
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
    return username, {"Authorization": f"Bearer {token}"}


def test_usage_scope_accumulates_tokens() -> None:
    with usage_scope() as usage:
        _record("chat", "fake-chat", time.perf_counter(), 30, prompt_tokens=20, completion_tokens=10)
        _record("embedding", "fake-embedding", time.perf_counter(), 5, prompt_tokens=5)
    assert usage.calls == 2
    assert usage.total_tokens == 35
    assert usage.prompt_tokens == 25
    assert usage.completion_tokens == 10
    assert usage.embedding_tokens == 5


def test_console_static_assets() -> None:
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "ChainLens" in root.text
        assert "/assets/app.js" in root.text

        script = client.get("/assets/app.js")
        assert script.status_code == 200
        assert "renderMarkdown" in script.text


def test_run_ledger_and_feedback(fake_pipeline) -> None:
    question = "宁德时代在产业链中的位置是什么？"
    with TestClient(app) as client:
        _, headers = _register_and_login(client)

        meta = client.get("/api/meta", headers=headers)
        assert meta.status_code == 200
        assert meta.json()["industry"]["name"]
        assert meta.json()["user"]["username"]

        response = client.post(
            "/api/ask/sync",
            json={"question": question, "retrieval_mode": "hybrid"},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["run_id"]
        assert body["answer"].startswith("## 结论")
        assert body["tokens"] > 0

        run_id = body["run_id"]
        listed = client.get("/api/runs", headers=headers).json()
        assert listed["total"] >= 1
        assert any(item["id"] == run_id for item in listed["items"])
        assert listed["items"][0]["answer_preview"]

        detail = client.get(f"/api/runs/{run_id}", headers=headers).json()
        assert detail["question"] == question
        assert detail["status"] == "ok"
        assert detail["retrieval_mode"] == "hybrid"
        assert detail["citations"] == 1

        feedback = client.post(
            f"/api/runs/{run_id}/feedback",
            json={"rating": 1, "note": "路径清晰"},
            headers=headers,
        )
        assert feedback.status_code == 200
        assert feedback.json()["feedback"] == 1

        usage = client.get("/api/usage/summary?days=7", headers=headers).json()
        assert usage["runs"] >= 1
        assert usage["daily"]

        _, other_headers = _register_and_login(client)
        assert client.get(f"/api/runs/{run_id}", headers=other_headers).status_code == 404


def test_sse_stream_persists_run(fake_pipeline) -> None:
    with TestClient(app) as client:
        _, headers = _register_and_login(client)
        with client.stream(
            "POST",
            "/api/ask",
            json={"question": "宁德时代的上游是谁？", "retrieval_mode": "hybrid"},
            headers=headers,
        ) as response:
            assert response.status_code == 200
            text = "".join(response.iter_text())

        assert "event: planner" in text
        assert "event: writer" in text
        assert "event: done" in text

        done_line = [line for line in text.splitlines() if line.startswith("data:")][-1]
        payload = json.loads(done_line[len("data:") :])
        assert payload["run_id"]
        assert payload["latency_ms"] >= 0
        assert payload["tokens"] > 0

        detail = client.get(f"/api/runs/{payload['run_id']}", headers=headers).json()
        assert detail["answer"].startswith("## 结论")
        assert detail["status"] == "ok"
