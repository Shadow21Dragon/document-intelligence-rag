# Research notes — source inspection, selection, and design (Phases 1–3)

## Phase 1 — Source repositories inspected

| Repository | What it is | License (GitHub API) | Verdict |
|---|---|---|---|
| shsarv/Machine-Learning-Projects (2.1k★) | 26 notebook-style ML/CV/NLP projects incl. "Human Detection & Counting [OPEN CV]" (HOG + OpenCV script) | none detected (README badge links LICENSE.md, API reports no SPDX) | Inspiration only. HOG+SVM pedestrian detection is obsolete vs YOLO; reimplement fresh with modern detector + real tracking |
| KalyanM45/AI-Project-Gallery (7.2k★) | Index of 41 external repos: DocGenius (PDF Q&A), Question Answering using RAG (LangChain+FAISS+Groq), Medical Chatbot (Llama2/Pinecone), OpenHealth, US Visa (CatBoost/Docker/CI), Hand Tracking, OCR | none detected | The RAG pattern (FAISS) confirmed relevant; LangChain-style demo code is tutorial-grade (Streamlit, no tests/eval/citations discipline) — rebuild as a tested FastAPI service |
| ashishpatel26/500-AI-…-Projects (38k★) | Curated link list (no implementations of its own) | none detected | Discovery only; used to cross-check what interviewers expect (object detection, RAG, production ML lists) |

**Licensing decision:** none of the three sources carries an SPDX license, so
their code must be treated as all-rights-reserved. Both portfolio projects are
therefore **fresh implementations** — same problem spaces, original code,
attribution given for inspiration. Nothing was copied or renamed.

## Phase 2 — Selection rationale

Chosen pair (collectively cover the AI-engineering JD surface):

1. **Real-time computer vision** (from shsarv's Human Detection & Counting):
   upgraded from HOG to YOLO + a from-scratch Kalman/IoU tracker. Recruiters
   ask about latency, NMS, tracking-vs-detection, and counting correctness —
   all demonstrable and benchmarkable.
2. **Document intelligence / RAG** (from KalyanM45's DocGenius / RAG-QA):
   rebuilt as an engineered service — FAISS, citations, scanned-PDF failure
   handling, injection guard, evaluation metrics — instead of a Streamlit demo.
   It must run offline with zero API keys so its tests are reproducible in CI.

Rejected as third-project candidates after inspection: tabular prediction
notebooks (diabetes/heart-disease/Iris-style) duplicate the user's existing
repos (`credit-risk-segmentation`, `retail-customer-segmentation`) and add no
new signal; medical-imaging CNNs need datasets/GPU the user can't defend
quickly. A genuine gap remains (classical/tabular ML *deployment*), noted as
future work rather than filler.

## Phase 3 — Design decisions (summary; details in INTERVIEW_PREPARATION.md)

- Detector/tracker separation via a `Detector` protocol → pipeline is testable
  with scripted detections, no torch/GPU/webcam in CI.
- SORT-style tracking (Kalman + Hungarian on IoU) over DeepSORT/ByteTrack:
  no appearance model to train/download, every line explainable, ~1.2 ms/frame
  measured overhead.
- RAG: explicit pipeline (pypdf → clean → per-page chunking → embed → FAISS),
  two embedding backends (offline TF-IDF default, semantic optional), two LLM
  backends (offline extractive default, OpenAI-compatible optional). Defaults
  make `pytest` green in a clean environment with no keys and no network.
- Honesty rules enforced throughout: scanned PDFs rejected instead of faked,
  eval numbers reported with their caps, benchmark machine/spec stated.
