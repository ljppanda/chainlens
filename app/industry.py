"""行业知识包（Industry Pack）。

一个行业的所有"领域内容"都放在一个目录里，代码只负责读取：

    industries/<industry>/
        meta.json          # {"label": "锂电", "description": "..."}
        ontology.ttl       # 本体：类、关系、domain/range
        shapes.ttl         # SHACL 约束（可选）
        entities.json      # 种子实体与关系
        documents/*.md     # 语料，入库时做本体约束抽取 + 向量化
        golden_set.json    # 评测集（可选）
        eval_baseline.json # 评测回归基线（可选）

换行业 = 新建一个目录并设置 INDUSTRY，不需要改业务代码。
如果 `industries/<industry>/` 不存在，会回退到旧的 `ontology/` + `data/seed/`
布局，保证历史部署平滑升级。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .config import BASE_DIR, get_settings, resolve_path


@dataclass(frozen=True)
class IndustryPack:
    name: str
    label: str
    root: Path
    ontology_path: Path
    seed_path: Path
    documents_dir: Path
    golden_path: Path | None
    baseline_path: Path | None = None
    legacy: bool = False

    @property
    def has_ontology(self) -> bool:
        return self.ontology_path.exists()

    @property
    def has_seed(self) -> bool:
        return self.seed_path.exists()


def _read_meta(root: Path) -> dict:
    meta_path = root / "meta.json"
    if not meta_path.exists():
        return {}
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


@lru_cache
def get_industry_pack() -> IndustryPack:
    settings = get_settings()
    name = settings.industry.strip().lower().replace(" ", "-")
    root = BASE_DIR / "industries" / name

    if root.is_dir():
        meta = _read_meta(root)
        golden = root / "golden_set.json"
        baseline = root / "eval_baseline.json"
        return IndustryPack(
            name=name,
            label=str(meta.get("label") or name),
            root=root,
            ontology_path=root / "ontology.ttl",
            seed_path=root / "entities.json",
            documents_dir=root / "documents",
            golden_path=golden if golden.exists() else None,
            baseline_path=baseline if baseline.exists() else None,
        )

    legacy_golden = BASE_DIR / "data" / "eval" / "golden_set.json"
    legacy_baseline = BASE_DIR / "data" / "eval" / "eval_baseline.json"
    return IndustryPack(
        name=name,
        label=str(settings.app_name),
        root=BASE_DIR,
        ontology_path=resolve_path(settings.ontology_path),
        seed_path=resolve_path(settings.seed_path),
        documents_dir=BASE_DIR / "data" / "seed" / "documents",
        golden_path=legacy_golden if legacy_golden.exists() else None,
        baseline_path=legacy_baseline if legacy_baseline.exists() else None,
        legacy=True,
    )


def pack_documents() -> list[Path]:
    """当前行业包内的语料文件，按文件名排序。"""
    pack = get_industry_pack()
    if not pack.documents_dir.is_dir():
        return []
    return sorted(path for path in pack.documents_dir.glob("*.md") if path.is_file())
