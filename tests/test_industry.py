"""行业知识包：目录解析、命名空间隔离、图存储隔离。"""

from __future__ import annotations

from pathlib import Path

from app.config import get_settings
from app.industry import get_industry_pack
from app.store.graph import NetworkXGraphStore


def test_lithium_pack_resolves() -> None:
    pack = get_industry_pack()
    assert pack.name == "lithium"
    assert pack.label == "锂电"
    assert pack.legacy is False
    assert pack.ontology_path.exists()
    assert pack.seed_path.exists()
    assert pack.golden_path is not None and pack.golden_path.exists()
    assert pack.baseline_path is not None and pack.baseline_path.exists()
    assert sorted(path.name for path in pack.documents_dir.glob("*.md"))


def test_vector_collection_is_namespaced() -> None:
    settings = get_settings()
    assert settings.namespace == "test"
    assert settings.vector_collection.endswith("_test")


def test_namespace_sanitizes_unsupported_characters() -> None:
    from app.config import Settings

    assert Settings(industry="Photovoltaic", industry_namespace="").namespace == "photovoltaic"
    assert Settings(industry="光伏", industry_namespace="").namespace == "default"
    assert Settings(industry="my industry!", industry_namespace="").namespace == "my-industry"


def test_graph_store_isolates_industries(tmp_path: Path) -> None:
    path = tmp_path / "graph.pkl"
    lithium = NetworkXGraphStore(path, "lithium")
    added = lithium.upsert(
        [{"name": "示例公司", "type": "Company", "description": "锂电公司"}],
        [],
    )
    assert added["entities_added"] == 1
    assert lithium.stats()["nodes"] == 1
    assert lithium.find_entities("示例公司扩产", limit=5) == ["示例公司"]

    # 同一文件里读取另一个行业：应当完全隔离
    photovoltaic = NetworkXGraphStore(path, "photovoltaic")
    assert photovoltaic.stats()["nodes"] == 0
    assert photovoltaic.find_entities("示例公司扩产", limit=5) == []
    assert photovoltaic.search(["示例公司"])["nodes"] == []

    # 跨行业写入不能覆盖已有节点
    result = photovoltaic.upsert([{"name": "示例公司", "type": "Company", "description": "覆盖"}], [])
    assert result["entities_added"] == 0
    assert lithium.graph.nodes["示例公司"]["description"] == "锂电公司"


def test_graph_store_tags_new_nodes(tmp_path: Path) -> None:
    path = tmp_path / "graph.pkl"
    store = NetworkXGraphStore(path, "photovoltaic")
    store.upsert([{"name": "某组件厂", "type": "Company", "description": ""}], [])
    assert store.graph.nodes["某组件厂"]["industry"] == "photovoltaic"
