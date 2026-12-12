"""Read Trace's AI settings from a local ``.env`` file.

Only the names in ``ALLOWED`` are read, so a ``.env`` that belongs to something else cannot
change anything but the AI assist. A variable already set in the real environment always wins.

The file is the first ``.env`` found walking up from each start directory, stopping at a
repository root. ``TRACE_ENV_FILE`` names one file instead; set it to an empty string to read none.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("trace_qnx.envfile")

ALLOWED = ("OPENAI_API_KEY", "TRACE_AI_MODEL", "TRACE_AI_EFFORT", "TRACE_AI_TIMEOUT_S")


def find_env_file(start: str | os.PathLike[str]) -> Path | None:
    here = Path(start).resolve()
    for directory in (here, *here.parents):
        candidate = directory / ".env"
        if candidate.is_file():
            return candidate
        if (directory / ".git").exists():
            break
    return None


def parse(text: str) -> dict[str, str]:
    """``KEY=value`` lines; blank lines, ``#`` comments, ``export`` and quotes are accepted."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if value[:1] in ("'", '"'):
            end = value.find(value[0], 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            value = value.split(" #", 1)[0].strip()
        values[key] = value
    return values


def load_env(*starts: str | os.PathLike[str]) -> Path | None:
    """Load the first matching ``.env`` into ``os.environ``; returns the file used, if any."""
    explicit = os.environ.get("TRACE_ENV_FILE")
    if explicit is not None:
        path = Path(explicit) if explicit.strip() else None
    else:
        path = next((found for found in map(find_env_file, starts) if found), None)
    if path is None:
        return None
    try:
        values = parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError) as exc:
        log.warning("could not read %s: %s", path, type(exc).__name__)
        return None
    for key in ALLOWED:
        if values.get(key) and not os.environ.get(key, "").strip():
            os.environ[key] = values[key]
    return path
