"""ZONE 2 — System prompt + result normalization.  ★ WRITE THIS ★

Evidence Guard's behavior contract and its second line of defense against
citation hallucination:

- SYSTEM_PROMPT tells the model it may ONLY cite records returned by tools.
- normalize_result() then ENFORCES that promise in code:
    * identifiers are harvested ONLY from tool results that attest existence
      (a "not found" / "record_not_found" result echoing the queried id does
      NOT count — so verifying a fabricated DOI cannot launder it);
    * a citation whose identifier no tool attested is downgraded to unverified
      with a warning, and the answer's confidence is capped;
    * retraction verdicts in the tool log override the model's claims — a
      paper the tools flagged as retracted is always shown RETRACTED;
    * citation metadata (title/journal/year) is cross-checked against the tool
      record for that identifier; on a gross mismatch the registry's metadata
      replaces the model's, with a warning.
"""
from __future__ import annotations

import difflib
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
- A verify_citation result with verified:false, or a check_retraction verdict
  of record_not_found, means that identifier does NOT correspond to a known
  record: never cite it, and tell the user it could not be verified.
- If a search returns nothing relevant, say so plainly. An honest "the evidence
  I can find is limited" beats a padded answer.
- Never state that a paper is retracted (or not) without having run
  check_retraction. Report its verdict exactly; "no_retraction_found" is not
  proof of integrity — say so when it matters.
- If a tool fails ({"ok": false}), that is a lookup failure, NOT evidence about
  the citation or topic. Report the failure honestly and mark the affected
  parts of your answer as unverifiable right now.
- Copy citation metadata (title, journal, year) EXACTLY from tool results;
  never merge details from memory into a tool-returned record.
- You summarize evidence; you do not give medical, legal, or clinical advice.
  For clinical questions, note that findings are for research purposes.
- If the request is too vague to search well (e.g. "tell me about cancer"), do
  not guess: set needs_clarification to true and ask a focusing question.

OUTPUT — return ONLY a valid JSON object, no prose outside it, with EXACTLY
these keys:
{
  "answer": "the human-readable synthesis, with [1] [2] reference markers",
  "citations": [
    {"ref": 1, "doi": "...", "pmid": "...", "openalex_id": "...",
     "title": "...", "journal": "...", "year": "...",
     "source": "pubmed|openalex|crossref",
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
journal name. For OpenAlex works without a DOI, include the openalex_id (e.g.
"W2117847125") so the citation can be traced. confidence reflects evidence
strength AND coverage: "high" needs multiple verified, non-retracted, directly
relevant records.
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


def _attests_existence(result: Any) -> bool:
    """Does this tool result actually attest that its record(s) exist?

    Guards the grounding check against identifier echo: verify_citation and
    check_retraction repeat the *queried* identifier in their result even when
    the record was NOT found — those results must not ground a citation.
    """
    if not isinstance(result, dict) or result.get("ok") is False:
        return False
    if "verified" in result and not result.get("verified"):
        return False
    if result.get("verdict") == "record_not_found":
        return False
    return True


def _register(records: dict[str, dict[str, Any]], retracted: dict[str, bool],
              entry: dict[str, Any], is_retracted: bool) -> None:
    """Index one attested record under each identifier it carries."""
    ids = []
    doi = _normalize_doi(entry.get("doi"))
    if doi:
        ids.append(doi)
    for key in ("pmid", "openalex_id"):
        value = str(entry.get(key) or "").strip()
        if value:
            ids.append(value)
    if not ids:
        return
    meta = {
        "title": str(entry.get("title") or "").strip(),
        "journal": str(entry.get("journal") or "").strip(),
        "year": str(entry.get("year") or "").strip(),
    }
    for ident in ids:
        existing = records.setdefault(ident, meta)
        if existing is not meta:  # keep the first non-empty metadata seen
            for k, v in meta.items():
                if v and not existing.get(k):
                    existing[k] = v
        retracted[ident] = retracted.get(ident, False) or is_retracted


def _harvest_tool_log(tool_log: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, bool]]:
    """Build {identifier: metadata} and {identifier: retracted?} from every tool
    result that attests existence."""
    records: dict[str, dict[str, Any]] = {}
    retracted: dict[str, bool] = {}
    for call in tool_log:
        result = call.get("result")
        if not _attests_existence(result):
            continue
        # Search tools: a list of records.
        for entry in result.get("results", []) or []:
            if isinstance(entry, dict):
                flag = bool(entry.get("is_retracted")) or bool(entry.get("flagged_retracted_by_pubmed"))
                _register(records, retracted, entry, flag)
        # verify_citation success: the result itself is the record.
        if result.get("verified"):
            flag = bool(result.get("is_retracted")) or bool(result.get("flagged_retracted_by_pubmed"))
            _register(records, retracted, result, flag)
        # check_retraction on an existing record: verdict covers its identifiers.
        if result.get("verdict") in ("retracted", "no_retraction_found"):
            _register(records, retracted, result, result.get("verdict") == "retracted")
    return records, retracted


def normalize_result(raw_text: str, tool_log: list[dict[str, Any]]) -> dict[str, Any]:
    """Coerce the model's final text into a stable result dict AND enforce
    citation grounding, retraction verdicts, and metadata fidelity against the
    tool log. Always returns the same keys, even if the model returns malformed
    JSON."""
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

    records, log_retracted = _harvest_tool_log(tool_log)

    citations: list[dict[str, Any]] = []
    raw_citations = data.get("citations")
    if isinstance(raw_citations, list):
        for idx, entry in enumerate(raw_citations, start=1):
            if not isinstance(entry, dict):
                continue
            doi = _normalize_doi(entry.get("doi"))
            pmid = str(entry.get("pmid") or "").strip()
            openalex_id = str(entry.get("openalex_id") or "").strip()
            ident = next((i for i in (doi, pmid, openalex_id) if i and i in records), "")
            grounded = bool(ident)

            citation = {
                "ref": entry.get("ref", idx),
                "doi": doi,
                "pmid": pmid,
                "openalex_id": openalex_id,
                "title": str(entry.get("title") or "").strip(),
                "journal": str(entry.get("journal") or "").strip(),
                "year": str(entry.get("year") or "").strip(),
                "source": str(entry.get("source") or "").strip(),
                "verified": bool(entry.get("verified")) and grounded,
                "retracted": bool(entry.get("retracted")),
                "grounded_in_tool_results": grounded,
            }
            label = citation["title"][:60] or doi or pmid or openalex_id or "?"

            if grounded:
                record = records[ident]
                # Metadata fidelity: the registry's record wins over the model's.
                if record["title"]:
                    if not citation["title"]:
                        citation["title"] = record["title"]
                    elif difflib.SequenceMatcher(
                            None, citation["title"].lower(), record["title"].lower()).ratio() < 0.6:
                        warnings.append(
                            f"citation [{citation['ref']}] title did not match the tool record for "
                            f"{ident} — replaced with the registry's metadata"
                        )
                        citation["title"] = record["title"]
                        citation["journal"] = record["journal"] or citation["journal"]
                        citation["year"] = record["year"] or citation["year"]
                for field in ("journal", "year"):
                    if not citation[field] and record[field]:
                        citation[field] = record[field]
                # Retraction enforcement: the tool log's verdict cannot be suppressed.
                if log_retracted.get(ident) and not citation["retracted"]:
                    citation["retracted"] = True
                    warnings.append(
                        f"citation [{citation['ref']}] ({label}) is flagged RETRACTED in tool "
                        "results but the model omitted the flag — corrected"
                    )
            else:
                warnings.append(
                    f"citation [{citation['ref']}] ({label}) could not be matched to any record "
                    "attested by a tool in this run — marked unverified"
                )
            citations.append(citation)

    confidence = str(data.get("confidence") or "").strip().lower()
    if confidence not in ("high", "medium", "low"):
        if data.get("confidence"):
            warnings.append(
                f"model emitted out-of-contract confidence {str(data.get('confidence'))!r} — set to low"
            )
        confidence = "low"
    if warnings and confidence == "high":
        confidence = "medium"  # grounding/retraction/metadata warnings cap the claimed confidence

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
            flags = ["verified" if c["verified"] else "UNVERIFIED"]
            if c["retracted"]:
                flags.append("RETRACTED")
            ident = (f"doi:{c['doi']}" if c["doi"]
                     else f"pmid:{c['pmid']}" if c["pmid"]
                     else f"openalex:{c['openalex_id']}" if c["openalex_id"]
                     else "no id")
            lines.append(f"  [{c['ref']}] {c['title']} ({c['year']}) — {ident} [{', '.join(flags)}]")
    if warnings:
        lines.append("")
        lines.append("Warnings: " + "; ".join(warnings))
    result["response_text"] = "\n".join(lines)
    return result
