"""Where local state lives: `.env`, TCMB OAuth tokens and `data/`.

Resolution order (first match wins):
1. `EVDSCHAT_HOME`, if set.
2. The current directory, if it already holds a project `.env` or `.evds-mcp/` (development checkouts).
3. `~/.evdschat` (installed with pip/pipx).
"""

import os
from pathlib import Path

from dotenv import load_dotenv


def home() -> Path:
    configured = os.environ.get("EVDSCHAT_HOME", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    cwd = Path.cwd()
    if (cwd / ".env").is_file() or (cwd / ".evds-mcp").is_dir():
        return cwd
    return Path.home() / ".evdschat"


def env_file() -> Path:
    return home() / ".env"


def credentials_dir() -> Path:
    return home() / ".evds-mcp"


def data_dir() -> Path:
    return home() / "data"


def load_env() -> None:
    """Load `.env` without overriding variables already set in the environment.

    evdspy 2.4+ resolves EVDS_API_KEY lazily at request time from os.environ.
    """
    load_dotenv(env_file(), override=False)
