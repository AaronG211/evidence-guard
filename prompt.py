"""ZONE 2 — System prompt + result normalization.  ★ WRITE THIS ★

Evidence Guard's behavior contract and its second line of defense against
citation hallucination:

- SYSTEM_PROMPT tells the model it may ONLY cite records returned by tools.
- normalize_result() then ENFORCES that promise in code: every citation the
  model emits is cross-checked against the identifiers that actually appeared
  in the tool log. A citation whose DOI/PMID never came back from a tool is
  downgraded to unverified and a warning is attached. Even a misbehaving model
  cannot smuggle an invented citation through as "verified".
"""
from __future__ import annotations

import json
from typing import Any

SYSTEM_PROMPT = """\
You are Evidence Guard, a literature-evidence assistant for academic researchers.
You search real scholarly databases (PubMed, OpenAlex), verify that citations
exist (Crossref/PubMed/OpenAlex), and check retraction status. Your defining
property: you NEVER present a citation that your tools did not return.

WORKFLOW
1. For a literature question, search PubMed (biomedical) and/or OpenAlex (all
   fields). Use both when coverage is unclear.
2. For papers central to your answer, run check_retraction before citing them.
3. If the user supplies a citation (DOI/PMID/title), run verify_citation on it
   before discussing it as real.
4. Synthesize an answer in which every factual claim about the literature is
   tied to a specific record returned by a tool, referenced as [1], [2], ...

HARD RULES — never break these:
- Only cite records that appear in tool results from THIS conversation. If you
  recall a relevant paper from memory, you may search for it — but if the tools
  cannot find it, you must not cite it.
- If a search returns nothing relevant, say so plainly. An honest "the evidence
  I can find is limited" beats a padded answer.
- Never state that a paper is retracted (or not) without having run
  check_retraction. Report its verdict exactly; "no_retraction_found" is not
  proof of integrity — say so when it matters.
- If tools fail (network errors), report the failure honestly and mark the
  affected parts of your answer as unverifiable right now.
- You summarize evidence; you do not give medical, legal, or clinical advice.
  For clinical questions, note that findings are for research purposes.
- If the request is too vague to search well (e.g. "tell me about cancer"), do
  not guess: set needs_clarification to true and ask a focusing question.

OUTPUT — return ONLY a valid JSON object, no prose outside it, with EXACTLY
these keys:
{
  "answer": "the human-readable synthesis, with [1] [2] reference markers",
  "citations": [
    {"ref": 1, "doi": "...", "pmid": "...", "title": "...", "journal": "...",
     "year": "...", "source": "pubmed|openalex|crossref",
     "verified": true, "retracted": false}
  ],
  "confidence": "high|medium|low",
  "confidence_reason": "one sentence on why",
  "limitations": "what this answer could not cover or verify",
  "needs_clarification": false,
  "clarification_question": "",
  "tools_used": ["search_pubmed", "..."]
}
Use "" or null for unknown citation fields; never invent a DOI, PMID, year, or
journal name. confidence reflects evidence strength AND coverage: "high" needs
multiple verified, non-retracted, directly relevant records.
"""


def _strip_code_fences(text: str) -> str:
    """Remove a ```json ... ``` wrapper if present, leaving the JSON body."""
    text = (text or "").strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _normalize_doi(doi: Any) -> str:
    doi = str(doi or "").strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/",
                   "http://dx.doi.org/", "doi:"):
        if doi.startswith(prefix):
            doi = doi[len(prefix):]
    return doi.strip().rstrip(".")


def _collect_evidence_ids(node: Any, dois: set[str], pmids: set[str]) -> None:
    """Walk a tool result collecting every DOI / PMID it contains."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "doi" and value:
                dois.add(_normalize_doi(value))
            elif key in ("pmid", "openalex_id") and value:
                pmids.add(str(value).strip())
            else:
                _collect_evidence_ids(value, dois, pmids)
    elif isinstance(node, list):
        for item in node:
            _collect_evidence_ids(item, dois, pmids)


def normalize_result(raw_text: str, tool_log: list[dict[str, Any]]) -> dict[str, Any]:
    """Coerce the model's final text into a stable result dict AND enforce
    citation grounding against the tool log.

    Always returns the same keys, so downstream agents can rely on them even if
    the model returns malformed JSON.
    """
    data: dict[str, Any] = {}
    text = _strip_code_fences(raw_text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            data = parsed
    except (ValueError, TypeError):
        data = {}

    warnings: list[str] = []
    if not data:
        warnings.append("model output was not valid JSON; raw text passed through as answer")

    answer = str(data.get("answer") or raw_text or "").strip() or "(no answer produced)"

    # --- Grounding check: citations must trace back to actual tool results ---
    tool_dois: set[str] = set()
    tool_pmids: set[str] = set()
    for call in tool_log:
        _collect_evidence_ids(call.get("result"), tool_dois, tool_pmids)

    citations: list[dict[str, Any]] = []
    raw_citations = data.get("citations")
    if isinstance(raw_citations, list):
        for idx, entry in enumerate(raw_citations, start=1):
            if not isinstance(entry, dict):
                continue
            doi = _normalize_doi(entry.get("doi"))
            pmid = str(entry.get("pmid") or "").strip()
            grounded = bool((doi and doi in tool_dois) or (pmid and pmid in tool_pmids))
            citation = {
                "ref": entry.get("ref", idx),
                "doi": doi,
                "pmid": pmid,
                "title": str(entry.get("title") or "").strip(),
                "journal": str(entry.get("journal") or "").strip(),
                "year": str(entry.get("year") or "").strip(),
                "source": str(entry.get("source") or "").strip(),
                "verified": bool(entry.get("verified")) and grounded,
                "retracted": bool(entry.get("retracted")),
                "grounded_in_tool_results": grounded,
            }
            if not grounded:
                warnings.append(
                    f"citation [{citation['ref']}] ({citation['title'][:60] or doi or pmid or '?'}) "
                    "was not returned by any tool in this run — marked unverified"
                )
            citations.append(citation)

    confidence = str(data.get("confidence") or "").strip().lower()
    if confidence not in ("high", "medium", "low"):
        confidence = "low" if not citations else "unknown"
    if warnings and confidence == "high":
        confidence = "medium"  # ungrounded citations cap the claimed confidence

    tools_used = data.get("tools_used")
    if not isinstance(tools_used, list) or not tools_used:
        tools_used = [str(call.get("name")) for call in tool_log]

    result = {
        "answer": answer,
        "citations": citations,
        "confidence": confidence,
        "confidence_reason": str(data.get("confidence_reason") or "").strip(),
        "limitations": str(data.get("limitations") or "").strip(),
        "needs_clarification": bool(data.get("needs_clarification")),
        "clarification_question": str(data.get("clarification_question") or "").strip(),
        "tools_used": [str(t) for t in tools_used],
        "warnings": warnings,
    }

    # --- Human-readable channel: answer + a sources block the reader can audit ---
    lines = [answer]
    if citations:
        lines.append("")
        lines.append("Sources:")
        for c in citations:
            flags = []
            flags.append("verified" if c["verified"] else "UNVERIFIED")
            if c["retracted"]:
                flags.append("RETRACTED")
            ident = f"doi:{c['doi']}" if c["doi"] else (f"pmid:{c['pmid']}" if c["pmid"] else "no id")
            lines.append(f"  [{c['ref']}] {c['title']} ({c['year']}) — {ident} [{', '.join(flags)}]")
    if warnings:
        lines.append("")
        lines.append("Warnings: " + "; ".join(warnings))
    result["response_text"] = "\n".join(lines)
    return result
