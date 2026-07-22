# Starter-repo feedback — `agent-skeleton`

Friction and defects we hit while building Evidence Guard on the template, written
up per the rubric: repro steps, expected vs. actual behavior, environment, and a
suggested fix. Each item is (to be) filed as a GitHub issue on the starter repo —
links below as they are filed.

**Environment for all reports:** macOS (Darwin 25.5.0), Python 3.13.9,
fresh `python -m venv` + `pip install -e .`, a2a-sdk 0.3.2 (the pinned version).

---

## 1. The documented pytest commands cannot work on a fresh clone (blocking)

**Severity:** high — the repo's own test instructions fail for every new cohort.
**Issue link:** *(to file)*

**Repro:**
```bash
git clone <starter-repo> agent-skeleton && cd agent-skeleton
python -m venv .venv && source .venv/bin/activate && pip install -e . && pip install pytest
# Command as documented in README.md / CLAUDE.md §7:
python -m pytest agent_skeleton/tests -q
# -> ERROR: file or directory not found: agent_skeleton/tests
# The obvious alternative:
python -m pytest tests -q
# -> every test errors during collection:
#    ImportError: attempted relative import with no known parent package
```

**Expected:** the documented command runs the engine tests on a fresh clone.

**Actual:** two failures with different causes.
- `agent_skeleton/tests` does not exist: the clone directory is `agent-skeleton`
  (hyphen); the docs assume a directory literally named `agent_skeleton`.
- `pytest tests` breaks because the repo root is itself the package directory
  (it contains `__init__.py`, mapped via `package-dir agent_skeleton = "."`).
  pytest's default import mode walks up from `tests/` looking for the package
  boundary, reaches the hyphenated root dir, and derives an invalid module name —
  collection dies importing the root `__init__.py` as a top-level module.

**Workaround (what we use):** run the tests through the installed package name:
```bash
python -m pytest --pyargs agent_skeleton.tests -q
```

**Suggested fix:** document the `--pyargs` form in README/CLAUDE/cheatsheet (and
optionally add `[tool.pytest.ini_options]` to `pyproject.toml` so bare `pytest`
does the right thing). Alternatively restructure so the repo root is not itself
the import package (`src/agent_skeleton/` layout), which removes the trap entirely.

---

## 2. Hitting `MAX_TOOL_STEPS` fails silently as "(no answer produced)" (real defect)

**Severity:** medium-high — misdiagnosed as "the model is broken"; the default of
4 steps makes it easy to hit for any multi-tool agent.
**Issue link:** *(to file)*

**Repro (deterministic, no network/LLM key — mock the client):**
```python
from unittest.mock import MagicMock, patch
from agent_skeleton import llm_loop

def resp():  # a response that always asks for another tool call
    r = MagicMock()
    c = MagicMock(); c.function.name = "t"; c.function.arguments = "{}"; c.id = "1"
    r.choices[0].message.tool_calls = [c]; r.choices[0].message.content = None
    return r

client = MagicMock(); client.chat.completions.create.side_effect = lambda **kw: resp()
with patch.object(llm_loop, "build_openai_client", return_value=client):
    final_text, log = llm_loop.run_tool_loop(
        model="m", system_prompt="s", user_payload={},
        tool_schemas=[{"type": "function", "function": {"name": "t", "parameters": {}}}],
        dispatch=lambda n, a: {"ok": True}, max_steps=2)
print(repr(final_text))  # -> ''
```

**Expected:** the caller can tell the loop was truncated at the step cap (e.g. a
`truncated: true` flag in the result, or a final no-tools model turn to force a
summary answer).

**Actual:** `run_tool_loop` returns `final_text=''`; `normalize_result` turns that
into `"(no answer produced)"`. Nothing anywhere records that the step cap was the
cause — the failure is indistinguishable from a broken model or prompt.

**Suggested fix:** when the loop exits with the last response still containing
`tool_calls`, either (a) make one final model call without `tools` to force a
best-effort answer, or (b) return a third element / sentinel so `normalize_result`
can surface `warnings: ["tool loop truncated at MAX_TOOL_STEPS"]`. Also consider
raising the default of 4 — search + verify + retraction-check workflows exceed it
immediately (we raised it to 8 in `config.py`).

---

## 3. Template defaults are unauthenticated on all interfaces (security hardening)

**Severity:** medium — safe on a laptop, a foot-gun the moment a cohort member runs
it on a lab workstation or cloud VM.
**Issue link:** *(to file)*

**Repro:** `python -m agent_skeleton.serve serve-a2a` with defaults.

**Expected:** a template that future cohorts copy should default to the safe
configuration: bind localhost, and say loudly how to open it up on purpose.

**Actual:** `config.py` sets `DEFAULT_HOST = "0.0.0.0"` and the card ships
`"securitySchemes": {}` — the agent is reachable, unauthenticated, from any host on
the network by default. CLAUDE.md §6 acknowledges this ("fine for local dev, not
for exposure") but the safe choice is not the default, and README never mentions it.

**Suggested fix:** default `DEFAULT_HOST` to `127.0.0.1` (deployment already
overrides via `AGENT_A2A_HOST`, so the AgenticNetwork is unaffected); add a README
warning next to `serve-a2a`.

---

## 4. `HACKATHON_CHEATSHEET.md` ships unfilled submission placeholders (doc bug)

**Severity:** low, but it is the hand-over document.
**Issue link:** *(to file)*

**Repro:** open `HACKATHON_CHEATSHEET.md` §5 "Send it".

**Expected:** the actual submission owner/channel and deadline (per the hackathon
brief: email mdan@wustl.edu and adith@wustl.edu by 6:00 PM Wed July 22).

**Actual:** `> **Submit to:** _<owner / channel — fill in>_ · **by:** _<deadline>_`
— template placeholders were never filled in, and the section conflicts with the
brief's instructions.

**Suggested fix:** fill in the real values or delete the block and point at the
hackathon brief.

---

## 5. Pinned a2a-sdk 0.3.2 emits deprecation noise on every import/serve (minor)

**Severity:** low — cosmetic, but every cohort member sees it and wonders if they
broke something.
**Issue link:** *(to file)*

**Repro:**
```bash
python -c "import agent_skeleton.serve"       # StarletteDeprecationWarning from a2a fastapi_app
python -m agent_skeleton.serve serve-a2a      # then GET /.well-known/agent.json
```

**Expected:** clean startup; card discovery hits only current endpoints.

**Actual:** `StarletteDeprecationWarning: 'HTTP_413_REQUEST_ENTITY_TOO_LARGE' is
deprecated` on import, and the SDK logs "Deprecated agent card endpoint
'/.well-known/agent.json' accessed" when clients use the older well-known path.

**Suggested fix:** bump the pin to a current a2a-sdk (the pin comment says 0.3.2 was
chosen because `a2a.server.apps` moved — re-test against latest and update the
comment either way), or filter the known-noise warnings in `serve.py` with a note.
