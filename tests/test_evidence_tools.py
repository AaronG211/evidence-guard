"""Evidence Guard tests.

Offline by default (no network): input validation, DOI normalization, the
citation-grounding / retraction / metadata enforcement in normalize_result(),
and network-failure semantics (via a monkeypatched HTTP layer).

Live smoke tests against the real PubMed/OpenAlex/Crossref APIs run only when
RUN_LIVE=1 is set, so CI and plain pytest stay hermetic:

    RUN_LIVE=1 python -m pytest --pyargs agent_skeleton.tests.test_evidence_tools -q
"""
from __future__ import annotations

import json
import os

import pytest

import agent_skeleton.tools as tools_mod
from agent_skeleton.prompt import normalize_result
from agent_skeleton.tools import (
    _clamp_max_results,
    check_retraction,
    normalize_doi,
    search_openalex,
    search_pubmed,
    verify_citation,
)

live = pytest.mark.skipif(os.getenv("RUN_LIVE") != "1", reason="set RUN_LIVE=1 for network tests")


# --- Offline: input validation is graceful, never a crash -----------------

def test_empty_inputs_return_tool_errors():
    assert search_pubmed(query="")["ok"] is False
    assert search_openalex(query="  ")["ok"] is False
    assert verify_citation()["ok"] is False
    assert check_retraction()["ok"] is False


def test_clamp_max_results_never_raises():
    assert _clamp_max_results("abc") == 5     # model sent garbage
    assert _clamp_max_results(None) == 5      # model sent JSON null
    assert _clamp_max_results("10") == 10
    assert _clamp_max_results(10**9) == 20
    assert _clamp_max_results(-5) == 1


def test_normalize_doi_strips_prefixes_and_case():
    for raw in (
        "https://doi.org/10.1001/JAMA.2021.3224",
        "http://dx.doi.org/10.1001/jama.2021.3224",
        "doi:10.1001/jama.2021.3224",
        "  10.1001/jama.2021.3224. ",
    ):
        assert normalize_doi(raw) == "10.1001/jama.2021.3224"


# --- Offline: network failures are lookup failures, never "not found" ------

def _down(monkeypatch):
    monkeypatch.setattr(tools_mod, "_http_get_json",
                        lambda url, params=None: (None, "network error reaching host: refused"))


def test_outage_is_not_treated_as_nonexistence(monkeypatch):
    _down(monkeypatch)
    v = verify_citation(doi="10.1016/S0140-6736(97)11096-0")
    assert v["ok"] is False and "verified" not in v          # lookup failure, no verdict
    r = check_retraction(doi="10.1016/S0140-6736(97)11096-0")
    assert r["ok"] is False and "verdict" not in r
    assert search_pubmed(query="aspirin")["ok"] is False
    assert search_openalex(query="aspirin")["ok"] is False
    t = verify_citation(title="Some Paper Title")
    assert t["ok"] is False


def test_definitive_404_still_means_not_found(monkeypatch):
    monkeypatch.setattr(tools_mod, "_http_get_json",
                        lambda url, params=None: (None, "HTTP 404 from api.crossref.org"))
    v = verify_citation(doi="10.9999/does.not.exist")
    assert v["ok"] is True and v["verified"] is False


def test_zero_hit_search_is_ok_with_empty_results(monkeypatch):
    def fake(url, params=None):
        return {"esearchresult": {"count": "0", "idlist": []}}, None
    monkeypatch.setattr(tools_mod, "_http_get_json", fake)
    out = search_pubmed(query="zxqv nonexistent topic")
    assert out["ok"] is True and out["results"] == [] and out["total_found"] == 0


def test_near_miss_title_reports_possible_match(monkeypatch):
    def fake(url, params=None):
        if "api.crossref.org/works" in url:
            return {"message": {"items": [{
                "DOI": "10.1/close.but.not.equal",
                "title": ["Effects of Mindfulness Training on Anxiety in College Students"],
                "issued": {"date-parts": [[2020]]},
                "container-title": ["J Anxiety"],
            }]}}, None
        if "esearch" in url:
            return {"esearchresult": {"count": "0", "idlist": []}}, None
        return None, "HTTP 404 from host"
    monkeypatch.setattr(tools_mod, "_http_get_json", fake)
    out = verify_citation(title="Effect of Mindfulness Training on Anxiety in Graduate Students")
    assert out["ok"] is True and out["verified"] is False
    assert "possible match" in out["match"]
    assert out["closest_candidate"]["doi"] == "10.1/close.but.not.equal"


# --- Offline: normalize_result enforcement --------------------------------

def _model_output(citations, confidence="high"):
    return json.dumps({
        "answer": "Semaglutide shows sustained weight loss [1].",
        "citations": citations,
        "confidence": confidence,
        "confidence_reason": "verified RCT evidence",
        "limitations": "English-language records only",
        "needs_clarification": False,
        "clarification_question": "",
        "tools_used": ["search_pubmed"],
    })


_SEARCH_LOG = [{
    "name": "search_pubmed",
    "arguments": "{}",
    "result": {"ok": True, "results": [
        {"pmid": "33755728", "doi": "10.1001/jama.2021.3224",
         "title": "Effect of Continued Weekly Subcutaneous Semaglutide vs Placebo on Weight Loss Maintenance",
         "journal": "JAMA", "year": "2021"},
    ]},
}]


def test_grounded_citation_stays_verified():
    out = normalize_result(_model_output([
        {"ref": 1, "doi": "https://doi.org/10.1001/JAMA.2021.3224",
         "title": "Effect of Continued Weekly Subcutaneous Semaglutide vs Placebo on Weight Loss Maintenance",
         "verified": True, "retracted": False},
    ]), _SEARCH_LOG)
    cite = out["citations"][0]
    assert cite["grounded_in_tool_results"] is True
    assert cite["verified"] is True
    assert out["confidence"] == "high"
    assert out["warnings"] == []
    assert "Sources:" in out["response_text"]


def test_fabricated_citation_is_downgraded_and_flagged():
    out = normalize_result(_model_output([
        {"ref": 1, "doi": "10.9999/does.not.exist", "title": "Invented paper",
         "verified": True, "retracted": False},
    ]), _SEARCH_LOG)
    cite = out["citations"][0]
    assert cite["grounded_in_tool_results"] is False
    assert cite["verified"] is False              # model's claim is overridden
    assert out["confidence"] == "medium"          # ungrounded citations cap confidence
    assert any("could not be matched" in w for w in out["warnings"])
    assert "UNVERIFIED" in out["response_text"]


def test_not_found_echo_does_not_ground_a_fabricated_doi():
    """Regression: verify_citation echoes the queried DOI in its 'not found'
    result; that echo must NOT count as grounding. (The exact bypass found in
    review: model invents a DOI, dutifully verifies it, verify says no — the
    echoed identifier used to launder the citation to 'verified'.)"""
    fake_doi = "10.9999/totally.invented.2026"
    log = [{
        "name": "verify_citation", "arguments": "{}",
        "result": {"ok": True, "verified": False, "doi": fake_doi,
                   "checked_sources": ["crossref", "openalex"],
                   "note": "DOI not found..."},
    }, {
        "name": "check_retraction", "arguments": "{}",
        "result": {"ok": True, "verdict": "record_not_found", "doi": fake_doi,
                   "pmid": "", "evidence": []},
    }]
    out = normalize_result(_model_output([
        {"ref": 1, "doi": fake_doi, "title": "Invented paper", "verified": True},
    ]), log)
    cite = out["citations"][0]
    assert cite["grounded_in_tool_results"] is False
    assert cite["verified"] is False
    assert out["confidence"] == "medium"
    assert any("could not be matched" in w for w in out["warnings"])


def test_model_cannot_suppress_a_tool_reported_retraction():
    """Regression: the tool log's retraction verdict overrides the model."""
    doi = "10.1016/s0140-6736(97)11096-0"
    log = [{
        "name": "check_retraction", "arguments": "{}",
        "result": {"ok": True, "verdict": "retracted", "doi": doi, "pmid": "",
                   "evidence": [{"source": "openalex", "found": True, "is_retracted": True}]},
    }]
    out = normalize_result(_model_output([
        {"ref": 1, "doi": doi, "title": "Ileal-lymphoid-nodular hyperplasia...",
         "verified": True, "retracted": False},   # model lies by omission
    ]), log)
    cite = out["citations"][0]
    assert cite["retracted"] is True              # forced from the tool log
    assert any("RETRACTED" in w and "corrected" in w for w in out["warnings"])
    assert "RETRACTED" in out["response_text"]
    assert out["confidence"] == "medium"          # capped by the warning


def test_fabricated_metadata_on_real_doi_is_replaced():
    """Regression: a real DOI cannot carry an invented title/journal/year."""
    out = normalize_result(_model_output([
        {"ref": 1, "doi": "10.1001/jama.2021.3224",
         "title": "Homeopathy Superior to Chemotherapy: a Definitive Trial",
         "journal": "The Lancet Homeopathy", "year": "2019", "verified": True},
    ]), _SEARCH_LOG)
    cite = out["citations"][0]
    assert cite["title"].startswith("Effect of Continued Weekly")   # registry wins
    assert cite["journal"] == "JAMA" and cite["year"] == "2021"
    assert any("replaced with the registry's metadata" in w for w in out["warnings"])


def test_doiless_openalex_record_grounds_via_openalex_id():
    """Regression: works with no DOI (common on OpenAlex) must be groundable."""
    log = [{
        "name": "search_openalex", "arguments": "{}",
        "result": {"ok": True, "results": [
            {"openalex_id": "W589943742", "doi": "",
             "title": "Science and Ideology: A Comparative History", "year": 2015},
        ]},
    }]
    out = normalize_result(_model_output([
        {"ref": 1, "doi": "", "pmid": "", "openalex_id": "W589943742",
         "title": "Science and Ideology: A Comparative History", "verified": True},
    ]), log)
    cite = out["citations"][0]
    assert cite["grounded_in_tool_results"] is True
    assert cite["verified"] is True
    assert out["warnings"] == []


def test_out_of_contract_confidence_maps_to_low_with_warning():
    out = normalize_result(_model_output([], confidence="certain"), [])
    assert out["confidence"] == "low"             # stays inside high|medium|low
    assert any("out-of-contract confidence" in w for w in out["warnings"])


def test_needs_clarification_passthrough():
    payload = json.loads(_model_output([]))
    payload.update(needs_clarification=True,
                   clarification_question="Which cancer type and outcome do you mean?")
    out = normalize_result(json.dumps(payload), [])
    assert out["needs_clarification"] is True
    assert out["clarification_question"].startswith("Which cancer")


def test_malformed_model_json_degrades_gracefully():
    out = normalize_result("plain prose, no JSON", _SEARCH_LOG)
    assert out["answer"] == "plain prose, no JSON"
    assert out["citations"] == []
    assert out["tools_used"] == ["search_pubmed"]
    assert any("not valid JSON" in w for w in out["warnings"])
    for key in ("confidence", "limitations", "needs_clarification", "response_text"):
        assert key in out


def test_json_fences_are_tolerated():
    fenced = "```json\n" + _model_output([]) + "\n```"
    out = normalize_result(fenced, [])
    assert out["answer"].startswith("Semaglutide")
    assert out["warnings"] == []


# --- Live smoke tests (RUN_LIVE=1) ----------------------------------------

@live
def test_live_search_pubmed():
    out = search_pubmed(query="semaglutide weight loss", max_results=3)
    assert out["ok"] and out["total_found"] > 0
    first = out["results"][0]
    assert first["pmid"] and first["title"]


@live
def test_live_search_openalex():
    out = search_openalex(query="machine learning protein folding", max_results=3)
    assert out["ok"] and out["results"]
    assert out["results"][0]["title"]


@live
def test_live_verify_real_and_fake_doi():
    real = verify_citation(doi="10.1001/jama.2021.3224")
    assert real["ok"] and real["verified"] is True
    fake = verify_citation(doi="10.99999/agentic.hackathon.fake.2026")
    assert fake["ok"] and fake["verified"] is False


@live
def test_live_verify_truncated_title_from_agent_card():
    """The agent card's own showcase example: a title pasted without its
    subtitle must still resolve (via containment scoring / PubMed fallback)."""
    out = verify_citation(title="Effect of continued weekly subcutaneous semaglutide "
                                "vs placebo on weight loss maintenance")
    assert out["ok"] and out["verified"] is True
    assert out["doi"] == "10.1001/jama.2021.3224"


@live
def test_live_retraction_wakefield():
    out = check_retraction(doi="10.1016/S0140-6736(97)11096-0")
    assert out["ok"] and out["verdict"] == "retracted"


@live
def test_live_retraction_visible_only_via_crossref():
    """Regression for the update-to/updated-by bug: this 2018 paper's 2026
    retraction is (as of writing) flagged by Crossref's updated-by notice but
    not yet by OpenAlex — the agent must still say 'retracted'."""
    out = check_retraction(doi="10.3390/coatings8030111")
    assert out["ok"] and out["verdict"] == "retracted"


@live
def test_live_retraction_clean_paper():
    out = check_retraction(doi="10.1001/jama.2021.3224")
    assert out["ok"] and out["verdict"] == "no_retraction_found"
