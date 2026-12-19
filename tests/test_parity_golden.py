"""Legacy parity goldens (M1 step 1).

``tests/golden/legacy_golden.json`` was captured from the preserved legacy
implementation (``document_rag.pdf_ingest.clean_text`` and
``document_rag.chunking.chunk_pages`` at commit 4528353, reachable via the
``v1.0.0-portfolio`` tag). These tests lock that behaviour: when the ported
``docint`` extract/chunk modules land, they must reproduce these exact
outputs, or the divergence must be an explicitly reviewed golden update.
"""

import json
from pathlib import Path

from document_rag.chunking import chunk_pages
from document_rag.pdf_ingest import clean_text

GOLDEN = json.loads(
    (Path(__file__).parent / "golden" / "legacy_golden.json").read_text(encoding="utf-8")
)


def test_golden_cleaning_parity():
    assert GOLDEN["clean"], "golden file must contain cleaning cases"
    for name, case in GOLDEN["clean"].items():
        assert clean_text(case["input"]) == case["output"], f"clean case {name!r} diverged"


def test_golden_chunking_parity():
    assert GOLDEN["chunks"], "golden file must contain chunking cases"
    for name, case in GOLDEN["chunks"].items():
        got = chunk_pages(case["pages"], "golden", case["chunk_words"], case["overlap_words"])
        want = case["chunks"]
        assert len(got) == len(want), f"chunk case {name!r}: count diverged"
        for chunk, expected in zip(got, want, strict=True):
            assert chunk.chunk_id == expected["chunk_id"], name
            assert chunk.page == expected["page"], name
            assert chunk.index_on_page == expected["index_on_page"], name
            assert chunk.text == expected["text"], name
