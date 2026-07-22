"""Shared configuration & constants.

SUPPORT FILE — you normally only edit the DEFAULT_* values below.
"""
from __future__ import annotations

import os
from pathlib import Path

# --- Identity -------------------------------------------------------------
AGENT_NAME = "Evidence Guard"     # ★ set to your agent's name

# --- Networking -----------------------------------------------------------
DEFAULT_HOST = "127.0.0.1"        # safe default; set AGENT_A2A_HOST=0.0.0.0 to expose
DEFAULT_PORT = 9110               # pick a free port

# --- LLM ------------------------------------------------------------------
DEFAULT_MODEL = "gpt-4o-mini"     # hosted model name, or your vLLM --served-model-name
MAX_TOOL_STEPS = 8                # cap on tool-call loop iterations (search + verify + retraction checks)

# --- Paths ----------------------------------------------------------------
PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_CARD_PATH = PACKAGE_DIR / "agent.card.json"


# --- .env loading ----------------------------------------------------------
def _load_dotenv() -> None:
    """Load KEY=VALUE lines from a .env file (cwd first, then the package dir).

    Stdlib-only so the README's `cp .env.example .env` setup actually takes
    effect without python-dotenv. Variables already present in the environment
    always win — an exported shell variable is never overridden.
    """
    for candidate in (Path.cwd() / ".env", PACKAGE_DIR / ".env"):
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.split(" #", 1)[0].strip().strip("'\"")
            if key and value and key not in os.environ:
                os.environ[key] = value


_load_dotenv()


# --- Env readers (so deployment can override without code edits) ----------
def env_model() -> str:
    return os.getenv("AGENT_MODEL", DEFAULT_MODEL)


def env_host() -> str:
    return os.getenv("AGENT_A2A_HOST", DEFAULT_HOST)


def env_port() -> int:
    return int(os.getenv("AGENT_A2A_PORT", str(DEFAULT_PORT)))


def env_advertise_url() -> str | None:
    return os.getenv("AGENT_A2A_URL")
