"""Chunking tests (M1 step 2): golden parity plus direct behaviour."""

import json
from pathlib import Path

import pytest

from docint.chunk import chunk_pages

GOLDEN = json.loads(
    (Path(__file__).parent / "golden" / "legacy_golden.json").read_text(encoding="utf-8")
)

VALID_ID = "0123456789abcdef"


def test_docint_chunking_matches_legacy_golden_exactly():
    # The golden was captured from legacy document_rag.chunking with doc_id
    # "golden"; the port must reproduce every captured chunk byte-for-byte.
    for name, case in GOLDEN["chunks"].items():
        got = chunk_pages(case["pages"], "golden", case["chunk_words"], case["overlap_words"])
        want = case["chunks"]
        assert len(got) == len(want), f"chunk case {name!r}: count diverged"
        for chunk, expected in zip(got, want, strict=True):
            assert (chunk.chunk_id, chunk.page, chunk.index_on_page, chunk.text) == (
                expected["chunk_id"],
                expected["page"],
                expected["index_on_page"],
                expected["text"],
            ), name


def test_page_isolation_and_overlap():
    page1 = " ".join(f"w{i}" for i in range(100))
    page2 = " ".join(f"x{i}" for i in range(30))
    chunks = chunk_pages([page1, page2], VALID_ID, chunk_words=40, overlap_words=10)
    assert all(c.page == 1 for c in chunks if c.text.startswith("w"))
    assert all(c.page == 2 for c in chunks if c.text.startswith("x"))
    first, second = chunks[0].text.split(), chunks[1].text.split()
    assert first[-10:] == second[:10]  # overlap shared between consecutive chunks
    assert len(first) == 40
    assert [c.chunk_id for c in chunks[:2]] == [f"{VALID_ID}:1:0", f"{VALID_ID}:1:1"]


def test_empty_pages_preserve_later_page_numbers():
    chunks = chunk_pages(["", "  ", "hello world from page three"], VALID_ID)
    assert [(c.page, c.index_on_page, c.text) for c in chunks] == [
        (3, 0, "hello world from page three")
    ]
    assert chunk_pages(["", " "], VALID_ID) == []


def test_chunk_validation():
    with pytest.raises(ValueError):
        chunk_pages(["hello world"], VALID_ID, chunk_words=0)
    with pytest.raises(ValueError):
        chunk_pages(["hello world"], VALID_ID, chunk_words=10, overlap_words=10)
    with pytest.raises(ValueError):
        chunk_pages(["hello world"], VALID_ID, chunk_words=10, overlap_words=-1)
