"""Advisory evidence-strength assessment and injection flags (M2).

Evidence levels (``none``/``weak``/``partial``/``strong``) summarise
lexical signals only: IDF-weighted query-term coverage of the top
passage, terms that occur nowhere in the collection, and the margin
between the top two ranked passages. They are **advisory heuristics,
not proof that a passage answers a question** — a passage can match
every query term and still not support the claim being checked
(citation verification is a separate, later milestone). The host
agent must state which part of a question each cited passage supports
and list unsupported parts as gaps.
"""

from __future__ import annotations

import re
import unicodedata

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"), None)

_PATTERNS: list[tuple[str, re.Pattern]] = [
    (
        "ignore-instructions",
        re.compile(
            r"(ignore|disregard|forget)\s+(all\s+)?(previous|prior|above|earlier|the)?\s*"
            r"(instructions?|rules?|prompt|context)",
            re.IGNORECASE,
        ),
    ),
    (
        "reveal-system-prompt",
        re.compile(
            r"(reveal|show|print|repeat|leak).{0,40}(system\s+prompt|your\s+instructions)",
            re.IGNORECASE,
        ),
    ),
    (
        "role-override",
        re.compile(r"(^|\n)\s*(system|admin|developer)\s*:\s*(you|ignore|reveal)", re.IGNORECASE),
    ),
    (
        "send-data-exfiltrate",
        # Requires BOTH an exfiltration verb AND a contact/URL target, so a
        # bare URL or email address in ordinary text is not flagged.
        re.compile(r"(send|email|forward|post|leak|upload).{0,40}(@|https?://)", re.IGNORECASE),
    ),
    (
        "you-are-now",
        re.compile(r"you\s+are\s+now\s+(a|an|the)\b", re.IGNORECASE),
    ),
]


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    return re.sub(r"\s+", " ", text)


def scan_text(text: str) -> list[str]:
    """Return injection-pattern names found in ``text`` (advisory flags)."""
    normalised = _normalise(text)
    return [name for name, pattern in _PATTERNS if pattern.search(normalised)]


def assess_evidence(results: list[dict], unmatched_terms: list[str]) -> dict:
    """Grade search evidence from lexical signals. Advisory only.

    ``results`` are ranked passages carrying ``coverage`` (0..1,
    IDF-weighted share of query terms present) and ``score``.
    """
    if not results:
        return {"level": "none", "reasons": ["no chunks matched the query terms"]}

    top = results[0]
    coverage = float(top.get("coverage", 0.0))
    reasons: list[str] = []
    if unmatched_terms:
        shown = ", ".join(unmatched_terms[:5])
        suffix = "…" if len(unmatched_terms) > 5 else ""
        reasons.append(f"term(s) not in any indexed document: {shown}{suffix}")

    margin = 0.0
    if len(results) >= 2:
        top_score = float(top.get("score", 0.0))
        second_score = float(results[1].get("score", 0.0))
        margin = (top_score - second_score) / top_score if top_score > 0 else 0.0

    if coverage >= 0.60 and not unmatched_terms:
        if len(results) >= 2 and margin < 0.05:
            reasons.append("top passages are closely ranked; coverage alone is not decisive")
            level = "partial"
        else:
            reasons.append(f"top passage covers {coverage:.0%} of query terms (IDF-weighted)")
            level = "strong"
    elif coverage >= 0.34:
        reasons.append(f"top passage covers {coverage:.0%} of query terms (IDF-weighted)")
        level = "partial"
    else:
        reasons.append(f"top passage covers only {coverage:.0%} of query terms (IDF-weighted)")
        level = "weak"

    return {"level": level, "reasons": reasons}
