from pathlib import Path

from app.ontology.loader import Ontology

ROOT = Path(__file__).resolve().parents[1]


def test_ontology_loads() -> None:
    ontology = Ontology.load(ROOT / "ontology" / "industry.ttl")
    assert "Company" in ontology.entity_types
    assert "Product" in ontology.entity_types
    assert ontology.version == "0.1.0"


def test_subclass_closure() -> None:
    ontology = Ontology.load(ROOT / "ontology" / "industry.ttl")
    assert ontology.is_a("Material", "Product")
    assert not ontology.is_a("Product", "Material")


def test_relation_validation() -> None:
    ontology = Ontology.load(ROOT / "ontology" / "industry.ttl")
    assert ontology.validate_relation("Company", "supplies", "Company")
    assert ontology.validate_relation("Company", "produces", "Material")
    assert not ontology.validate_relation("Company", "supplies", "Region")
    assert not ontology.validate_relation("Company", "invented_relation", "Company")
