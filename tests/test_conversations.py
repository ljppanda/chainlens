"""多轮会话测试：自动建会话、追问改写、消息落库、会话 API 与权限隔离。"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.agents import graph as graph_module
from app.api import main as main_module
from app.api.main import app


class FakeLLM:
    """记录改写与规划提示词，用于验证追问上下文确实进入链路。"""

    def __init__(self) -> None:
        self.rewrite_prompts: list[str] = []
        self.planner_prompts: list[str] = []
        self.summary_prompts: list[str] = []

    def chat(self, system: str, user: str, **kwargs) -> str:
        if "记忆压缩器" in system:
            self.summary_prompts.append(user)
            return "用户关注宁德时代及其上游供应商。"
        if "改写器" in system:
            self.rewrite_prompts.append(user)
            return "宁德时代的上游供应商有哪些？"
        if "规划器" in system:
            self.planner_prompts.append(user)
            return (
                '{"sub_questions": ["宁德时代的上游供应商有哪些？"], '
                '"entities": [{"name": "宁德时代", "type": "Company"}]}'
            )
        if "事实核查员" in system:
            return '{"needs_revision": false, "critique": "证据充分", "missing": []}'
        if "分析师" in system:
            return "宁德时代的上游包括正极、负极、电解液、隔膜等材料企业。"
        return "## 结论\n宁德时代的上游是材料企业。\n## 关键证据\n[S1]"

    def chat_json(self, system: str, user: str) -> dict:
        return json.loads(self.chat(system, user))

    def stream(self, system: str, user: str, *, temperature: float | None = None, on_usage=None):
        text = self.chat(system, user, temperature=temperature)
        if on_usage is not None:
            on_usage(max(1, len(text) // 2))
        for index in range(0, len(text), 16):
            yield text[index : index + 16]

    def embed_one(self, text: str) -> list[float]:
        return [0.001, float(len(text) % 13), 0.002, 0.003]


class NullCache:
    """禁用答案缓存，确保追问确实走完整链路。"""

    def get(self, vector: list[float], namespace: str = "") -> None:
        return None

    def set(self, vector: list[float], answer: str, namespace: str = "") -> None:
        return None


@pytest.fixture()
def fake_pipeline(monkeypatch) -> FakeLLM:
    llm = FakeLLM()
    monkeypatch.setattr(main_module, "get_llm", lambda: llm)
    monkeypatch.setattr(graph_module, "get_llm", lambda: llm)
    monkeypatch.setattr(main_module, "get_cache", lambda: NullCache())
    monkeypatch.setattr(graph_module, "link_entities", lambda question: ["宁德时代"])
    monkeypatch.setattr(
        graph_module,
        "graph_context",
        lambda names, hops=2, limit=30: {
            "seeds": names,
            "nodes": [
                {"name": "宁德时代", "type": "Company", "description": "动力电池龙头"},
                {"name": "容百科技", "type": "Company", "description": "正极材料供应商"},
            ],
            "edges": [{"head": "容百科技", "relation": "SUPPLIES", "tail": "宁德时代"}],
        },
    )
    monkeypatch.setattr(
        graph_module,
        "doc_context",
        lambda question, boost_terms=None, top_k=6: [
            {"id": "d1", "text": "容百科技是宁德时代的正极材料供应商。", "metadata": {"title": "demo"}, "score": 0.9}
        ],
    )
    return llm


def _register_and_login(client: TestClient) -> dict[str, str]:
    username = f"conv_{uuid4().hex[:8]}"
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
    return {"Authorization": f"Bearer {token}"}


def test_multi_turn_conversation_and_rewrite(fake_pipeline) -> None:
    first_question = "宁德时代处于产业链什么位置？"
    follow_up = "那它的上游呢？"

    with TestClient(app) as client:
        headers = _register_and_login(client)

        first = client.post(
            "/api/ask/sync",
            json={"question": first_question},
            headers=headers,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        conversation_id = first_body["conversation_id"]
        assert conversation_id
        assert first_body["rewritten_question"] == first_question
        assert fake_pipeline.rewrite_prompts == []

        second = client.post(
            "/api/ask/sync",
            json={"question": follow_up, "conversation_id": conversation_id},
            headers=headers,
        )
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert second_body["conversation_id"] == conversation_id
        assert second_body["rewritten_question"] == "宁德时代的上游供应商有哪些？"

        # 改写提示词中应包含上一轮问答
        assert len(fake_pipeline.rewrite_prompts) == 1
        assert first_question in fake_pipeline.rewrite_prompts[0]
        # 下游 Agent 收到的是改写后的问题
        assert "宁德时代的上游供应商有哪些？" in fake_pipeline.planner_prompts[-1]

        listed = client.get("/api/conversations", headers=headers).json()
        assert listed["total"] == 1
        item = listed["items"][0]
        assert item["id"] == conversation_id
        assert item["message_count"] == 4
        assert item["title"].startswith("宁德时代")

        detail = client.get(f"/api/conversations/{conversation_id}", headers=headers).json()
        assert [message["role"] for message in detail["messages"]] == [
            "user",
            "assistant",
            "user",
            "assistant",
        ]
        assert detail["messages"][0]["content"] == first_question
        assert detail["messages"][2]["content"] == follow_up
        assert detail["messages"][1]["run_id"] == first_body["run_id"]
        assert detail["messages"][3]["run_id"] == second_body["run_id"]

        # 运行账本可以回到所属会话
        run = client.get(f"/api/runs/{second_body['run_id']}", headers=headers).json()
        assert run["conversation_id"] == conversation_id

        renamed = client.patch(
            f"/api/conversations/{conversation_id}",
            json={"title": "宁德时代上游梳理"},
            headers=headers,
        )
        assert renamed.status_code == 200
        assert renamed.json()["title"] == "宁德时代上游梳理"


def test_long_conversation_uses_rolling_summary(fake_pipeline) -> None:
    """消息超过阈值后压缩旧对话，后续改写同时携带摘要与最近消息。"""
    with TestClient(app) as client:
        headers = _register_and_login(client)
        conversation_id = None
        for turn in range(6):
            payload: dict = {"question": f"第 {turn + 1} 轮：宁德时代的上游是谁？"}
            if conversation_id:
                payload["conversation_id"] = conversation_id
            body = client.post("/api/ask/sync", json=payload, headers=headers).json()
            conversation_id = body["conversation_id"]

        # 6 轮 = 12 条消息，尚未触发压缩
        assert fake_pipeline.summary_prompts == []

        seventh = client.post(
            "/api/ask/sync",
            json={"question": "那它的下游呢？", "conversation_id": conversation_id},
            headers=headers,
        ).json()
        assert seventh["conversation_id"] == conversation_id
        assert fake_pipeline.summary_prompts
        assert "【历史摘要】" in fake_pipeline.rewrite_prompts[-1]
        assert "宁德时代及其上游" in fake_pipeline.rewrite_prompts[-1]

        detail = client.get(f"/api/conversations/{conversation_id}", headers=headers).json()
        assert detail["summary"].startswith("用户关注宁德时代")
        assert detail["message_count"] == 14


def test_conversation_ownership_and_delete(fake_pipeline) -> None:
    with TestClient(app) as client:
        owner_headers = _register_and_login(client)
        created = client.post(
            "/api/ask/sync",
            json={"question": "赣锋锂业的主要产品是什么？"},
            headers=owner_headers,
        ).json()
        conversation_id = created["conversation_id"]

        other_headers = _register_and_login(client)
        assert client.get(f"/api/conversations/{conversation_id}", headers=other_headers).status_code == 404
        assert (
            client.post(
                "/api/ask/sync",
                json={"question": "继续追问", "conversation_id": conversation_id},
                headers=other_headers,
            ).status_code
            == 404
        )
        assert client.delete(f"/api/conversations/{conversation_id}", headers=other_headers).status_code == 404

        assert client.delete(f"/api/conversations/{conversation_id}", headers=owner_headers).status_code == 204
        assert client.get(f"/api/conversations/{conversation_id}", headers=owner_headers).status_code == 404


def test_sse_follow_up_persists_messages(fake_pipeline) -> None:
    with TestClient(app) as client:
        headers = _register_and_login(client)
        created = client.post(
            "/api/ask/sync",
            json={"question": "宁德时代的主营业务是什么？"},
            headers=headers,
        ).json()
        conversation_id = created["conversation_id"]

        with client.stream(
            "POST",
            "/api/ask",
            json={"question": "那它的上游呢？", "conversation_id": conversation_id},
            headers=headers,
        ) as response:
            assert response.status_code == 200
            text = "".join(response.iter_text())

        assert "event: done" in text
        done_line = [line for line in text.splitlines() if line.startswith("data:")][-1]
        payload = json.loads(done_line[len("data:") :])
        assert payload["conversation_id"] == conversation_id
        assert payload["rewritten_question"] == "宁德时代的上游供应商有哪些？"

        detail = client.get(f"/api/conversations/{conversation_id}", headers=headers).json()
        assert [message["role"] for message in detail["messages"]] == [
            "user",
            "assistant",
            "user",
            "assistant",
        ]
        assert detail["messages"][3]["run_id"] == payload["run_id"]
