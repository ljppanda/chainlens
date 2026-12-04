"""新建行业知识包骨架。

用法：
    python scripts/new_industry.py photovoltaic --label "光伏"
    python scripts/new_industry.py semiconductor --label "半导体" --from lithium

生成结构：
    industries/<name>/
        meta.json
        ontology.ttl      # 从参考行业复制，之后按需增删类/关系
        shapes.ttl
        entities.json     # 种子实体（先留空，后续人工/脚本补充）
        documents/README.md
        golden_set.json   # 评测集（先留空，补题后用 evaluate + update-baseline 建立基线）
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDUSTRIES = ROOT / "industries"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", help="行业标识，如 photovoltaic / semiconductor")
    parser.add_argument("--label", default="", help="中文名称，用于抽取提示词与报告")
    parser.add_argument("--from", dest="source", default="lithium", help="复制哪个行业包的本体")
    parser.add_argument("--force", action="store_true", help="目录已存在时覆盖本体与模板")
    args = parser.parse_args()

    name = args.name.strip().lower()
    if not name.replace("-", "").replace("_", "").isalnum():
        raise SystemExit("行业标识只能是字母、数字、- 或 _")

    target = INDUSTRIES / name
    source = INDUSTRIES / args.source
    if not source.is_dir():
        raise SystemExit(f"参考行业包不存在：{source}")

    if target.exists() and not args.force:
        raise SystemExit(f"目录已存在：{target}（使用 --force 覆盖本体与模板）")

    (target / "documents").mkdir(parents=True, exist_ok=True)

    meta = {
        "label": args.label or name,
        "description": f"{args.label or name}产业链知识包",
        "maintainer": "",
    }
    (target / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for filename in ("ontology.ttl", "shapes.ttl"):
        origin = source / filename
        if origin.exists():
            shutil.copyfile(origin, target / filename)

    seed = {"entities": [], "relations": []}
    (target / "entities.json").write_text(json.dumps(seed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (target / "golden_set.json").write_text("[]\n", encoding="utf-8")

    (target / "documents" / "README.md").write_text(
        f"""# {args.label or name}语料

把公开新闻、公告、研报摘要整理成 markdown（建议每篇 1~3k 字），放到本目录。
入库命令：

```
python scripts/ingest_seed.py --industry {name}
```

注意：文本会经过本体约束抽取，实体/关系类型必须在 `../ontology.ttl` 的白名单内，
否则会被丢弃并计入 `filtered.entities_dropped / relations_dropped`。
""",
        encoding="utf-8",
    )

    print(f"created {target.relative_to(ROOT)}")
    print("下一步：")
    print(f"  1) 编辑 {target.relative_to(ROOT)}/entities.json 补充种子实体与关系")
    print(f"  2) 往 {target.relative_to(ROOT)}/documents/ 放 1~3 篇语料")
    print(f"  3) python scripts/ingest_seed.py --industry {name}")
    print(f'  4) INDUSTRY={name} python scripts/ask.py "<问题>"')
    print("  5) 补 golden_set.json 后跑评测并建立基线：")
    print(f"     python scripts/evaluate.py --industry {name} --modes hybrid")
    print(f"     python scripts/eval_gate.py --industry {name} --update-baseline")


if __name__ == "__main__":
    main()
