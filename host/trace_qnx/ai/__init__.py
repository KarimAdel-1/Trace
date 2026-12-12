"""Trace AI assist (optional, clearly labelled, never the source of truth).

Public API used by ``trace_qnx.server`` (PROTOCOL.md section 6):

* :func:`is_enabled` - True iff ``OPENAI_API_KEY`` is set and the ``openai`` SDK is installed.
* :func:`model_name` - ``TRACE_AI_MODEL`` or the default OpenAI model.
* :func:`explain_violation` - evidence-grounded explanation of one violation; every citation is
  checked against the evidence pack the model was shown.
* :func:`draft_contract` - contract YAML from requirements and/or a C header, validated (and
  repaired) with Trace's own contract compiler.
* :class:`AIError` - every failure; ``.status`` is the HTTP status to return, ``.to_dict()`` the body.

Environment (the CLI also reads these from ``.env``, see :mod:`trace_qnx.envfile`): ``OPENAI_API_KEY``
(never logged), ``TRACE_AI_MODEL``, ``TRACE_AI_EFFORT`` (low|medium|high|xhigh|max, default high),
``TRACE_AI_TIMEOUT_S`` (default 180).
"""

from __future__ import annotations

from ._client import AIError, is_enabled, model_name
from .draft import draft_contract
from .explain import explain_violation
from .prompts import DISCLAIMER

__all__ = ["AIError", "DISCLAIMER", "draft_contract", "explain_violation", "is_enabled", "model_name"]
