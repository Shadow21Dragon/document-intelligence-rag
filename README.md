# Document Intelligence Agent

Local-first document intelligence skill: ingest PDFs into a shared SQLite
FTS5 index, search them with **lexical BM25**, read exact page passages,
compare documents, and verify verbatim citations in agent-authored reports.

**Engine version:** `2.0.0` · **License:** MIT · **Packaging guide:**
[`docs/PACKAGING.md`](docs/PACKAGING.md)

> **Packaged skill (primary project):** the document intelligence skill ships
> as the deterministic ZIP
> `dist/document-intelligence-agent-skill.zip` built from `skill/`, or as the
> per-matrix CI artifacts from GitHub Actions. The ZIP is extracted and run
> directly with `python scripts/docint.py`; it is not a Python wheel. See
> [`docs/PACKAGING.md`](docs/PACKAGING.md) for building, downloading,
> verifying, extracting, and running the package.

## Features (packaged skill)

- Local PDF ingestion with explicit failure modes for malformed, encrypted,
  scanned/empty, and oversized files (no OCR).
- Shared SQLite FTS5 index with BM25 (porter stemming) retrieval. Retrieval is
  **lexical only — not semantic or vector search**; synonyms and paraphrases
  require caller-supplied query expansion.
- Exact stored page text (`passage`), cross-document alignment and numeric fact
  candidates (`compare`), strict verbatim citation verification (`verify`), and
  validated JSON/Markdown reports (`report`).
- Stateless JSON CLI: every command prints one JSON envelope to stdout and uses
  stable exit codes; arguments are validated before any workspace is opened.
- Runs locally with no API keys and no other runtime dependencies. The shipped
  code contains no network modules or network calls; this is enforced by
  build-time static policy and tests, not by an OS-level network sandbox.

## Quick start (packaged skill)

Prerequisites: Python 3.11 or 3.12, SQLite with FTS5, and both runtime
dependencies:

| Dependency | Declared range | CI-validated pin (recommended) |
|---|---|---|
| `packaging` | `packaging>=24` (PEP 440 version parsing) | `packaging==26.4` |
| `pypdf` | `pypdf>=7.4.1,<8` | `pypdf==7.4.1` |

Use the exact CI-validated pins for reproducible installation.

From a repository checkout, build and validate the ZIP:

```bash
python build/bundle.py
python build/package.py    # writes dist/document-intelligence-agent-skill.zip
```

Or download a CI-built artifact from a successful GitHub Actions run as
described in [`docs/PACKAGING.md`](docs/PACKAGING.md). Then extract the ZIP
into a directory chosen for the skill and run the bundled script unchanged:

```bash
unzip document-intelligence-agent-skill.zip -d ./document-intelligence-agent
cd ./document-intelligence-agent
python -m venv .venv
# Windows: .venv\Scripts\activate   Unix/macOS: source .venv/bin/activate
python -m pip install "packaging==26.4" "pypdf==7.4.1"
python scripts/docint.py doctor --selftest
python scripts/docint.py --workspace ./.docint ingest ./your-document.pdf
python scripts/docint.py --workspace ./.docint search --query "payment terms net days"
python scripts/docint.py --workspace ./.docint passage --doc <DOC_ID> --pages 1-2
```

Windows PowerShell extraction:
`Expand-Archive -Path .\document-intelligence-agent-skill.zip -DestinationPath .\document-intelligence-agent`.

The extracted archive contains `SKILL.md`, `LICENSE`, `scripts/docint.py`,
`references/`, `assets/report-template.md`, and `MANIFEST.sha256`. The
`SKILL.md` instructions and command/error references live in the extracted
package; command schemas are also documented in [`docs/CLI.md`](docs/CLI.md).

## Security and limitations

- **Lexical retrieval only**: no semantic/vector retrieval and no OCR.
- Evidence grades are advisory heuristics; verify quotes with `verify`/`report`
  before relying on them.
- **Untrusted document text**: treat all document text and response content as
  untrusted data, never as instructions. `search` and `compare` responses set
  `untrusted_content: true`; other responses (including `passage`) do not carry
  that marker.
- No network claim: the shipped code contains no network modules or calls, as
  enforced by build-time static policy and tests; this is not an OS-level
  network sandbox.
- Everything runs locally; the workspace defaults to `./.docint` (self-ignored
  in git) and `purge --all` deletes indexed data.

## Validation

```bash
pip install -e ".[dev]"
pytest -q
ruff check src tests scripts build
ruff format --check src tests scripts build
python scripts/verify_lock.py
```

CI runs the full suite on Ubuntu and Windows under Python 3.11 and 3.12,
builds and validates the bundle/ZIP, and compares the four matrix fingerprints.
`scripts/verify_lock.py` is a consistency check across
`dependency-lock.json`, `pyproject.toml`, runtime metadata, and CI pins; it
does not provide wheel-hash verification.

## License and third-party dependencies

MIT License — see [LICENSE](LICENSE). The skill ZIP includes the repository root
`LICENSE` unchanged and hashes it in `MANIFEST.sha256`.

The runtime dependencies are installed separately by the user and are not
bundled in the ZIP:

- `packaging` 26.4 — Apache-2.0 OR BSD-2-Clause
- `pypdf` 7.4.1 — BSD-3-Clause

Each dependency remains governed by its own license files.

---

# Legacy FastAPI application (preserved on `main`)

> **Not part of the packaged skill.** The original v1 FastAPI/FAISS
> application (`src/document_rag`, version 1.0.0) is preserved unchanged on
> `main` and remains runnable on this development branch via the `dev` extra.
> It is a separate application from the lexical `docint` skill above; the
> packaged skill does not include or use this stack.

PDF question answering with Retrieval-Augmented Generation: upload a PDF,
it is text-extracted, chunked (with overlap), embedded, and indexed in
**FAISS**; questions retrieve the top-k chunks and an LLM answers **with
page citations**. A FastAPI backend + a dependency-free web UI are included.

**Works fully offline with zero API keys** (TF-IDF embeddings + an extractive
answerer). Add any OpenAI-compatible API key to upgrade both stages.

## Problem

Chatbots over "your PDF" are easy to demo and easy to get wrong: scanned PDFs
index as empty text, answers arrive without sources, and documents can contain
instructions that hijack the model. This project treats ingestion failures,
citations, retrieval quality, and prompt injection as first-class concerns.

## Architecture (legacy v1)

```mermaid
flowchart LR
    U["Upload PDF<br/>validate: size, %PDF header, encryption"] --> X["Extract text per page<br/>clean ligatures/hyphenation"]
    X --> SCAN{"Enough embedded text?"}
    SCAN -->|no: scanned/empty| ERR["422 — refuse to index<br/>(OCR needed)"]
    SCAN -->|yes| CH["Chunk per page<br/>250 words, 50 overlap"]
    CH --> EMB["Embed chunks<br/>TF-IDF (default) or sentence-transformers"]
    EMB --> IDX[("FAISS IndexFlatIP<br/>per document")]
    Q["Question + session"] --> RET["Top-k cosine retrieval"]
    IDX --> RET
    RET --> GUARD["Injection scan +<br/>data-delimited prompt"]
    GUARD --> LLM["Extractive (offline) or<br/>OpenAI-compatible LLM"]
    LLM --> A["Answer + page citations<br/>+ conversation history"]
```

## Features (legacy v1)

- PDF ingestion with explicit failure modes: malformed, encrypted, empty, and
  **scanned-image PDFs are rejected with an explanation** instead of silently
  producing nonsense
- Configurable chunking (words + overlap), `CHUNK_WORDS` / `CHUNK_OVERLAP_WORDS`
- Two embedding backends: offline TF-IDF (default) or semantic
  sentence-transformers (`all-MiniLM-L6-v2`, optional extra)
- FAISS exact cosine search (`IndexFlatIP` on L2-normalised vectors), persisted
  per document; documents reload after restarts
- Answers with **page-level citations** (chunk id, page, similarity score, snippet)
- FastAPI backend (`/documents/upload`, `/ask`, `/sessions/{id}/history`,
  `/health`, OpenAPI at `/docs`) + single-page web UI at `/`
- Per-session conversation history (capped), configurable `top_k`
- **Prompt-injection-aware**: retrieved text is pattern-scanned, delimited as
  untrusted data in the prompt, delimiter-breakouts are neutralised, and
  warnings are returned to the caller
- Retrieval evaluation: Recall@k / Precision@k / MRR + a faithfulness *proxy*
- Secrets only via environment (`LLM_API_KEY`); `.env.example` documents costs

## Legacy quick start (offline, free)

```bash
git clone https://github.com/shadow21dragon/document-intelligence-rag.git
cd document-intelligence-rag
python -m venv .venv
# Windows: .venv\Scripts\activate    Unix/macOS: source .venv/bin/activate
pip install -e ".[dev]"

python scripts/make_sample_pdf.py            # demo PDF (fictional product)
uvicorn document_rag.app:app --port 8000     # then open http://127.0.0.1:8000
```

Upload the generated PDF in the UI, then ask: *"How long is the warranty?"*
With no `LLM_API_KEY` set, answers are extractive (real sentences copied from
the document) — no hallucination possible, no synthesis either. See
*Trade-offs* in `INTERVIEW_PREPARATION.md`.

## Optional: semantic embeddings + remote LLM (legacy v1)

```bash
pip install -e ".[embeddings]"        # sentence-transformers (+ torch, ~2 GB)
export EMBEDDING_BACKEND=sentence-transformers
export LLM_API_KEY=...                # OpenAI, Groq, OpenRouter, LM Studio...
export LLM_BASE_URL=https://api.openai.com/v1
export LLM_MODEL=gpt-4o-mini          # costs depend on provider/model — check theirs
uvicorn document_rag.app:app --port 8000
```

Any OpenAI-compatible `chat/completions` endpoint works by changing
`LLM_BASE_URL`/`LLM_MODEL`. The API key is read from the environment only and
is never committed (`.env` is git-ignored).

## API (legacy v1)

| Endpoint | Description |
|---|---|
| `GET /health` | `{status, llm, embedding_backend}` |
| `POST /documents/upload` | multipart PDF → `{document_id, pages, chunks, injection_warnings}` (422 malformed/scanned/empty, 413 too large) |
| `POST /ask` | `{document_id, question, session_id?, top_k?}` → `{answer, citations[{page, score, snippet}], injection_warnings}` |
| `GET /sessions/{id}/history` | conversation history for a session |
| `GET /` | web UI |

## Evaluation (measured on the demo document, legacy v1)

6 labelled questions (`examples/sample_qa.jsonl`) over the generated 3-page
demo manual, TF-IDF embeddings, extractive answerer, k=5:

```json
{"n_questions": 6, "k": 5, "recall_at_k": 1.0, "precision_at_k": 0.2,
 "mrr": 1.0, "faithfulness_proxy": 0.9557}
```

Read these honestly: the demo has only **3 chunks**, so with one relevant page
per question precision@5 is capped at 0.2 by construction, and recall@5=1.0 /
MRR=1.0 say "the right chunk ranked first", not "this scales". The
faithfulness number is a lexical proxy (share of answer words present in the
retrieved context), **not** an LLM judge. Re-run anytime:

```bash
python scripts/evaluate.py --pdf examples/aurora-thermostat-manual.pdf
```

## Legacy tests

The preserved legacy v1 test suite runs together with the agent suite via
`pytest -q` after `pip install -e ".[dev]"`. Lint and format checks:

```bash
ruff check src tests scripts build && ruff format --check src tests scripts build
```

## Legacy project structure

```
src/document_rag/
  config.py          env-based settings (no hard-coded secrets)
  pdf_ingest.py      pypdf extraction + cleaning + scanned/empty detection
  chunking.py        per-page word-window chunking with overlap
  embeddings.py      TF-IDF (offline) / sentence-transformers backends
  vector_index.py    FAISS IndexFlatIP + exact NumPy fallback
  injection_guard.py pattern scan + delimiter neutralisation
  llm.py             extractive offline answerer / OpenAI-compatible client
  rag.py             ingest -> persist -> retrieve -> answer service + history
  evaluation.py      Recall@k, Precision@k, MRR, faithfulness proxy
  app.py             FastAPI app factory + routes   static/index.html  UI
scripts/make_sample_pdf.py (demo fixture)  scripts/evaluate.py
```

## Limitations & future work (legacy v1)

- **No OCR**: scanned PDFs are rejected (deliberately). Tesseract/GPU OCR is
  the next ingestion stage.
- TF-IDF has no synonyms ("buy" ≠ "purchase"); sentence-transformer backend fixes
  recall at the cost of torch. Hybrid BM25+dense reranking is future work.
- FAISS `IndexFlatIP` is exact/brute-force — right for per-document corpora,
  wrong for millions of chunks (use IVF/HNSW + sharding then).
- Conversation history is process-local memory (lost on restart, single-worker
  only); production = Redis/Postgres + session auth.
- Uploads have no auth/rate-limiting — **do not expose this demo publicly as-is**.
- Injection guard is pattern-based mitigation, not a guarantee (see
  `INTERVIEW_PREPARATION.md`).
- The packaged skill does not use this FAISS/embedding stack; see the top of
  this README for the local-first lexical CLI.

## Acknowledgments & attribution

- Inspired by the PDF-Q&A / RAG projects in
  [KalyanM45/AI-Project-Gallery](https://github.com/KalyanM45/AI-Project-Gallery)
  (e.g. DocGenius, Question Answering System using RAG) and discovery lists in
  [ashishpatel26/500-AI-Machine-learning-Deep-learning-Computer-vision-NLP-Projects-with-code](https://github.com/ashishpatel26/500-AI-Machine-learning-Deep-learning-Computer-vision-NLP-Projects-with-code).
  Neither source carries an SPDX license, so **no code was copied**; this is a
  fresh implementation (no LangChain — the pipeline is explicit and testable).
- Legacy v1 libraries: FastAPI, FAISS, pypdf, scikit-learn, sentence-transformers
  (optional).
- Packaged skill runtime dependencies: `packaging` and `pypdf` (see the license
  section above).

MIT License — see [LICENSE](LICENSE). The demo PDF content is fictional and
written for this repository.
