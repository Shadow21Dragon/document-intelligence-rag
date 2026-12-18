"""Evaluate retrieval on examples/sample_qa.jsonl against the demo PDF.

Usage:
  python scripts/make_sample_pdf.py
  python scripts/evaluate.py --pdf examples/aurora-thermostat-manual.pdf
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from document_rag.config import Settings
from document_rag.evaluation import evaluate
from document_rag.rag import RagService


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", default="examples/aurora-thermostat-manual.pdf")
    ap.add_argument("--qa", default="examples/sample_qa.jsonl")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--data-dir", default="data/eval")
    args = ap.parse_args()

    service = RagService(Settings(data_dir=args.data_dir))
    meta = service.ingest(Path(args.pdf).read_bytes(), Path(args.pdf).name)
    qa = [
        json.loads(line)
        for line in Path(args.qa).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    report = evaluate(service, meta["document_id"], qa, k=args.k)
    print(json.dumps(report.as_dict(), indent=2))
    print(
        f"llm={service.llm.name} embeddings={service.settings.embedding_backend} "
        f"chunks={meta['chunks']} pages={meta['pages']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
