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

    def stream(self, system: str, user: str, *, temperature: float | None = None, on_usage=None):
        text = self.chat(system, user, temperature=temperature)
        if on_usage is not None:
            on_usage(max(1, len(text) // 2))
        for index in range(0, len(text), 10):
            yield text[index : index + 10]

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
        assert script.headers["cache-control"] == "no-cache"
        assert root.headers["cache-control"] == "no-cache"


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
        assert body["sources"][0]["label"] == "S1"
        assert body["sources"][0]["title"] == "demo"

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
        assert detail["sources"][0]["label"] == "S1"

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


def test_sse_streams_writer_tokens(fake_pipeline) -> None:
    """Writer 通过 custom stream 逐段输出，前端可渐进式渲染。"""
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

        token_frames = [frame for frame in text.split("\n\n") if frame.strip().startswith("event: token")]
        assert len(token_frames) >= 2
        payloads = [json.loads(frame.split("data: ", 1)[1]) for frame in token_frames]
        assert all(item["type"] == "token" for item in payloads)
        assert all(item["content"] for item in payloads)
        streamed = "".join(item["content"] for item in payloads)
        assert streamed.startswith("## 结论")

        # done 之前节点事件仍然完整，且最终答案与流式拼接一致
        assert "event: planner" in text
        assert "event: done" in text
        done_line = [line for line in text.splitlines() if line.startswith("data:")][-1]
        done_payload = json.loads(done_line[len("data:") :])
        assert done_payload["first_token_ms"] > 0
        assert done_payload["tokens_per_second"] > 0
        run = client.get(f"/api/runs/{done_payload['run_id']}", headers=headers).json()
        assert run["answer"].strip() == streamed.strip()
        assert run["first_token_ms"] == done_payload["first_token_ms"]
        assert run["tokens_per_second"] == done_payload["tokens_per_second"]
        assert done_payload["sources"][0]["label"] == "S1"
        assert run["sources"] == done_payload["sources"]

        usage = client.get("/api/usage/summary?days=7", headers=headers).json()
        assert usage["p50_first_token_ms"] > 0
        assert usage["p95_first_token_ms"] >= usage["p50_first_token_ms"]
        assert usage["avg_tokens_per_second"] > 0
        assert any(item["avg_first_token_ms"] > 0 for item in usage["daily"])


def test_percentile_helper() -> None:
    from app.store.runs import _percentile

    assert _percentile([], 0.5) == 0
    assert _percentile([120, 80, 200, 160], 0.5) == 120
    assert _percentile([120, 80, 200, 160], 0.95) == 200
