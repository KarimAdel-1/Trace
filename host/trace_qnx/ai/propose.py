"""propose_change: the model suggests the next experiment for ``trace fix``.

One call is one proposal. The model sees measured facts only, and its answer is data: which
priorities to set and which deadlines it expects to hold. :mod:`trace_qnx.fix` checks the proposal
against its rules, runs it on the target and lets the contracts decide.
"""

from __future__ import annotations

import json
from typing import Any

from . import _client
from .prompts import PERSONA, PROPOSE_SCHEMA, PROPOSE_SPEC


def make_client() -> Any:
    """An API client. Raises AIError when AI assist is not set up."""
    return _client.make_client()


def propose_change(facts: dict[str, Any], *, client: Any) -> dict[str, Any]:
    """Ask for the next experiment. Returns the answer plus ``model`` and ``usage``."""
    result = _client.call_structured(
        client,
        system=_client.system_prompt(PERSONA, PROPOSE_SPEC),
        user_text=json.dumps(facts, ensure_ascii=False, separators=(",", ":")),
        schema=PROPOSE_SCHEMA,
        schema_name="trace_experiment",
        max_output_tokens=16000,
    )
    d = result.data
    return {
        "action": d.get("action"),
        "diagnosis": str(d.get("diagnosis") or "").strip(),
        "reason": str(d.get("reason") or "").strip(),
        "advice": str(d.get("advice") or "").strip(),
        "changes": [c for c in d.get("changes") or [] if isinstance(c, dict)],
        "predictions": [p for p in d.get("predictions") or [] if isinstance(p, dict)],
        "model": result.model,
        "usage": result.usage,
    }
