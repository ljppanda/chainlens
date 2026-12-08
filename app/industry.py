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

行业是**运行时上下文**，不再要求改配置并重启：
请求头 `X-Industry` 由中间件写入 `ContextVar`，本模块据此解析当前行业包，
图/向量/本体等单例再按行业或命名空间缓存。后台任务（CLI、调度器）可以
用 `use_industry()` 显式切换上下文，逐个行业执行。

如果 `industries/<industry>/` 不存在，会回退到旧的 `ontology/` + `data/seed/`
布局，保证历史部署平滑升级。
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .config import BASE_DIR, get_settings, resolve_path

INDUSTRIES_DIR = BASE_DIR / "industries"
INDUSTRY_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")

_CURRENT_INDUSTRY: ContextVar[str | None] = ContextVar("chainlens_industry", default=None)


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
    description: str = ""

    @property
    def has_ontology(self) -> bool:
        return self.ontology_path.exists()

    @property
    def has_seed(self) -> bool:
        return self.seed_path.exists()


def normalize_industry(value: str | None) -> str:
    """把用户输入/配置归一化为行业目录名，非法字符直接报错，避免路径穿越。"""
    name = (value or "").strip().lower().replace(" ", "-")
    if not INDUSTRY_NAME_RE.fullmatch(name):
        raise ValueError("行业标识只能使用小写字母、数字和短横线，且需以字母开头")
    return name


def current_industry() -> str:
    """当前请求/任务所属行业，未显式设置时回退到配置里的默认行业。"""
    return _CURRENT_INDUSTRY.get() or normalize_industry(get_settings().industry)


def set_current_industry(name: str | None) -> Token:
    return _CURRENT_INDUSTRY.set(normalize_industry(name) if name else None)


def reset_current_industry(token: Token) -> None:
    _CURRENT_INDUSTRY.reset(token)


@contextmanager
def use_industry(name: str | None) -> Iterator[str]:
    """在代码块内切换到指定行业，退出时恢复上一层上下文。

    传 `None` 表示"沿用当前上下文"，这样 HTTP 请求头设置的行业不会被
    显式调用的 `sync_industry()` / `knowledge_status()` 覆盖。
    """
    if name is None:
        yield current_industry()
        return
    token = set_current_industry(name)
    try:
        yield current_industry()
    finally:
        reset_current_industry(token)


def industry_exists(name: str | None) -> bool:
    try:
        normalized = normalize_industry(name)
    except ValueError:
        return False
    root = INDUSTRIES_DIR / normalized
    return (root / "ontology.ttl").is_file()


def available_industries() -> list[str]:
    """已注册的行业包目录名；`industries/` 不存在时返回默认行业。"""
    names: set[str] = set()
    if INDUSTRIES_DIR.is_dir():
        for child in INDUSTRIES_DIR.iterdir():
            if child.is_dir() and (child / "ontology.ttl").is_file() and INDUSTRY_NAME_RE.fullmatch(child.name):
                names.add(child.name)
    current = current_industry()
    names.add(current)
    return sorted(names)


def industry_catalog() -> list[dict[str, str]]:
    """控制台行业下拉所需的最小信息，不加载本体，避免额外 IO。"""
    items = []
    for name in available_industries():
        pack = get_industry_pack(name)
        items.append(
            {
                "name": pack.name,
                "label": pack.label,
                "description": pack.description,
                "legacy": pack.legacy,
                "documents": _count_documents(pack.documents_dir),
            }
        )
    return items


def _count_documents(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    return sum(1 for _ in directory.glob("*.md"))


def _read_meta(root: Path) -> dict:
    meta_path = root / "meta.json"
    if not meta_path.exists():
        return {}
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


@lru_cache(maxsize=64)
def _load_pack(name: str) -> IndustryPack:
    root = INDUSTRIES_DIR / name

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
            description=str(meta.get("description") or ""),
        )

    legacy_golden = BASE_DIR / "data" / "eval" / "golden_set.json"
    legacy_baseline = BASE_DIR / "data" / "eval" / "eval_baseline.json"
    return IndustryPack(
        name=name,
        label=str(get_settings().app_name),
        root=BASE_DIR,
        ontology_path=resolve_path(get_settings().ontology_path),
        seed_path=resolve_path(get_settings().seed_path),
        documents_dir=BASE_DIR / "data" / "seed" / "documents",
        golden_path=legacy_golden if legacy_golden.exists() else None,
        baseline_path=legacy_baseline if legacy_baseline.exists() else None,
        legacy=True,
    )


def get_industry_pack(industry: str | None = None) -> IndustryPack:
    """按行业名（默认当前上下文）取知识包，按目录缓存。"""
    return _load_pack(normalize_industry(industry or current_industry()))


def clear_industry_cache() -> None:
    """新建行业后刷新目录缓存，测试与热加载也会用到。"""
    _load_pack.cache_clear()


def create_industry_pack(
    name: str,
    *,
    label: str = "",
    description: str = "",
    template: str | None = None,
) -> IndustryPack:
    """从模板行业克隆本体与约束，生成一个空的行业包。

    只复制领域骨架（`ontology.ttl` / `shapes.ttl`），不复制语料、种子实体与评测集：
    新行业应当从干净的数据开始，由用户通过知识库同步逐步补齐。
    """
    normalized = normalize_industry(name)
    root = INDUSTRIES_DIR / normalized
    if root.exists():
        raise FileExistsError(f"行业 {normalized} 已存在")

    if template:
        source = get_industry_pack(template)
        if not source.has_ontology:
            raise FileNotFoundError(f"模板行业 {template} 缺少 ontology.ttl")
        ontology_path = source.ontology_path
        shapes_path = source.root / "shapes.ttl"
    else:
        # 空白模板：最小可用本体，避免新行业完全无法抽取
        ontology_path = None
        shapes_path = None

    root.mkdir(parents=True)
    if ontology_path is not None:
        shutil.copyfile(ontology_path, root / "ontology.ttl")
        if shapes_path.is_file():
            shutil.copyfile(shapes_path, root / "shapes.ttl")
    else:
        (root / "ontology.ttl").write_text(_BLANK_ONTOLOGY, encoding="utf-8")

    (root / "entities.json").write_text(
        json.dumps({"entities": [], "relations": []}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    meta = {
        "label": label.strip() or normalized,
        "description": description.strip(),
        "maintainer": get_settings().admin_username,
        "template": (template or "").strip().lower() or "blank",
    }
    (root / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / "documents").mkdir()
    (root / "golden_set.json").write_text("[]\n", encoding="utf-8")

    clear_industry_cache()
    return get_industry_pack(normalized)


def pack_documents() -> list[Path]:
    """当前行业包内的语料文件，按文件名排序。"""
    pack = get_industry_pack()
    if not pack.documents_dir.is_dir():
        return []
    return sorted(path for path in pack.documents_dir.glob("*.md") if path.is_file())


_BLANK_ONTOLOGY = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ex: <http://chainlens.local/ontology#> .

ex:Entity a owl:Class ;
    rdfs:label "实体" .

ex:relatedTo a owl:ObjectProperty ;
    rdfs:label "关联" ;
    rdfs:domain ex:Entity ;
    rdfs:range ex:Entity .
"""
