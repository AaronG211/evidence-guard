"""ZONE 4 — Tool dispatch + tool bodies.  ★ WRITE THE BODIES ★ (dispatch is copy)

Evidence Guard's tools: literature search + citation verification + retraction
checks against live scholarly registries (PubMed, OpenAlex, Crossref).

Design rules kept from the template:
- Each tool takes keyword args named exactly like its schema `properties` and
  returns a JSON-able dict.
- Every failure mode returns {"ok": False, "error": ...} instead of raising, so
  the LLM loop can see the failure and adapt (or report it honestly).

Trust properties of this tool layer:
- All three upstream APIs are free and need NO API key — no credentials to leak.
- The only data sent upstream is the search query / identifier itself; results
  come straight from the registry, so every citation is grounded in a real
  database record.
- Network errors and empty results are first-class results, not crashes.
"""
from __future__ import annotations

import difflib
import inspect
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .tool_schemas import TOOL_SCHEMAS

_TIMEOUT_S = 20
_NCBI = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
_OPENALEX = "https://api.openalex.org"
_CROSSREF = "https://api.crossref.org"


def _contact_email() -> str:
    """Optional polite-pool identification for NCBI / OpenAlex / Crossref."""
    return os.getenv("CONTACT_EMAIL", "").strip()


def _http_get_json(url: str, params: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str | None]:
    """GET a JSON endpoint. Returns (data, None) or (None, error-string)."""
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    email = _contact_email()
    headers = {"User-Agent": f"EvidenceGuard/1.0 ({'mailto:' + email if email else 'research agent'})"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code} from {urllib.parse.urlsplit(url).netloc}"
    except urllib.error.URLError as exc:
        return None, f"network error reaching {urllib.parse.urlsplit(url).netloc}: {exc.reason}"
    except (TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        return None, f"bad response from {urllib.parse.urlsplit(url).netloc}: {type(exc).__name__}"


def normalize_doi(doi: str) -> str:
    """Canonical DOI form: lowercase, no https://doi.org/ prefix, no stray space."""
    doi = (doi or "").strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        if doi.startswith(prefix):
            doi = doi[len(prefix):]
    return doi.strip().rstrip(".")


def _ncbi_params(extra: dict[str, Any]) -> dict[str, Any]:
    params = {"tool": "evidence-guard", **extra}
    if _contact_email():
        params["email"] = _contact_email()
    return params


def _mailto_params(extra: dict[str, Any]) -> dict[str, Any]:
    params = dict(extra)
    if _contact_email():
        params["mailto"] = _contact_email()
    return params


# --- Tool bodies  ★ WRITE THESE ★ ----------------------------------------

def search_pubmed(*, query: str, max_results: int = 5) -> dict[str, Any]:
    """Search PubMed (biomedical literature); returns real records with PMIDs/DOIs."""
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "query is empty — provide search terms"}
    max_results = max(1, min(int(max_results), 20))

    search, err = _http_get_json(
        f"{_NCBI}/esearch.fcgi",
        _ncbi_params({"db": "pubmed", "term": query, "retmax": max_results,
                      "retmode": "json", "sort": "relevance"}),
    )
    if err:
        return {"ok": False, "error": f"PubMed search failed: {err}"}
    es = (search or {}).get("esearchresult", {})
    ids = es.get("idlist", [])
    total = int(es.get("count", 0) or 0)
    if not ids:
        return {"ok": True, "source": "pubmed", "query": query, "total_found": 0, "results": [],
                "note": "No PubMed records matched. Consider broader terms or search_openalex "
                        "for non-biomedical fields."}

    summary, err = _http_get_json(
        f"{_NCBI}/esummary.fcgi",
        _ncbi_params({"db": "pubmed", "id": ",".join(ids), "retmode": "json"}),
    )
    if err:
        return {"ok": False, "error": f"PubMed summary fetch failed: {err}"}

    results = []
    records = (summary or {}).get("result", {})
    for pmid in ids:
        rec = records.get(pmid)
        if not isinstance(rec, dict) or rec.get("error"):
            continue
        doi = next((a.get("value", "") for a in rec.get("articleids", [])
                    if a.get("idtype") == "doi"), "")
        pub_types = [str(t) for t in rec.get("pubtype", [])]
        results.append({
            "pmid": pmid,
            "doi": normalize_doi(doi),
            "title": str(rec.get("title", "")).strip(),
            "journal": rec.get("fulljournalname", ""),
            "year": str(rec.get("pubdate", ""))[:4],
            "authors": [a.get("name", "") for a in rec.get("authors", [])[:3]],
            "publication_types": pub_types,
            "flagged_retracted_by_pubmed": "Retracted Publication" in pub_types,
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        })
    return {"ok": True, "source": "pubmed", "query": query, "total_found": total, "results": results}


def search_openalex(*, query: str, max_results: int = 5) -> dict[str, Any]:
    """Search OpenAlex (all scholarly fields); includes retraction + citation counts."""
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "query is empty — provide search terms"}
    max_results = max(1, min(int(max_results), 20))

    data, err = _http_get_json(
        f"{_OPENALEX}/works",
        _mailto_params({
            "search": query, "per-page": max_results,
            "select": "id,doi,title,publication_year,is_retracted,cited_by_count,"
                      "type,primary_location,authorships",
        }),
    )
    if err:
        return {"ok": False, "error": f"OpenAlex search failed: {err}"}

    results = []
    for rec in (data or {}).get("results", []):
        source = ((rec.get("primary_location") or {}).get("source") or {})
        results.append({
            "openalex_id": str(rec.get("id", "")).rsplit("/", 1)[-1],
            "doi": normalize_doi(rec.get("doi") or ""),
            "title": str(rec.get("title") or "").strip(),
            "journal": source.get("display_name", ""),
            "year": rec.get("publication_year"),
            "authors": [((a.get("author") or {}).get("display_name", ""))
                        for a in rec.get("authorships", [])[:3]],
            "type": rec.get("type", ""),
            "is_retracted": bool(rec.get("is_retracted")),
            "cited_by_count": rec.get("cited_by_count", 0),
        })
    total = int(((data or {}).get("meta") or {}).get("count", len(results)) or 0)
    if not results:
        return {"ok": True, "source": "openalex", "query": query, "total_found": 0, "results": [],
                "note": "No OpenAlex records matched. Try different terms or search_pubmed."}
    return {"ok": True, "source": "openalex", "query": query, "total_found": total, "results": results}


def verify_citation(*, doi: str = "", pmid: str = "", title: str = "") -> dict[str, Any]:
    """Verify a citation EXISTS in a real registry (Crossref/PubMed/OpenAlex).

    'Verified' means the record exists — it does NOT mean the paper supports any
    particular claim. Title-only lookups return a match confidence.
    """
    doi = normalize_doi(doi)
    pmid = (pmid or "").strip()
    title = (title or "").strip()
    if not (doi or pmid or title):
        return {"ok": False, "error": "provide at least one of: doi, pmid, title"}

    checked: list[str] = []

    if doi:
        checked.append("crossref")
        data, _ = _http_get_json(f"{_CROSSREF}/works/{urllib.parse.quote(doi, safe='')}",
                                 _mailto_params({}))
        msg = (data or {}).get("message")
        if isinstance(msg, dict):
            issued = ((msg.get("issued") or {}).get("date-parts") or [[None]])[0][0]
            return {"ok": True, "verified": True, "match": "exact", "source": "crossref",
                    "doi": doi,
                    "title": (msg.get("title") or [""])[0],
                    "journal": (msg.get("container-title") or [""])[0],
                    "year": issued, "type": msg.get("type", ""),
                    "note": "Record exists in Crossref. Existence does not validate any claim "
                            "attributed to it."}
        checked.append("openalex")
        data, _ = _http_get_json(f"{_OPENALEX}/works/doi:{urllib.parse.quote(doi)}",
                                 _mailto_params({"select": "id,doi,title,publication_year,is_retracted"}))
        if isinstance(data, dict) and data.get("id"):
            return {"ok": True, "verified": True, "match": "exact", "source": "openalex",
                    "doi": doi, "title": data.get("title", ""),
                    "year": data.get("publication_year"),
                    "is_retracted": bool(data.get("is_retracted")),
                    "note": "Record exists in OpenAlex (not found in Crossref)."}
        return {"ok": True, "verified": False, "doi": doi, "checked_sources": checked,
                "note": "DOI not found in Crossref or OpenAlex — treat this citation as "
                        "unverified and do not present it as real."}

    if pmid:
        checked.append("pubmed")
        data, err = _http_get_json(f"{_NCBI}/esummary.fcgi",
                                   _ncbi_params({"db": "pubmed", "id": pmid, "retmode": "json"}))
        if err:
            return {"ok": False, "error": f"PubMed lookup failed: {err}"}
        rec = ((data or {}).get("result") or {}).get(pmid)
        if isinstance(rec, dict) and not rec.get("error") and rec.get("title"):
            rec_doi = next((a.get("value", "") for a in rec.get("articleids", [])
                            if a.get("idtype") == "doi"), "")
            return {"ok": True, "verified": True, "match": "exact", "source": "pubmed",
                    "pmid": pmid, "doi": normalize_doi(rec_doi),
                    "title": str(rec.get("title", "")).strip(),
                    "journal": rec.get("fulljournalname", ""),
                    "year": str(rec.get("pubdate", ""))[:4],
                    "flagged_retracted_by_pubmed":
                        "Retracted Publication" in rec.get("pubtype", [])}
        return {"ok": True, "verified": False, "pmid": pmid, "checked_sources": checked,
                "note": "PMID not found in PubMed — treat this citation as unverified."}

    # Title-only: fuzzy match against Crossref's bibliographic search.
    checked.append("crossref")
    data, err = _http_get_json(
        f"{_CROSSREF}/works",
        _mailto_params({"query.bibliographic": title, "rows": 5,
                        "select": "DOI,title,issued,container-title,type"}),
    )
    if err:
        return {"ok": False, "error": f"Crossref title search failed: {err}"}
    items = ((data or {}).get("message") or {}).get("items", [])
    best, best_ratio = None, 0.0
    for item in items:
        cand = (item.get("title") or [""])[0]
        ratio = difflib.SequenceMatcher(None, title.lower(), cand.lower()).ratio()
        if ratio > best_ratio:
            best, best_ratio = item, ratio
    if best and best_ratio >= 0.93:
        issued = ((best.get("issued") or {}).get("date-parts") or [[None]])[0][0]
        return {"ok": True, "verified": True, "match": "high-confidence title match",
                "match_score": round(best_ratio, 3), "source": "crossref",
                "doi": normalize_doi(best.get("DOI", "")),
                "title": (best.get("title") or [""])[0],
                "journal": (best.get("container-title") or [""])[0], "year": issued}
    if best and best_ratio >= 0.75:
        return {"ok": True, "verified": False, "match": "possible match — needs human confirmation",
                "match_score": round(best_ratio, 3),
                "closest_candidate": {"doi": normalize_doi(best.get("DOI", "")),
                                      "title": (best.get("title") or [""])[0]},
                "checked_sources": checked,
                "note": "Similar but not identical title found. Do NOT cite as verified."}
    return {"ok": True, "verified": False, "title": title, "checked_sources": checked,
            "note": "No matching record found — this citation may not exist. "
                    "Treat it as unverified."}


def check_retraction(*, doi: str = "", pmid: str = "") -> dict[str, Any]:
    """Check retraction status across OpenAlex, Crossref, and PubMed."""
    doi = normalize_doi(doi)
    pmid = (pmid or "").strip()
    if not (doi or pmid):
        return {"ok": False, "error": "provide a doi or a pmid"}

    evidence: list[dict[str, Any]] = []
    found_anywhere = False

    ident = f"doi:{urllib.parse.quote(doi)}" if doi else f"pmid:{urllib.parse.quote(pmid)}"
    data, _ = _http_get_json(f"{_OPENALEX}/works/{ident}",
                             _mailto_params({"select": "id,doi,title,is_retracted"}))
    if isinstance(data, dict) and data.get("id"):
        found_anywhere = True
        evidence.append({"source": "openalex", "found": True,
                         "is_retracted": bool(data.get("is_retracted")),
                         "title": data.get("title", "")})
    else:
        evidence.append({"source": "openalex", "found": False})

    if doi:
        data, _ = _http_get_json(f"{_CROSSREF}/works/{urllib.parse.quote(doi, safe='')}",
                                 _mailto_params({}))
        msg = (data or {}).get("message")
        if isinstance(msg, dict):
            found_anywhere = True
            updates = msg.get("update-to", []) or []
            retracted = any("retract" in str(u.get("type", "")).lower()
                            or "retract" in str(u.get("label", "")).lower()
                            for u in updates)
            evidence.append({"source": "crossref", "found": True, "is_retracted": retracted,
                             "update_notices": [u.get("label") or u.get("type") for u in updates]})
        else:
            evidence.append({"source": "crossref", "found": False})

    if pmid:
        data, _ = _http_get_json(f"{_NCBI}/esummary.fcgi",
                                 _ncbi_params({"db": "pubmed", "id": pmid, "retmode": "json"}))
        rec = ((data or {}).get("result") or {}).get(pmid)
        if isinstance(rec, dict) and not rec.get("error") and rec.get("title"):
            found_anywhere = True
            evidence.append({"source": "pubmed", "found": True,
                             "is_retracted": "Retracted Publication" in rec.get("pubtype", [])})
        else:
            evidence.append({"source": "pubmed", "found": False})

    if not found_anywhere:
        return {"ok": True, "verdict": "record_not_found", "doi": doi, "pmid": pmid,
                "evidence": evidence,
                "note": "The identifier was not found in any checked registry — verify the "
                        "citation itself before trusting it."}
    retracted = any(e.get("is_retracted") for e in evidence)
    return {"ok": True,
            "verdict": "retracted" if retracted else "no_retraction_found",
            "doi": doi, "pmid": pmid, "evidence": evidence,
            "note": ("At least one registry flags this work as RETRACTED — do not cite it as "
                     "current evidence." if retracted else
                     "No checked registry flags a retraction. This is strong but not absolute "
                     "evidence — registries can lag recent retractions.")}


# --- Registry (one entry per tool)  ★ EDIT ★ -----------------------------

TOOL_REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    "search_pubmed": search_pubmed,
    "search_openalex": search_openalex,
    "verify_citation": verify_citation,
    "check_retraction": check_retraction,
}


# --- The alignment check -----------------

def validate_tool_registry(
    schemas: list[dict[str, Any]] | None = None,
    registry: dict[str, Callable[..., dict[str, Any]]] | None = None,
) -> None:
    """Fail fast if schemas and functions disagree. Called by serve.create_app.

    For every tool it checks that:
      * the schema `name` has a function (and every function has a schema);
      * every schema property is a keyword parameter of the function;
      * every OPTIONAL property's parameter carries a default (so the model may
        omit it without a TypeError at call time);
      * the function has no required parameter that the schema does not declare.
    A function may declare **kwargs to opt out of the strict parameter checks.

    Raises ValueError listing ALL problems; returns None when everything aligns.
    """
    schemas = TOOL_SCHEMAS if schemas is None else schemas
    registry = TOOL_REGISTRY if registry is None else registry

    problems: list[str] = []
    schema_names: list[str] = []

    for schema in schemas:
        fn_spec = schema.get("function") or {}
        name = str(fn_spec.get("name") or "")
        if not name:
            problems.append("a schema entry is missing function.name")
            continue
        schema_names.append(name)

        params = fn_spec.get("parameters") or {}
        props = set((params.get("properties") or {}).keys())
        required = set(params.get("required") or [])

        fn = registry.get(name)
        if fn is None:
            problems.append(f"[{name}] schema has no function in TOOL_REGISTRY")
            continue

        sig = inspect.signature(fn)
        if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            continue  # function opts out of strict checks via **kwargs

        fn_params = {
            n: p
            for n, p in sig.parameters.items()
            if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
        fn_required = {n for n, p in fn_params.items() if p.default is inspect.Parameter.empty}

        # schema -> function
        for prop in sorted(props):
            if prop not in fn_params:
                problems.append(f"[{name}] schema property '{prop}' is not a parameter of {fn.__name__}()")
        for prop in sorted(props - required):
            if prop in fn_params and fn_params[prop].default is inspect.Parameter.empty:
                problems.append(f"[{name}] optional property '{prop}' must have a default in {fn.__name__}()")
        # function -> schema
        for pname in sorted(fn_params):
            if pname not in props:
                problems.append(f"[{name}] {fn.__name__}() parameter '{pname}' is not declared in the schema")
        for pname in sorted(fn_required):
            if pname not in required:
                problems.append(f"[{name}] {fn.__name__}() requires '{pname}' but the schema does not mark it required")

    for name in registry:
        if name not in schema_names:
            problems.append(f"[{name}] function in TOOL_REGISTRY has no schema in TOOL_SCHEMAS")

    if problems:
        raise ValueError("Tool schema/function alignment failed:\n  - " + "\n  - ".join(problems))
