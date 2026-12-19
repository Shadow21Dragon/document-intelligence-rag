# Document Intelligence RAG

> **Development branch (`dev/document-intelligence-agent`):** this branch
> rebuilds the project as a local-first **Document Intelligence Agent** —
> a stateless JSON CLI (`docint`) with safe PDF ingestion, a shared
> SQLite FTS5 lexical index, and verifiable citations. The agent
> distribution depends only on `pypdf`. See [`docs/CLI.md`](docs/CLI.md)
> for installation and command examples (`doctor`, `ingest`, `list`,
> `remove`, `purge`, `search`, `passage`, `compare`, `verify`, `report`). The original FastAPI implementation below is
> preserved unchanged on `main` and the annotated tag `v1.0.0-portfolio`,
> and its test suite still runs on this branch via `pip install -e ".[dev]"`.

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

## Architecture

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

## Features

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

## Quick start (offline, free)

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

## Optional: semantic embeddings + remote LLM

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

## API

| Endpoint | Description |
|---|---|
| `GET /health` | `{status, llm, embedding_backend}` |
| `POST /documents/upload` | multipart PDF → `{document_id, pages, chunks, injection_warnings}` (422 malformed/scanned/empty, 413 too large) |
| `POST /ask` | `{document_id, question, session_id?, top_k?}` → `{answer, citations[{page, score, snippet}], injection_warnings}` |
| `GET /sessions/{id}/history` | conversation history for a session |
| `GET /` | web UI |

## Evaluation (measured on the demo document)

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

## Tests

```bash
pytest -q     # 17 tests: cleaning, malformed/scanned rejection, chunk overlap,
              # FAISS + NumPy ranking, injection scan, metrics math, service
              # persistence, full API flow — all offline, no keys needed
ruff check src tests scripts && ruff format --check src tests scripts
```

## Project structure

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

## Limitations & future work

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

## Acknowledgments & attribution

- Inspired by the PDF-Q&A / RAG projects in
  [KalyanM45/AI-Project-Gallery](https://github.com/KalyanM45/AI-Project-Gallery)
  (e.g. DocGenius, Question Answering System using RAG) and discovery lists in
  [ashishpatel26/500-AI-…-Projects](https://github.com/ashishpatel26/500-AI-Machine-learning-Deep-learning-Computer-vision-NLP-Projects-with-code).
  Neither source carries an SPDX license, so **no code was copied**; this is a
  fresh implementation (no LangChain — the pipeline is explicit and testable).
- Libraries: FastAPI, FAISS, pypdf, scikit-learn, sentence-transformers (optional).

MIT License — see [LICENSE](LICENSE). The demo PDF content is fictional and
written for this repository.
