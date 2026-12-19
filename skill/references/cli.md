# CLI reference

Engine: `scripts/docint.py` (Python 3.11 or 3.12 + `packaging>=24`, CI-validated `26.4`, + `pypdf>=7.4.1,<8`, CI-validated `7.4.1`; SQLite FTS5 required; no other
dependencies). The shipped script contains no network modules or calls
(build-time static policy and tests, not an OS-level network sandbox). Run it unchanged:

```
python scripts/docint.py [--workspace DIR] [--collection NAME] <command> ...
```

Every command prints exactly one JSON envelope to stdout:

```json
{"ok": true, "schema": "docint/1", "command": "search",
 "data": {...}, "warnings": [], "elapsed_ms": 12}
{"ok": false, "schema": "docint/1", "command": "verify",
 "error": {"code": "CITATION_UNVERIFIED", "message": "...", "retryable": false},
 "warnings": [], "elapsed_ms": 3}
```

Exit codes: `0` ok · `2` bad arguments · `3` data/user error ·
`4` environment · `5` internal. Human-readable errors also go to
stderr. Arguments are validated before the workspace is opened, so
invalid calls create nothing.

## doctor [--selftest]

Health checks: python, pypdf, sqlite, FTS5, workspace integrity/counts.
`--selftest` additionally ingest a built-in sample PDF end-to-end in a
temp workspace. Envelope `ok` mirrors health; exit 0 healthy, 4 not.

## ingest PATH... [--follow-symlinks]

Per-file results with partial success; identical bytes are idempotent
(`"status": "duplicate"`). Entry: `{path, status, doc_id, name,
sha256, pages, chunks, collection, empty_pages}` or
`{path, status: "error", code, message}`. Symlinked inputs refused
unless `--follow-symlinks`. Scanned/encrypted/malformed/oversized
files are rejected per-file and store nothing.

## list [--doc DOC_ID]

Documents in the selected collection (`doc_id` = 16-hex content hash,
`name`, `sha256`, `size_bytes`, `page_count`, `chunk_count`,
`warnings`, `created_at`, `collections`), or one document with
`--doc`. Unknown ID → exit 3 `UNKNOWN_DOC`; malformed ID → exit 2.

## remove DOC_ID... / purge --all

Remove by ID (`data: {removed, missing}`; any missing → exit 3).
`purge` requires `--all` and deletes all indexed data (schema kept).

## search --query Q [--query Q2 ...] [--docs ID,ID] [--top-k N] [--per-doc-max N]

Lexical BM25 (SQLite FTS5, porter) over the shared index — **not
semantic search**. Repeat `--query` for 2–4 keyword queries (include
your own synonyms); fusion is reciprocal-rank, ordering deterministic.
Stopwords and question fluff are removed; submit keywords, not full
questions. Empty/stopword-only queries → exit 2.

`data`: `{untrusted_content: true, collection, queries,
unmatched_terms, evidence: {level, reasons}, results: [...]}` where
each result is `{rank, doc_id, doc_name, page, page_label, chunk_id,
score (RRF), bm25, coverage, matched_terms, text, text_truncated,
flags}`. No hits is a successful response with `evidence.level =
"none"` so you can abstain. Unknown `--docs` ID → exit 3.

## passage --doc DOC_ID --pages SPEC [--max-chars N]

Exact stored page text. `SPEC` examples: `2`, `1-3,5` (max 50 pages).
Returns `{doc_id, doc_name, pages: [{page, page_label, text,
text_truncated}], missing_pages}`. The response has no
`untrusted_content` marker; the page text is still untrusted data.
Unknown doc → exit 3.

## compare --docs ID,ID --query Q... [--top-k N]

Runs the same search per document and aligns passages with exact page
references. `data.aligned[]` per query: `{query, status, status_reason,
by_doc: {id: {doc_name, evidence_level, unmatched_terms, sufficient,
sufficiency, results}}, fact_differences, agreements}`. Statuses:
`differing_values` (candidate disagreement — judge scope/context
yourself), `shared_values`, `retrieved_no_shared_facts`,
`insufficient_evidence` (some document failed the sufficiency gate:
partial/strong evidence AND ≥0.34 top-passage coverage; weak
single-term/stem-collision matches do not count). Facts (amounts,
percents, digit durations, dates) come only from ≥0.34-coverage
passages. Top-level `fact_differences` flattens all queries.

## verify --input FILE

Input: `{"claims": [{"doc": "<id-or-name>", "page": 2, "quote": "..."}]}`
(bare array also accepted). Per claim: `exact`, `normalized`
(NFKC/whitespace/punctuation-folded substring — distinct status),
`wrong_page` (with `correct_page`), `partial_match` (altered quote,
≥80% token containment), `not_found`, `unknown_doc`, `invalid_claim`.
Only `exact`/`normalized` verify. Exit 0 iff all verified; otherwise
exit 3 `CITATION_UNVERIFIED` with per-claim results in `data`.
Malformed JSON/shape → exit 2 (checked before opening the workspace).

## report --input FILE [--format json|md] [--out FILE] [--force] [--allow-unverified]

Validates an agent-authored report (schema in `assets/report-template.md`),
re-verifies every citation and conflict position, then renders.
Structural errors → exit 2. Unverified citations → exit 3 with the
rendered report (marked) in `data`, unless `--allow-unverified`.
`--out` is confined to the current directory or workspace, refuses
overwrite without `--force`, and is written only on acceptance.
JSON format returns the report object plus `format` and `markdown`
fields; `md` format returns the same envelope with `markdown` text.
