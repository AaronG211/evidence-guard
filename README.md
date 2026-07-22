# Evidence Guard

**A literature-evidence agent that cannot fabricate a citation.**

Evidence Guard searches real scholarly databases (PubMed, OpenAlex), verifies that
every citation it presents actually exists (Crossref / PubMed / OpenAlex), and checks
retraction status before citing. Citation integrity is enforced twice: once in the
system prompt, and again **in code** — the output layer cross-checks every citation
the model emits against the identifiers that actually came back from tools, and
downgrades anything ungrounded to `UNVERIFIED` with an explicit warning.

Built on the DTRC `agent-skeleton` template (Path A — LLM tool loop), deployable
as-is in the AgenticNetwork / A2A system.

---

## 1. What research workflow does it improve?

Literature discovery and **evidence vetting** — the slowest, most error-prone part of
writing a review section, grant background, or journal-club prep:

- *"What does the literature actually say about X?"* → searched across PubMed +
  OpenAlex, synthesized with numbered, verified citations.
- *"Are these references real?"* → every DOI/PMID/title checked against live
  registries. AI-fabricated bibliographies are caught here.
- *"Can I still cite this?"* → retraction status from three sources (OpenAlex /
  Retraction Watch data, Crossref update notices, PubMed publication types).

## 2. Who at WashU would benefit?

- **Graduate students and postdocs** writing literature reviews and qualifying exams.
- **Faculty investigators** preparing grant background/significance sections who
  cannot afford a retracted or nonexistent reference.
- **Librarians and research-integrity staff** auditing reference lists — including
  bibliographies produced by other AI tools.
- **Clinician-researchers** who need evidence summaries with an auditable trail
  (the agent summarizes evidence; it explicitly does not give clinical advice).

## 3. What does it do that a general chatbot would not?

| General chatbot | Evidence Guard |
|---|---|
| May invent plausible-looking citations | Can only cite records returned by live database tools; ungrounded citations are programmatically flagged `UNVERIFIED` |
| No retraction awareness | Checks OpenAlex + Crossref + PubMed retraction signals per paper |
| Confidence is vibes | Returns `confidence` + `confidence_reason`, capped automatically when any citation fails grounding |
| Answers even vague questions | Sets `needs_clarification: true` and asks a focusing question instead of guessing |
| Prose only | Dual-channel A2A output: human-readable answer **and** machine-readable JSON another agent can consume |

## 4. What is it designed to handle well?

Skills (declared in [`agent.card.json`](agent.card.json)):

- **`evidence-guard/literature-search`** — "Find systematic reviews on semaglutide
  for weight loss in adults without diabetes, and check none are retracted."
- **`evidence-guard/verify-citation`** — "Does this DOI exist: 10.1001/jama.2021.3224?" /
  "Is there a real paper titled '…'?" (fuzzy title match with confidence score)
- **`evidence-guard/retraction-check`** — "Has 10.1016/S0140-6736(97)11096-0 been
  retracted?" (yes — the Wakefield 1998 paper; this is one of our live tests)

Designed-for failure cases (all covered by tests):

- Vague query → clarifying question, not a guess.
- Zero search hits → honest "evidence is limited", `results: []`, suggestion to broaden.
- Nonexistent DOI/PMID → `verified: false` with "do not present as real".
- Near-miss title → "possible match — needs human confirmation", never silently accepted.
- Upstream API down → tool returns `{"ok": false, "error": ...}`; the agent reports
  what it could not verify instead of filling the gap from memory.

## 5. What tools, files, APIs, and databases does it use?

Four tools ([`tools.py`](tools.py) / [`tool_schemas.py`](tool_schemas.py)), all
implemented with the Python standard library — **no extra pip dependencies beyond
the template's own**:

| Tool | API | Key needed |
|---|---|---|
| `search_pubmed` | NCBI E-utilities (esearch/esummary) | none |
| `search_openalex` | OpenAlex `/works` | none |
| `verify_citation` | Crossref `/works` (+ PubMed, OpenAlex fallback) | none |
| `check_retraction` | OpenAlex + Crossref update notices + PubMed pub types | none |

The LLM is any OpenAI-compatible Chat Completions endpoint (hosted OpenAI or
self-hosted vLLM) — see Setup.

## 6. Uncertainty, privacy, credentials, limitations

**Uncertainty.** Every response carries `confidence` (`high|medium|low`) with a
stated reason, plus a `limitations` field. "No retraction found" is always reported
as *absence of a flag, not proof* — registries lag recent retractions.

**Anti-hallucination, enforced in code.** [`prompt.py`](prompt.py)'s
`normalize_result()` walks the tool log and enforces four things the prompt alone
cannot guarantee:

1. **Grounding** — a citation is only credible if a tool *attested its existence*.
   Identifiers echoed back by "not found" results deliberately do **not** count
   (so a model that invents a DOI and then dutifully verifies it cannot launder
   the identifier into "verified" — a bypass we found in our own review and now
   regression-test).
2. **Retraction verdicts cannot be suppressed** — if `check_retraction` (or a
   search result flag) marked a paper retracted, the citation is forced to
   `retracted: true` with a warning, whatever the model claimed.
3. **Metadata fidelity** — the citation's title/journal/year are cross-checked
   against the tool record for that identifier; on a gross mismatch the
   registry's metadata replaces the model's, with a warning.
4. **Confidence capping** — any warning caps claimed confidence at `medium`, and
   out-of-contract confidence values are normalized to `low`.

**Privacy.** The only data sent upstream is the search query / identifier itself, to
three public scholarly APIs. No user data is stored. Optional `CONTACT_EMAIL` (for
API polite pools) is the only identifying value, and it is the operator's, not the
end user's. Queries should not contain PHI or confidential data — noted here as an
operating assumption for clinical users.

**Credentials.** The evidence layer needs **zero API keys**. The only secret is the
LLM key, supplied via environment variable (`.env.example`); nothing is committed.

**Limitations.** Coverage is bounded by PubMed/OpenAlex indexing (English-biased;
recent preprints may be missing); the agent reads metadata and abstracts context, not
full text — it cannot judge study quality beyond publication type; retraction data
can lag; it is not a systematic-review tool and says so when asked to be one.

---

## Structured output (what another agent receives)

Every reply is dual-channel: a human-readable message plus this stable JSON
`DataPart` (keys always present, even on model failure):

```json
{
  "answer": "Semaglutide shows sustained weight loss vs placebo [1] ...",
  "citations": [
    {"ref": 1, "doi": "10.1001/jama.2021.3224", "pmid": "33755728",
     "openalex_id": "", "title": "Effect of Continued Weekly Subcutaneous Semaglutide ...",
     "journal": "JAMA", "year": "2021", "source": "pubmed",
     "verified": true, "retracted": false, "grounded_in_tool_results": true}
  ],
  "confidence": "high",
  "confidence_reason": "multiple verified RCTs directly on the question",
  "limitations": "metadata-level synthesis; English-language records",
  "needs_clarification": false,
  "clarification_question": "",
  "tools_used": ["search_pubmed", "check_retraction"],
  "warnings": []
}
```

`confidence` is always exactly one of `high|medium|low`. Two transport details
inherited from the template's A2A executor: the delivered `DataPart` also carries
`response_text` (the human-readable channel) plus `skill_hint` / `chosen_skill` /
`context_id` / `task_id`; and if the LLM call itself fails (bad key, rate limit),
the task fails with a `skeleton_error` artifact shaped
`{status, error, context_id, task_id}` instead of the keys above — consumers
should gate on task state before parsing.

## Setup & deployment

Requires Python ≥ 3.11. This repo **is** the `agent_skeleton` package (template
layout preserved), so deployment is identical to the starter repo:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .

cp .env.example .env          # fill in OPENAI_API_KEY (the only secret)
python -m agent_skeleton.serve check      # schema/function alignment — no network
python -m agent_skeleton.serve serve-a2a  # serve over A2A on port 9110
```

- **`.env` is auto-loaded at startup** (stdlib parser in `config.py`; cwd first,
  then the package dir). Variables already exported in the shell take precedence.
- **Entry point:** Path A tool-loop agent — `python -m agent_skeleton.serve serve-a2a`
  (card: `agent.card.json`, port `9110`, overridable via `AGENT_A2A_HOST` /
  `AGENT_A2A_PORT` / `AGENT_A2A_URL`).
- **Binding:** defaults to `127.0.0.1` (the served app has no auth). For
  AgenticNetwork/container deployment, where other hosts must reach the agent,
  set `AGENT_A2A_HOST=0.0.0.0`.
- **Environment variables:** see [`.env.example`](.env.example). `OPENAI_API_KEY` is
  required (any non-empty placeholder if pointing `OPENAI_BASE_URL` at vLLM);
  `AGENT_MODEL` defaults to `gpt-4o-mini`; `CONTACT_EMAIL` is optional.
- **System binaries / hardware:** none. Evidence tools are stdlib-only.
- **vLLM note (from the template):** launch with `--enable-auto-tool-choice
  --tool-call-parser <parser>` or the model silently stops calling tools.

## Testing

```bash
pip install -e '.[test]'      # pulls pytest (not a runtime dependency)

# Offline (hermetic — validation, grounding/retraction/metadata enforcement,
# network-failure semantics via a mocked HTTP layer):
python -m pytest --pyargs agent_skeleton.tests -q

# Live API smoke tests (real PubMed/OpenAlex/Crossref calls, incl. the
# Wakefield-1998 retraction and a Crossref-only fresh retraction):
RUN_LIVE=1 python -m pytest --pyargs agent_skeleton.tests.test_evidence_tools -q
```

> Note: `--pyargs` matters — running `pytest tests` from the repo root breaks on a
> template-inherited packaging issue (the repo root is itself a package directory).
> Documented with repro steps in [FEEDBACK.md](FEEDBACK.md).

Verified before submission: `serve check` passes, offline suite 31/31, live suite
24/24, the A2A server boots, and `/.well-known/agent-card.json` serves the card.

## Starter-repo feedback

The friction and bugs we hit in `agent-skeleton`, written up with repro steps,
expected vs. actual behavior, and suggested fixes: **[FEEDBACK.md](FEEDBACK.md)**.
Each item is being filed as a GitHub issue on the starter repo; links are added
there as they are filed.

## Files changed vs. the template

Exactly the template's designated "write" zones, plus tests and docs:
`tool_schemas.py`, `tools.py`, `prompt.py`, `agent.card.json`,
`config.py` (name, step cap, safe host default, `.env` loading),
`pyproject.toml` (project name + `test` extra), `tests/test_evidence_tools.py`,
`tests/test_wrapper.py` (demo-tool assertions updated), `.env.example`,
`README.md`, `FEEDBACK.md`. All frozen plumbing (`llm_loop.py`, `executor.py`,
`serve.py`, …) is untouched.

## Team

Aaron Gao (aarongao211@gmail.com), Brian Zhou — WashU DTRC AI Agents for Research
Hackathon, July 2026.
