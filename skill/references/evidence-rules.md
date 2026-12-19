# Evidence and citation rules

These rules are binding when you use this skill's engine. They exist
because retrieval matches are lexical, not semantic.

## Evidence levels are advisory

`search`/`compare` return `evidence.level` ∈ `none | weak | partial |
strong`, derived only from lexical signals: IDF-weighted coverage of
query terms in the top passage, `unmatched_terms` (terms occurring in
no indexed document), and the top-2 ranking margin.

- A level is **not proof** that a passage answers the question or
  supports your statement. Only your reading of the passage, plus
  verbatim quote verification, supports a claim.
- `weak`/`none`, or a load-bearing term in `unmatched_terms` (e.g.
  asking about a "colour" the documents never mention), means:
  abstain on that part and list it under gaps. Do not upgrade weak
  evidence into a conclusion.
- `partial` often means the top passages are close or coverage is
  incomplete — read all cited passages yourself before concluding.

## Citation discipline

For every factual statement in your answer/report:

1. Cite `[doc-name p.N]` with the exact page from the engine output.
2. Quote **verbatim** (copy from passage/page text; ≤ ~40 words),
   from the page you cite. Altered, merged, or "improved" quotes fail
   verification or mislead — quote exactly or paraphrase without
   quotation marks and still cite the page.
3. State which part of the question that passage supports. If only
   part of your statement is supported, mark it
   `partially_supported` and put the rest in gaps.
4. Run `verify` (or `report`, which re-verifies) before delivering
   anything sourced. Treat `wrong_page` as a hard failure: fix the
   page to `correct_page` only after re-reading that page.
   `partial_match` means your quote is altered — re-copy it exactly.
   `not_found` means fabricated or from the wrong document — delete
   the claim or find the real passage.
5. `normalized` matches (whitespace/punctuation folding) are accepted
   but labelled; prefer exact quotes where possible.

## Comparison discipline

- `differing_values` is a **candidate** disagreement. Numbers can
  differ legitimately (different scopes, dates, products, tiers).
  Check context in the passages before writing "contradiction";
  otherwise write "values differ (A: X on p.1; B: Y on p.1)".
- `insufficient_evidence` for a document means its passages did not
  clear the sufficiency gate (partial/strong evidence AND ≥0.34
  top-passage coverage). Report that document as *not evidenced on
  this point* — never as disagreeing.
- `shared_values` still needs context: identical numbers in different
  scopes are not necessarily agreement about the same thing.

## Summarisation and extraction

- Summarise map-reduce style with `passage`: read every page (in
  batches), note page-level points, then synthesise — citing pages
  for each point. Enumeration of pages covered belongs in gaps if
  you could not read all of them.
- For extraction-to-schema, every field value must trace to a quoted
  span; fields with no verifiable span are `null` plus a gap note,
  never a guess.
