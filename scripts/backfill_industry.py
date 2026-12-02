"""给历史图谱数据补 industry 标签。

背景：v0.3 之前实体节点没有 industry 属性，而多行业隔离依赖
`(:Entity {industry: ...})` 过滤。升级后需要把旧数据打上当前行业标签。

用法：
    python scripts/backfill_industry.py                 # 默认 lithium
    python scripts/backfill_industry.py --industry lithium --dry-run

仅对 Neo4j 生效；NetworkX 数据按行业分文件存放，无需迁移。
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
    parser.add_argument("--industry", default="lithium")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    os.environ["INDUSTRY"] = args.industry

    from app.config import get_settings

    settings = get_settings()
    if settings.graph_backend.lower() != "neo4j":
        print(f"graph_backend={settings.graph_backend}，NetworkX 按行业分文件，无需迁移")
        return

    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(
        settings.neo4j_uri,
        auth=(settings.neo4j_user, settings.neo4j_password),
    )
    try:
        with driver.session() as session:
            total = session.run("MATCH (n:Entity) WHERE n.industry IS NULL RETURN count(n) AS c").single()["c"]
            relations = session.run("MATCH ()-[r]->() WHERE r.industry IS NULL RETURN count(r) AS c").single()["c"]
            print(f"待打标：{total} 个节点 / {relations} 条关系 -> industry={args.industry}")
            if args.dry_run:
                return
            session.run(
                "MATCH (n:Entity) WHERE n.industry IS NULL SET n.industry = $industry",
                industry=args.industry,
            )
            session.run(
                "MATCH ()-[r]->() WHERE r.industry IS NULL SET r.industry = $industry",
                industry=args.industry,
            )
            nodes = session.run(
                "MATCH (n:Entity {industry: $industry}) RETURN count(n) AS c",
                industry=args.industry,
            ).single()["c"]
            print(f"完成：industry={args.industry} 节点数 {nodes}")
    finally:
        driver.close()


if __name__ == "__main__":
    main()
