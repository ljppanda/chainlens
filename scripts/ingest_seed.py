from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.ingest.pipeline import bootstrap, ingest_text  # noqa: E402


def main() -> None:
    print("bootstrap:", bootstrap())
    documents_dir = ROOT / "data" / "seed" / "documents"
    for path in sorted(documents_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        result = ingest_text(text, source="seed", title=path.stem, uri=str(path))
        print(f"[{path.name}]", result)


if __name__ == "__main__":
    main()
