"""行业包导入：种子实体 + 语料。

用法：
    python scripts/ingest_seed.py                       # 当前 INDUSTRY（默认 lithium）
    python scripts/ingest_seed.py --industry photovoltaic
    python scripts/ingest_seed.py --documents industries/lithium/documents/lithium-chain.md
    python scripts/ingest_seed.py --skip-documents      # 只导入种子实体

换行业的完整流程见 docs/industry-packs.md。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--industry", default="", help="覆盖 INDUSTRY 环境变量")
    parser.add_argument("--documents", default="", help="只导入指定文件或目录")
    parser.add_argument("--skip-documents", action="store_true", help="只导入种子实体")
    args = parser.parse_args()

    if args.industry:
        os.environ["INDUSTRY"] = args.industry

    from app.industry import get_industry_pack, pack_documents
    from app.ingest.pipeline import bootstrap, ingest_text, load_seed_entities

    pack = get_industry_pack()
    print(f"industry={pack.name} label={pack.label} root={pack.root}")

    print("bootstrap:", bootstrap())
    print("seed:", load_seed_entities())

    if args.skip_documents:
        return

    if args.documents:
        target = Path(args.documents)
        if not target.is_absolute():
            target = ROOT / target
        documents = sorted(path for path in target.glob("*.md")) if target.is_dir() else [target]
    else:
        documents = pack_documents()

    if not documents:
        print(f"没有找到语料：{pack.documents_dir}")
        return

    for path in documents:
        text = path.read_text(encoding="utf-8")
        result = ingest_text(text, source=f"seed:{pack.name}", title=path.stem, uri=str(path))
        print(f"[{path.name}]", result)


if __name__ == "__main__":
    main()
