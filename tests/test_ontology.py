from pathlib import Path

from app.ontology.loader import Ontology

ROOT = Path(__file__).resolve().parents[1]
LITHIUM = ROOT / "industries" / "lithium" / "ontology.ttl"
PHOTOVOLTAIC = ROOT / "industries" / "photovoltaic" / "ontology.ttl"


def test_ontology_loads() -> None:
    ontology = Ontology.load(LITHIUM)
    assert "Company" in ontology.entity_types
    assert "Product" in ontology.entity_types
    assert ontology.version == "0.1.0"


def test_subclass_closure() -> None:
    ontology = Ontology.load(LITHIUM)
    assert ontology.is_a("Material", "Product")
    assert not ontology.is_a("Product", "Material")


def test_relation_validation() -> None:
    ontology = Ontology.load(LITHIUM)
    assert ontology.validate_relation("Company", "supplies", "Company")
    assert ontology.validate_relation("Company", "produces", "Material")
    assert not ontology.validate_relation("Company", "supplies", "Region")
    assert not ontology.validate_relation("Company", "invented_relation", "Company")


def test_industry_specific_extension() -> None:
    """光伏包扩了 Equipment 类与 usesEquipment 关系，未改动任何业务代码。"""
    ontology = Ontology.load(PHOTOVOLTAIC)
    assert "Equipment" in ontology.entity_types
    assert ontology.is_a("Equipment", "Product")
    assert ontology.validate_relation("Company", "usesEquipment", "Equipment")
    assert ontology.validate_relation("Company", "produces", "Equipment")
    assert not Ontology.load(LITHIUM).validate_relation("Company", "usesEquipment", "Equipment")
