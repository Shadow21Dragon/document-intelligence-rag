# Real-world evaluation corpus (M3 step 1)

Separate from the synthetic harness in `eval/` (unchanged). This corpus
validates the existing engine — unchanged in this milestone — against
real published PDFs and records where it fails.

## Corpus and provenance

| File | Source | Licence | Pages | Bytes | SHA-256 |
|---|---|---|---|---|---|
| `rfc9110.pdf` | [ietf.org/rfc/rfc9110.pdf](https://www.ietf.org/rfc/rfc9110.pdf) | IETF RFC, freely redistributable with attribution (BCP 78) | 194 | 2,858,365 | `60b30efa…4c89` |
| `rfc9112.pdf` | [ietf.org/rfc/rfc9112.pdf](https://www.ietf.org/rfc/rfc9112.pdf) | IETF RFC, freely redistributable with attribution (BCP 78) | 46 | 649,012 | `b260bba7…1abac` |
| `irs-f1040.pdf` | [irs.gov PDF](https://www.irs.gov/pub/irs-pdf/f1040.pdf) | US federal government publication (public domain) | 2 | 279,773 | `b9c7d6fd…2ef` |

Full hashes are pinned in `corpus.json` and verified by tests. No
confidential or personally identifiable documents are used. Structures
covered: multi-page dense text with TOCs and cross-references (RFCs),
repeated running headers/footers with page numbers, a dense
multi-column tax form with checkboxes, leader-dot tables and line
numbers (Form 1040), numerical facts (status codes, line numbers,
dollar amounts), and two RFCs with heavily overlapping vocabulary in
different contexts (HTTP semantics vs HTTP/1.1 messaging).

## Methodology

- QA targets were **manually reviewed**: expected document/page pairs
  were located by reading the extracted passages around known sections
  (e.g. RFC 9110 §9.2.1 safe methods, §15.5.5 404; RFC 9112 §6 message
  body length, §7.1 chunked coding, §9.3 persistence; Form 1040 lines
  12e/15). Quotes in `verify_cases.json` / `report_cases.json` were
  transcribed from the stored extracted page text.
- Two initial transcriptions of the §15.5.5 sentence were corrected
  against the source text during dataset construction (*"…or is not
  willing to disclose that one exists"*) — recorded here so the
  correction is auditable, not a silent pass-rate tweak.
- **No thresholds were tuned to improve these scores.** The engine is
  byte-identical to M2 step 3 for search/evidence/compare/verify/report.
  Where manual expectation and system output disagree (comparison
  insufficient-evidence cases), the expectation stands and the failure
  is reported.
- Retrieval is lexical BM25, not semantic search. Retrieved text is
  never treated as proof of semantic support; evidence grades remain
  advisory.

Run it:

```bash
python eval/realworld/evaluate_realworld.py
```

## Results (k = 5, recorded baseline pinned by `tests/test_realworld.py`)

| Slice | Recall@5 | Precision@5 | MRR |
|---|---|---|---|
| Positive (n=5) | 1.0 | 0.32 | 1.0 |
| Numerical (n=3) | 1.0 | 0.3333 | 0.8333 |
| Paraphrase (n=2) | 0.5 | 0.1 | 0.1666 |
| **Answerable overall (n=10)** | **0.9** | **0.28** | **0.7833** |

| Signal | Result |
|---|---|
| Evidence classification (13 cases) | 12/13 = 0.9231 (sole miss: unanswerable "maximum payload" graded `partial`) |
| Citation verification (8 cases) | 8/8 status accuracy |
| Comparison outcomes (4 cases) | 4/4 after the M3 step-2 evidence gate (was 2/4 at recording time; see W3 update below) |
| Report validation (4 cases) | 4/4 accept/reject accuracy |

Precision@5 is again capped by construction (1 relevant page per
question vs denominator 5).

## Failures and weaknesses (reported separately, not tuned away)

- **W1 — Paraphrase miss:** *"methods that do not change state on the
  server"* does not retrieve RFC 9110 p.72 in the top 5 (top hits are
  pp. 108/78). Lexical BM25 with no shared phrasing; agent-side query
  expansion is the current mitigation.
- **W2 — Unanswerable false confidence:** *"maximum payload size limit"*
  grades evidence `partial` from generic message/payload vocabulary
  scattered across both RFCs, with no unmatched terms to warn about.
  Evidence is advisory, but this case shows its ceiling.
- **W3 — Compare insufficient-evidence detection:** with OR semantics
  and porter stemming, a single colliding token counted as "retrieved":
  `coding → code` matched IRS "ZIP code" (top coverage 0.25, evidence
  `weak`), and `warranty/defects/coverage` fragments in both RFCs
  (coverage 0.26–0.29, `weak`) returned `retrieved_no_shared_facts`
  instead of `insufficient_evidence`. **Addressed in M3 step 2** by a
  document-level sufficiency gate in `compare` (partial/strong evidence
  AND ≥0.34 IDF-weighted top-passage coverage — the evidence module's
  existing weak/partial boundary; facts only from ≥0.34-coverage
  passages). Old → new on this corpus: `irs-vs-rfc-chunked` and
  `both-missing-warranty` changed `retrieved_no_shared_facts` →
  `insufficient_evidence` (comparison accuracy 2/4 → 4/4); all other
  cases (search metrics, verify, report, synthetic compare) unchanged.
  Residual risk: a passage can still clear 0.34 coverage on generic
  terms (see W2), so the gate reduces, not eliminates, false retrieval —
  per-document gate details are reported in `by_doc[*].sufficiency`.
- **W4 — Form/table extraction:** Form 1040 columns collapse into one
  stream (`Form1040 2026U.S.`, checkbox glyphs lost); the $24,150
  standard-deduction figure is detached from its line-12e label by
  reading order. Retrieval still found the right pages, but numeric
  label↔value association on forms is unreliable.
- **W5 — Running headers/footers:** every RFC chunk carries the page
  header, polluting matches, and a header quote verifies as `exact`
  on (almost) any page — page-level citation of boilerplate is weak
  evidence (pinned by test).
- **W6 — Near-duplicate context ranking:** the close-connection answer
  (RFC 9112 p.27) ranks below the persistence discussion (p.26) it sits
  next to; numerical-case MRR 0.8333 reflects this.

## Limitations

Three born-digital English documents only; no scanned/OCR PDFs, no
multi-column academic layouts, no non-English text, no very large
collections. QA is 13 search + 8 verify + 4 compare + 4 report cases,
manually reviewed but small. These numbers describe this corpus and
this engine version — they are not a general real-world accuracy claim.
