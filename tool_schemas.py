"""ZONE 1 — Tool schemas.  ★ WRITE THIS ★

Evidence Guard's four tools, in OpenAI Chat Completions shape. Each schema must
stay aligned with its function in tools.py — `python -m agent_skeleton.serve
check` enforces this before you ever serve.
"""
from __future__ import annotations

from typing import Any

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_pubmed",
            "description": (
                "Search PubMed for biomedical/clinical literature. Returns real records "
                "with PMID, DOI, title, journal, year, authors, and publication types "
                "(e.g. Meta-Analysis, Randomized Controlled Trial). Also flags records "
                "PubMed marks as retracted. Use for any biomedical, clinical, or life-"
                "science question."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "PubMed search terms (supports field tags like "
                                       "'semaglutide AND weight loss').",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "How many records to return (1-20, default 5).",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_openalex",
            "description": (
                "Search OpenAlex, which covers ALL scholarly fields (social science, "
                "engineering, humanities, CS — not just biomedicine). Returns real "
                "records with DOI, title, journal, year, citation counts, and an "
                "is_retracted flag. Use alongside search_pubmed for broad coverage, or "
                "alone for non-biomedical topics."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Free-text search terms.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "How many records to return (1-20, default 5).",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verify_citation",
            "description": (
                "Verify that a citation actually EXISTS in a scholarly registry "
                "(Crossref, PubMed, or OpenAlex). Give a DOI or PMID for an exact "
                "check, or a title for a fuzzy match with a confidence score. "
                "'verified: true' means the record exists — it does NOT mean the paper "
                "supports any particular claim. Use this before presenting any citation "
                "the user supplied or that did not come from a search tool."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "doi": {
                        "type": "string",
                        "description": "The DOI to verify (with or without the "
                                       "https://doi.org/ prefix).",
                    },
                    "pmid": {
                        "type": "string",
                        "description": "The PubMed ID to verify.",
                    },
                    "title": {
                        "type": "string",
                        "description": "Paper title for fuzzy lookup when no DOI/PMID "
                                       "is known.",
                    },
                },
                "required": [],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_retraction",
            "description": (
                "Check whether a paper has been RETRACTED, using OpenAlex (which "
                "incorporates Retraction Watch data), Crossref update notices, and "
                "PubMed publication types. Returns a verdict (retracted / "
                "no_retraction_found / record_not_found) with per-source evidence. Run "
                "this on papers that are central to an answer."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "doi": {
                        "type": "string",
                        "description": "The paper's DOI.",
                    },
                    "pmid": {
                        "type": "string",
                        "description": "The paper's PubMed ID (alternative to DOI).",
                    },
                },
                "required": [],
                "additionalProperties": False,
            },
        },
    },
]
