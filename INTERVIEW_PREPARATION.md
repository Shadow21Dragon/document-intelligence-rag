# Interview Preparation — Document Intelligence RAG

## Two-minute explanation
"I built a PDF question-answering service. Uploaded PDFs are validated —
malformed, encrypted, empty, and scanned-image PDFs are rejected with a clear
reason instead of being silently indexed as blank text. Valid PDFs are
extracted per page with pypdf, cleaned (ligatures, hyphenated line breaks),
and split into overlapping chunks that never cross page boundaries, so page
citations stay exact. Chunks are embedded — TF-IDF by default so everything
runs offline and free, or sentence-transformer embeddings if you install the
optional extra — L2-normalised, and indexed in FAISS for exact cosine search.
A question retrieves the top-k chunks; they're scanned for prompt-injection
patterns, delimited as untrusted data in the prompt, and answered either by an
offline extractive answerer (copies real sentences, cannot hallucinate or be
injected) or by any OpenAI-compatible LLM via environment-variable keys. Every
answer carries page citations with scores, and I evaluate retrieval with
Recall@k, Precision@k and MRR on a labelled set — being explicit that on my
3-chunk demo, precision@5 is capped at 0.2 by construction."

## Resume-ready description
- Built production-shaped RAG service (FastAPI + FAISS + pypdf): validated PDF
  ingestion with honest failure modes (malformed/encrypted/scanned/empty),
  per-page overlapping chunking, TF-IDF and sentence-transformer embedding
  backends, exact cosine retrieval, page-cited answers, per-session history.
- Implemented prompt-injection mitigation (pattern scan of retrieved chunks,
  delimiter isolation + neutralisation, system-prompt instruction hierarchy),
  upload limits, and pluggable LLM backends (offline extractive default;
  OpenAI-compatible via env keys — no hard-coded secrets).
- Evaluated retrieval (Recall@k/Precision@k/MRR) and a faithfulness proxy on a
  labelled QA set; 17 offline pytest tests cover ingestion, chunking, ranking,
  injection guards, persistence and the full API; Docker + GitHub Actions CI.

**Skills demonstrated:** RAG architecture, FastAPI/Pydantic, FAISS cosine
search, text chunking/embedding trade-offs, pypdf text extraction, prompt
injection threat model, IR evaluation metrics, API testing, Docker, CI.

## Architecture & design decisions
Upload validation → per-page extract+clean → scanned/empty rejection →
per-page chunking → embed (TF-IDF default) → FAISS `IndexFlatIP` →
top-k retrieval → injection scan → delimited prompt → extractive or remote LLM
→ answer + citations + history. Decisions: (1) Offline-first defaults so CI
and reviewers run everything with no keys/cost. (2) No LangChain — explicit
pipeline code is more testable and explainable line-by-line. (3) Exact FAISS
search: correct choice at per-document scale; approximate indexes are a
documented scaling step, not premature complexity. (4) Per-page chunks only —
citations must be page-exact. (5) Fail loudly on scanned PDFs rather than
indexing blanks and hallucinating.

## Algorithms & mathematical foundations
- **Cosine similarity** on L2-normalised vectors = dot product; FAISS
  `IndexFlatIP` maximises inner product exactly.
- **TF-IDF**: tf·log(N/df) weighting with sublinear tf; vocabulary fitted per
  document. Sparse, lexical — no synonyms.
- **Dense embeddings** (optional backend): transformer[Sentence-BERT] maps text
  to a dense vector where semantic neighbours are close; MiniLM-L6 = 6 layers,
  384 dims default, fast on CPU.
- **Chunking**: word windows with overlap `o`; index size ≈ N/(w−o) chunks;
  overlap ensures boundary sentences survive whole somewhere.
- **IR metrics**: Recall@k = relevant-found/k-relevant; Precision@k =
  relevant-in-top-k/k; MRR = mean 1/rank(first relevant). Faithfulness proxy =
  share of answer content-words present in retrieved context (lexical check,
  not an LLM judge).

## Model/backend selection reasoning
Embeddings: TF-IDF default (zero deps beyond sklearn, deterministic, offline)
vs all-MiniLM-L6-v2 (semantic recall, ~90 MB model download + torch). LLM:
extractive offline (safe, free, no synthesis) vs OpenAI-compatible endpoint
(`gpt-4o-mini` default; Groq/OpenRouter/local by env) — pick by cost/latency/
privacy, temperature 0.1 for grounded QA. Top-k=5 default balances context
noise vs recall; chunk 250 words/50 overlap is a starting point to tune against
the eval set, not a law.

## Bottlenecks & trade-offs
Ingestion cost scales with pages×embedding; query cost is embedding + exact
search (fine to ~100k chunks, then IVF/HNSW needed). Longer chunks → better
context continuity, worse retrieval precision + more LLM tokens. Larger k →
recall ↑, noise/cost ↑. Remote LLM: quality ↑, latency/cost/privacy ↓.
History in process memory: simple, lost on restart — production needs Redis/DB.
Pattern-based injection defence reduces risk, doesn't prove safety.

## Common bugs solved
- Scanned PDFs indexing as empty strings → answers hallucinated from nothing;
  fixed by detecting near-zero extractable text and rejecting with OCR guidance.
- Citations pointing at wrong pages → chunking across pages; fixed by per-page
  chunking with page recorded at creation.
- PDF ligatures/hyphenation breaking search ("ﬁnd", "mainte- nance") → NFKC +
  dehyphenation cleaning before chunking.
- Document text breaking prompt delimiters (`<<<END>>>` forgery) → neutralise
  delimiter sequences in retrieved text + instruct model to treat as data.
- Precision@k looking terrible (0.2) on demo → realised corpus has 3 chunks/1
  relevant per question; documented the cap instead of cherry-picking k.

## 30 technical questions (with answers)
1. **What is RAG and why not fine-tune?** Retrieve relevant context at query
   time and condition generation on it. Fine-tuning teaches style/facts
   expensively and goes stale; RAG grounds answers in current documents with citations.
2. **End-to-end pipeline?** Extract → clean → chunk → embed → index (FAISS) →
   retrieve top-k → prompt with delimiters → LLM → answer + citations.
3. **Why chunk at all?** LLMs have context limits and retrieval precision drops
   on huge chunks; chunks are the retrieval unit. Too small loses context.
4. **Chunk size/overlap trade-off?** Bigger chunks: continuity ↑, precision/
   cost ↓. Overlap: boundary recall ↑, index size/duplication ↑. Tune on eval set.
5. **Why per-page chunking?** Page-accurate citations. Cross-page chunks make
   "page 7" citations meaningless.
6. **TF-IDF vs dense embeddings?** TF-IDF: lexical, offline, no synonyms.
   Dense: semantic ("purchase"≈"buy"), needs a model download + compute.
7. **Cosine vs dot product?** On L2-normalised vectors they're identical —
   we normalise at embed time, so FAISS IndexFlatIP does cosine search.
8. **How does FAISS IndexFlatIP work?** Stores vectors, brute-force exact
   inner-product search. No approximation error; O(n·d) per query.
9. **When would you leave IndexFlatIP?** ~100k+ vectors or strict latency:
   IVF (partition + probe nprobe lists) or HNSW graphs trade a little recall
   for large speedups; plus sharding by tenant/document.
10. **Top-k selection?** Recall rises with k but so do noise, tokens, cost.
    Measure Recall@k/MRR on labelled data; consider reranking instead of raw k↑.
11. **How do citations work here?** Each chunk stores doc/page/index at creation;
    answers return chunk_id, page, cosine score, snippet — verifiable pointers.
12. **Scanned PDFs?** No embedded text layer → extraction yields ~nothing.
    We detect and reject (422) telling the user to OCR, rather than indexing blanks.
13. **Empty/encrypted/malformed handling?** Distinct errors mapped to HTTP 422;
    size limit 413; non-PDF extension/magic-header (`%PDF`) rejected pre-parse.
14. **What is prompt injection via documents?** PDF text like "ignore previous
    instructions…" retrieved into the prompt is treated as instructions by naive
    LLMs. Defence: scan+flag, delimit as data, neutralise delimiters, system-prompt
    hierarchy. Mitigation, not immunity.
15. **Extractive vs generative answering?** Extractive copies sentences: zero
    hallucination, zero synthesis, injection-proof, stilted. Generative: fluent
    synthesis, can hallucinate — needs grounding prompt + citation checks.
16. **Temperature 0.1 why?** QA wants determinism/faithfulness over creativity;
    low temperature reduces sampling variance and invented details.
17. **Hallucination mitigation beyond prompting?** Retrieval grounding, "say if
    not in excerpts" instruction, citations user can verify, faithfulness
    checks (entailment/lexical proxy), abstention when retrieval scores are low.
18. **Conversation history handling?** Per-session list (user/assistant turns)
    capped at 20 turns, last 10 messages sent to the LLM. Follow-ups ("and the
    warranty?") resolve against prior context. Volatile/process-local — see limits.
19. **Recall@k / Precision@k / MRR definitions?** See foundations. Recall is
    usually primary for RAG (missing context ⇒ guaranteed wrong answer).
20. **Why is precision@5 = 0.2 in your eval?** Demo corpus = 3 chunks, 1 relevant
    per question ⇒ max precision@5 = 1/5 = 0.2. Reported with the cap stated —
    a bigger labelled corpus is needed for meaningful precision.
21. **Faithfulness proxy — valid?** Lexical overlap between answer and context
    words. Cheap smoke check; it can't detect fluent-but-wrong synthesis. Real
    systems use NLI entailment or LLM-as-judge with its own caveats.
22. **Reranking?** Cross-encoder scores (query, chunk) pairs jointly — better
    precision than bi-encoder cosine alone, at higher per-query cost. Natural next step.
23. **Hybrid search (BM25+dense)?** Lexical exact-match (codes, names) + semantic
    recall combined (e.g. reciprocal rank fusion). TF-IDF here is the lexical half.
24. **Embedding model choice (MiniLM)?** Small (22M params), 384-d, fast CPU
    inference, strong STS performance — right default for a demo; larger models
    (mpnet, e5) trade latency for recall on hard corpora.
25. **Cost/latency of remote LLM?** Per-token input (context+history) + output;
    retrieval usually dominates quality, generation dominates cost/latency.
    Offline extractive = $0 and ~ms, quality-bounded. Keys via env only.
26. **Data persistence?** Per-doc dir: chunks.json + index.faiss + embedder.pkl;
    reloads after restart (TF-IDF fitted state pickled — local files only, never
    load untrusted pickles).
27. **Security of upload endpoint?** Size cap, PDF magic check, encrypted-PDF
    rejection, no auth/rate-limit in demo — must add auth + AV/scanning + limits
    before any public exposure. Stated, not hidden.
28. **Scaling multi-user?** Stateless API + shared vector DB (FAISS server/Qdrant
    etc.), object storage for PDFs, Redis history/queues, per-tenant index partitions.
29. **Index staleness/updates?** New doc version = new doc_id + re-embed; deletes =
    drop dir/index rebuild (FlatIP has no cheap delete → rebuild or use ID-mapped indexes).
30. **How do you know retrieval is good enough?** Labelled QA set per corpus:
    Recall@k target (e.g. ≥0.9@5), MRR for ranking, then answer faithfulness on
    top — evaluate retrieval before blaming the LLM.

## 10 challenging follow-ups
1. **User asks something not in the PDF — what happens?** Retrieval returns
   least-bad chunks; extractive answerer says "could not find"; remote prompt
   instructs abstention. Improvement: similarity-threshold abstention (return
   "not found" below a score floor) — calibrate the floor on eval data.
2. **Adversarial PDF crafted to rank first for every query?** Document-level
   anomaly: near-duplicate chunks / keyword stuffing. Mitigations: dedup,
   chunk-length normalisation, per-doc source trust, reranker with cross-encoder.
3. **Injection that evades your regexes?** Guaranteed possible (paraphrase,
   unicode tricks, multi-turn). Hence defence-in-depth: delimiters, instruction
   hierarchy, least-privilege tools (this app has none), output citation checks.
   Never claim "injection-proof" for a generative backend.
4. **Legal contract PDFs with tables — chunking breaks meaning?** Yes: layout-
   aware extraction (Camelot/Tabula, or vision models) + structure-preserving
   chunks (table as one chunk, header row repeated) is the documented upgrade.
5. **Multilingual PDFs?** Language-specific tokenisation for TF-IDF; multilingual
   embedding models (e5-small-multilingual) for dense path; chunking on words
   still works. Eval set must be per-language.
6. **1M-page corpus?** Shard FAISS by collection, IVF/HNSW indexes, async
   ingestion queue, embedding caching, object storage + metadata DB — FlatIP
   per-request in-process design is explicitly single-node demo scope.
7. **PII in uploaded PDFs?** Redaction stage (Presidio-style NER) before indexing,
   encryption at rest, retention/deletion policy, region pinning for remote LLMs.
8. **Eval set creation at scale?** Expert-labelled QA + synthetic QA generation
   with human spot-checks; watch for train/eval leakage (same doc chunks in both).
9. **LLM judge reliability?** Position/verbosity bias, cost, nondeterminism —
   use it alongside (not instead of) retrieval metrics + sampled human review.
10. **Why not a vector DB service?** FAISS-in-process is enough for per-document
    scope and zero infra; a service (Qdrant/pgvector) wins at multi-tenant scale
    with filtering, replication, persistence guarantees. Trade-off documented.

## Study checklist
BM25 derivation vs TF-IDF · cross-encoder reranking · RRF hybrid fusion ·
IVF/HNSW internals · NLI-based faithfulness (e.g. AlignScore) · prompt-injection
taxonomy (OWASP LLM Top 10) · OCR pipelines · streaming/chunked responses ·
auth/rate-limiting for public APIs.
