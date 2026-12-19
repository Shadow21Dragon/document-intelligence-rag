"""Evidence-grounded report validation and rendering (M2 step 3).

The engine does not author conclusions — the host agent reads
``search``/``compare`` output and authors a report JSON; ``docint``
then (1) structurally validates it, (2) **re-verifies every quoted
citation** against the workspace, and (3) renders JSON + Markdown in
which verified facts, candidate disagreements, missing evidence and
unverified claims are visibly distinct. Insufficient evidence is
never silently converted into a conclusion: ``not_found`` findings
stay ``not_found`` and gaps stay gaps.

Report schema (strict — unknown keys are rejected)::

    {"title": str, "question": str,
     "findings": [{"id": str, "statement": str,
                    "status": "supported"|"partially_supported"|"conflicting"|"not_found",
                    "citations": [{"doc": id-or-name, "page": int, "quote": str}]}],
     "conflicts": [{"topic": str,
                     "positions": [{"doc": ..., "page": int, "quote": str, "claim": str}]}],
     "gaps": [str]}

Rules: factual findings (anything except ``not_found``) require at
least one citation; ``conflicting`` requires at least two; each
conflict requires at least two positions; finding IDs are unique.
"""

from __future__ import annotations

from .errors import DocintError, ErrorCode
from .store import Workspace
from .verify import verify_citations

_FINDING_STATUSES = {"supported", "partially_supported", "conflicting", "not_found"}
_TOP_KEYS = {"title", "question", "findings", "conflicts", "gaps"}
_FINDING_KEYS = {"id", "statement", "status", "citations"}
_CITATION_KEYS = {"doc", "page", "quote"}
_POSITION_KEYS = {"doc", "page", "quote", "claim"}
_CONFLICT_KEYS = {"topic", "positions"}

_STATUS_LABELS = {
    "supported": "supported",
    "partially_supported": "partially supported (evidence covers part of the statement)",
    "conflicting": "conflicting (candidate disagreement - check scope and context)",
    "not_found": "not found (insufficient evidence)",
}


def _invalid(message: str) -> DocintError:
    return DocintError(ErrorCode.INVALID_ARGUMENT, message)


def _check_keys(obj: object, allowed: set[str], where: str) -> dict:
    if not isinstance(obj, dict):
        raise _invalid(f"{where} must be an object.")
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise _invalid(f"{where} has unknown key(s): {', '.join(unknown)}.")
    return obj


def _require_str(value: object, where: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise _invalid(
            f"{where} must be a non-empty string."
            if not allow_empty
            else f"{where} must be a string."
        )
    return value


def _validate_citation(raw: object, where: str, extra_keys: frozenset[str] = frozenset()) -> dict:
    citation = _check_keys(raw, _CITATION_KEYS | set(extra_keys), where)
    doc = _require_str(citation.get("doc"), f"{where}.doc")
    quote = _require_str(citation.get("quote"), f"{where}.quote")
    page = citation.get("page")
    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise _invalid(f"{where}.page must be a positive integer.")
    return {"doc": doc, "page": page, "quote": quote}


def validate_report_structure(report: object) -> dict:
    """Validate the report schema (no workspace access). Returns a
    normalised copy with defaults filled. Raises INVALID_ARGUMENT."""
    root = _check_keys(report, _TOP_KEYS, "report")
    title = root.get("title", "")
    question = root.get("question", "")
    if not isinstance(title, str):
        raise _invalid("report.title must be a string.")
    if not isinstance(question, str):
        raise _invalid("report.question must be a string.")

    raw_findings = root.get("findings", [])
    raw_conflicts = root.get("conflicts", [])
    raw_gaps = root.get("gaps", [])
    if not isinstance(raw_findings, list):
        raise _invalid("report.findings must be an array.")
    if not isinstance(raw_conflicts, list):
        raise _invalid("report.conflicts must be an array.")
    if not isinstance(raw_gaps, list) or not all(
        isinstance(g, str) and g.strip() for g in raw_gaps
    ):
        raise _invalid("report.gaps must be an array of non-empty strings.")
    if not raw_findings and not raw_conflicts and not raw_gaps:
        raise _invalid("report must contain at least one finding, conflict, or gap.")

    findings: list[dict] = []
    seen_ids: set[str] = set()
    for i, raw in enumerate(raw_findings):
        where = f"findings[{i}]"
        finding = _check_keys(raw, _FINDING_KEYS, where)
        finding_id = _require_str(finding.get("id"), f"{where}.id")
        if finding_id in seen_ids:
            raise _invalid(f"duplicate finding id: {finding_id!r}.")
        seen_ids.add(finding_id)
        statement = _require_str(finding.get("statement"), f"{where}.statement")
        status = finding.get("status")
        if status not in _FINDING_STATUSES:
            raise _invalid(
                f"{where}.status must be one of: {', '.join(sorted(_FINDING_STATUSES))}."
            )
        raw_citations = finding.get("citations", [])
        if not isinstance(raw_citations, list):
            raise _invalid(f"{where}.citations must be an array.")
        citations = [
            _validate_citation(c, f"{where}.citations[{j}]") for j, c in enumerate(raw_citations)
        ]
        if status != "not_found" and not citations:
            raise _invalid(
                f"finding {finding_id!r} has status {status!r} but no citations; "
                "factual findings require at least one source reference."
            )
        if status == "conflicting" and len(citations) < 2:
            raise _invalid(
                f"finding {finding_id!r} has status 'conflicting' but fewer than two citations."
            )
        findings.append(
            {"id": finding_id, "statement": statement, "status": status, "citations": citations}
        )

    conflicts: list[dict] = []
    for i, raw in enumerate(raw_conflicts):
        where = f"conflicts[{i}]"
        conflict = _check_keys(raw, _CONFLICT_KEYS, where)
        topic = _require_str(conflict.get("topic"), f"{where}.topic")
        raw_positions = conflict.get("positions", [])
        if not isinstance(raw_positions, list) or len(raw_positions) < 2:
            raise _invalid(f"{where} requires at least two positions.")
        positions = []
        for j, raw_pos in enumerate(raw_positions):
            pos_where = f"{where}.positions[{j}]"
            position = _check_keys(raw_pos, _POSITION_KEYS, pos_where)
            base = _validate_citation(position, pos_where, frozenset({"claim"}))
            claim = _require_str(position.get("claim"), f"{pos_where}.claim")
            positions.append({**base, "claim": claim})
        conflicts.append({"topic": topic, "positions": positions})

    return {
        "title": title,
        "question": question,
        "findings": findings,
        "conflicts": conflicts,
        "gaps": list(raw_gaps),
    }


def _verification_payload(result: dict) -> dict:
    payload = {"status": result["status"], "verified": result["verified"]}
    if result.get("match_kind"):
        payload["match_kind"] = result["match_kind"]
    if result.get("correct_page") is not None:
        payload["correct_page"] = result["correct_page"]
    return payload


def _md_quote(quote: str) -> str:
    return '"' + " ".join(quote.split()) + '"'


def _render_markdown(report: dict, findings: list[dict], conflicts: list[dict]) -> str:
    lines: list[str] = [f"# {report['title'] or 'Document Intelligence Report'}", ""]
    if report["question"]:
        lines += [f"**Question:** {report['question']}", ""]

    lines.append("## Findings")
    lines.append("")
    if findings:
        for finding in findings:
            lines.append(f"### {finding['id']} — {finding['statement']}")
            lines.append(f"**Status:** {_STATUS_LABELS[finding['status']]}")
            if finding["citations"]:
                lines.append("**Citations:**")
                for citation in finding["citations"]:
                    verification = citation["verification"]
                    verdict = (
                        f"verified ({verification['status']})"
                        if verification["verified"]
                        else f"UNVERIFIED ({verification['status']})"
                    )
                    lines.append(
                        f"- [{citation['doc_name'] or citation['doc']} p.{citation['page']}] "
                        f"{_md_quote(citation['quote'])} — {verdict}"
                    )
            else:
                lines.append("**Citations:** none (no evidence found)")
            lines.append("")
    else:
        lines += ["_No findings._", ""]

    if conflicts:
        lines.append("## Conflicts")
        lines.append("")
        for conflict in conflicts:
            lines.append(f"### {conflict['topic']}")
            for position in conflict["positions"]:
                verification = position["verification"]
                verdict = (
                    f"verified ({verification['status']})"
                    if verification["verified"]
                    else f"UNVERIFIED ({verification['status']})"
                )
                lines.append(
                    f"- {position['claim']} — [{position['doc_name'] or position['doc']} "
                    f"p.{position['page']}] {_md_quote(position['quote'])} ({verdict})"
                )
            lines.append("")

    lines.append("## Gaps / missing evidence")
    lines.append("")
    if report["gaps"]:
        lines += [f"- {gap}" for gap in report["gaps"]]
    else:
        lines.append("- None recorded.")
    lines += [
        "",
        "---",
        (
            "_Citations were re-verified against the workspace at render time. "
            "Evidence labels are advisory; conflicting values are candidates for "
            "judgement in context, not proven contradictions._"
        ),
    ]
    return "\n".join(lines) + "\n"


def build_report(workspace: Workspace, report: object) -> dict:
    """Validate, re-verify every citation, and render JSON + Markdown.

    Returns ``{"report": <rendered dict>, "markdown": <str>}``. The
    rendered report always carries per-citation verification results;
    whether unverified citations are acceptable is the caller's
    policy decision (CLI ``--allow-unverified``), visibly recorded in
    ``summary`` either way.
    """
    normalised = validate_report_structure(report)

    claims: list[dict] = []
    for finding in normalised["findings"]:
        claims.extend(finding["citations"])
    for conflict in normalised["conflicts"]:
        claims.extend(conflict["positions"])

    if claims:
        verification_results = verify_citations(workspace, claims)["results"]
    else:
        verification_results = []

    counter = iter(verification_results)

    def attach(citation: dict) -> dict:
        result = next(counter)
        return {
            "doc": citation["doc"],
            "doc_id": result["doc_id"],
            "doc_name": result["doc_name"],
            "page": citation["page"],
            "quote": citation["quote"],
            "verification": _verification_payload(result),
        }

    findings = [
        {
            "id": finding["id"],
            "statement": finding["statement"],
            "status": finding["status"],
            "citations": [attach(c) for c in finding["citations"]],
        }
        for finding in normalised["findings"]
    ]
    conflicts = [
        {
            "topic": conflict["topic"],
            "positions": [{**attach(pos), "claim": pos["claim"]} for pos in conflict["positions"]],
        }
        for conflict in normalised["conflicts"]
    ]

    verified_count = sum(1 for r in verification_results if r["verified"])
    summary = {
        "findings": len(findings),
        "conflicts": len(conflicts),
        "gaps": len(normalised["gaps"]),
        "citations_total": len(verification_results),
        "citations_verified": verified_count,
        "citations_unverified": len(verification_results) - verified_count,
        "all_verified": verified_count == len(verification_results),
    }
    rendered = {
        "title": normalised["title"],
        "question": normalised["question"],
        "findings": findings,
        "conflicts": conflicts,
        "gaps": normalised["gaps"],
        "summary": summary,
    }
    return {"report": rendered, "markdown": _render_markdown(normalised, findings, conflicts)}
