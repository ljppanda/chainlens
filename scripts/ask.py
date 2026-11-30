"""命令行问答入口。

用法：
    python scripts/ask.py "碳酸锂价格下跌会通过哪些环节影响赣锋锂业和宁德时代？"
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agents.graph import run_agent  # noqa: E402

DEFAULT_QUESTION = "从赣锋锂业到特斯拉的产业链路径是什么？"


def main() -> None:
    question = " ".join(sys.argv[1:]).strip() or DEFAULT_QUESTION
    result = run_agent(question)

    print(f"thread: {result.get('thread_id')}")
    print(f"rounds: {result.get('rounds')}")
    print(f"entities: {result.get('seed_entities')}")
    print(f"plan: {result.get('plan')}")
    print(f"needs_revision: {result.get('needs_revision')}")
    print("\n===== REPORT =====\n")
    print(result.get("final_report", ""))


if __name__ == "__main__":
    main()
