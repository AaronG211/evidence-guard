"""Evidence Guard tests.

Offline by default (no network): DOI normalization, JSON-fence tolerance, and —
most importantly — the citation-grounding enforcement in normalize_result().

Live smoke tests against the real PubMed/OpenAlex/Crossref APIs run only when
RUN_LIVE=1 is set, so CI and `pytest -q` stay hermetic:

    RUN_LIVE=1 python -m pytest agent_skeleton/tests/test_evidence_tools.py -q
"""
from __future__ import annotations

import json
import os

import pytest

from agent_skeleton.prompt import normalize_result
from agent_skeleton.tools import (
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


def test_normalize_doi_strips_prefixes_and_case():
    for raw in (
        "https://doi.org/10.1001/JAMA.2021.3224",
        "http://dx.doi.org/10.1001/jama.2021.3224",
        "doi:10.1001/jama.2021.3224",
        "  10.1001/jama.2021.3224. ",
    ):
        assert normalize_doi(raw) == "10.1001/jama.2021.3224"


# --- Offline: normalize_result enforces citation grounding ----------------

def _model_output(citations):
    return json.dumps({
        "answer": "Semaglutide shows sustained weight loss [1].",
        "citations": citations,
        "confidence": "high",
        "confidence_reason": "verified RCT evidence",
        "limitations": "English-language records only",
        "needs_clarification": False,
        "clarification_question": "",
        "tools_used": ["search_pubmed"],
    })


_TOOL_LOG = [{
    "name": "search_pubmed",
    "arguments": "{}",
    "result": {"ok": True, "results": [
        {"pmid": "33755728", "doi": "10.1001/jama.2021.3224", "title": "STEP 4 trial"},
    ]},
}]


def test_grounded_citation_stays_verified():
    out = normalize_result(_model_output([
        {"ref": 1, "doi": "https://doi.org/10.1001/JAMA.2021.3224", "title": "STEP 4 trial",
         "verified": True, "retracted": False},
    ]), _TOOL_LOG)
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
    ]), _TOOL_LOG)
    cite = out["citations"][0]
    assert cite["grounded_in_tool_results"] is False
    assert cite["verified"] is False              # model's claim is overridden
    assert out["confidence"] == "medium"          # ungrounded citations cap confidence
    assert any("not returned by any tool" in w for w in out["warnings"])
    assert "UNVERIFIED" in out["response_text"]


def test_malformed_model_json_degrades_gracefully():
    out = normalize_result("plain prose, no JSON", _TOOL_LOG)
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
def test_live_retraction_wakefield():
    out = check_retraction(doi="10.1016/S0140-6736(97)11096-0")
    assert out["ok"] and out["verdict"] == "retracted"


@live
def test_live_retraction_clean_paper():
    out = check_retraction(doi="10.1001/jama.2021.3224")
    assert out["ok"] and out["verdict"] == "no_retraction_found"
