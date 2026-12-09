"""Keel AI assist (optional, clearly labelled, never the source of truth).

Public API used by ``keel.server`` (PROTOCOL.md section 6):

* :func:`is_enabled` - True iff ``ANTHROPIC_API_KEY`` is set and the ``anthropic`` SDK is installed.
* :func:`model_name` - ``KEEL_AI_MODEL`` or the default Claude model.
* :func:`explain_violation` - evidence-grounded explanation of one violation; every citation is
  checked against the evidence pack the model was shown.
* :func:`draft_contract` - contract YAML from requirements and/or a C header, validated (and
  repaired) with Keel's own contract compiler.
* :class:`AIError` - every failure; ``.status`` is the HTTP status to return, ``.to_dict()`` the body.

Environment: ``ANTHROPIC_API_KEY`` (never logged), ``KEEL_AI_MODEL``, ``KEEL_AI_EFFORT``
(low|medium|high|xhigh|max, default high), ``KEEL_AI_TIMEOUT_S`` (default 180),
``KEEL_AI_FALLBACKS`` (0 disables server-side refusal fallbacks).
"""

from __future__ import annotations

from ._client import AIError, is_enabled, model_name
from .draft import draft_contract
from .explain import explain_violation
from .prompts import DISCLAIMER

__all__ = ["AIError", "DISCLAIMER", "draft_contract", "explain_violation", "is_enabled", "model_name"]
