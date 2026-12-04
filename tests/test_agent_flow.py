"""用 FakeLLM 验证 LangGraph 拓扑、并行分支与状态 reducer，不依赖外部模型。"""

from __future__ import annotations

import pytest

from app.agents import graph as graph_module


class FakeLLM:
    def chat(self, system: str, user: str, **kwargs) -> str:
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
        import json

        return json.loads(self.chat(system, user))

    def stream(self, system: str, user: str, *, temperature: float | None = None, on_usage=None):
        text = self.chat(system, user, temperature=temperature)
        if on_usage is not None:
            on_usage(max(1, len(text) // 2))
        for index in range(0, len(text), 12):
            yield text[index : index + 12]

    def embed_one(self, text: str) -> list[float]:
        return [0.0] * 8


@pytest.fixture()
def fake_agent(monkeypatch):
    monkeypatch.setattr(graph_module, "get_llm", lambda: FakeLLM())
    monkeypatch.setattr(
        graph_module,
        "graph_context",
        lambda names, hops=2, limit=30: {
            "seeds": names,
            "nodes": [{"name": "宁德时代", "type": "Company", "description": "动力电池龙头"}],
            "edges": [],
        },
    )
    monkeypatch.setattr(
        graph_module,
        "doc_context",
        lambda question, boost_terms=None, top_k=6: [
            {"id": "d1", "text": "宁德时代处于电芯制造环节。", "metadata": {"title": "demo"}, "score": 0.9}
        ],
    )
    return graph_module.build_agent()


def test_agent_flow(fake_agent) -> None:
    result = fake_agent.invoke(
        {"question": "宁德时代在产业链中的位置是什么？"},
        config={"configurable": {"thread_id": "test-thread"}},
    )
    assert result["rounds"] == 1
    assert result["seed_entities"] == ["宁德时代"]
    assert result["graph_evidence"]
    assert result["doc_evidence"]
    assert result["final_report"].startswith("## 结论")


def test_checkpoint_resume(fake_agent) -> None:
    config = {"configurable": {"thread_id": "resume-thread"}}
    fake_agent.invoke({"question": "宁德时代的上游是谁？"}, config=config)
    state = fake_agent.get_state(config)
    assert state.values["final_report"]


def test_build_citations_maps_labels() -> None:
    from app.agents.graph import build_citations

    docs = [
        {"id": "d1", "text": "容百科技是正极材料供应商。", "metadata": {"title": "demo"}, "score": 0.9},
        {"id": "d2", "text": "另一条证据。", "metadata": {"title": "doc-2"}, "score": 0.5},
    ]
    citations = build_citations("结论 [S2]，编造的引用 [S9] 应被丢弃。", docs)
    assert [item["label"] for item in citations] == ["S2"]
    assert citations[0]["title"] == "doc-2"
    assert citations[0]["doc_id"] == "d2"
    assert citations[0]["snippet"] == "另一条证据。"
