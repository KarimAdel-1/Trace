"""explain_violation: evidence-grounded, citation-checked failure explanations."""

from __future__ import annotations

import json
import os
from typing import Any

from . import _client
from ._client import AIError
from .evidence import build_evidence_pack, resolve_contract_model, validate_explanation
from .prompts import DISCLAIMER, EVENT_SPEC, EXPLAIN_INSTRUCTIONS, EXPLAIN_SCHEMA, PERSONA


def _implicit_workspace() -> str | None:
    """Workspace root when the caller did not pass one: ``TRACE_WORKSPACE``, else the current
    directory if it looks like a Trace workspace (has ``.trace/`` or ``contracts/``).

    Only used to look up a contract excerpt; a miss simply means the pack has no excerpt.
    """
    env = os.environ.get("TRACE_WORKSPACE", "").strip()
    if env and os.path.isdir(env):
        return env
    cwd = os.getcwd()
    if os.path.isdir(os.path.join(cwd, ".trace")) or os.path.isdir(os.path.join(cwd, "contracts")):
        return cwd
    return None


def _kernel_schedule(run: dict[str, Any], events: list[dict[str, Any]], seq: int, workspace: Any) -> dict | None:
    """What the kernel trace says about a late reply, if this run has one. Never an error."""
    try:
        from trace_qnx import why
        from trace_qnx.workspace import Workspace

        if workspace is None:
            return None
        ws = workspace if hasattr(workspace, "trace_path") else Workspace(workspace)
        result = why.explain(ws, run, events, seq)
    except Exception:  # noqa: BLE001 - optional context, like the contract excerpt
        return None
    return {k: v for k, v in result.items() if k != "lanes"}


def explain_violation(
    run: dict[str, Any],
    events: list[dict[str, Any]],
    violation_seq: int,
    *,
    contract: dict[str, Any] | None = None,
    workspace: Any = None,
    client: Any = None,
    window_ms: float | None = None,
) -> dict[str, Any]:
    """Ask the model to explain one violation, then validate every citation deterministically.

    Args:
        run: the stored run record (``Store.get_run``); ``scenario_yaml`` and ``simulated`` are used
            when present.
        events: all stored events of the run.
        violation_seq: ``seq`` of the violation event to explain.
        contract: optional compiled contract model for the violation's service.
        workspace: optional ``trace_qnx.workspace.Workspace`` (or path) used to look the contract up
            when ``contract`` is not given. Falls back to ``run["workspace"]`` if present.
        client: optional pre-built OpenAI client (tests inject a fake).
        window_ms: half-width of the same-service context window.

    Returns the PROTOCOL.md section 6 shape ``{model, summary, hypotheses, next_steps, disclaimer}``
    plus ``facts``, ``validation``, ``violation_seq``, ``evidence_seqs``, ``simulated``, ``usage``.

    Raises:
        AIError: disabled (503), bad input (400/404), or upstream failure (429/502/504).
    """
    if client is None and not _client.is_enabled():
        raise AIError(_client.disabled_reason(), status=503, code="disabled")
    if not isinstance(run, dict):
        raise AIError("run must be a run record", status=400, code="bad_request")
    try:
        seq = int(violation_seq)
    except (TypeError, ValueError):
        raise AIError("violation_seq must be an integer", status=400, code="bad_request") from None

    violation = next((e for e in events or [] if isinstance(e, dict) and e.get("seq") == seq), None)
    if violation is None:
        raise AIError(f"event {seq} not found in run", status=404, code="not_found")
    if violation.get("kind") != "violation":
        raise AIError(f"event {seq} is a '{violation.get('kind')}' event, not a violation", status=400, code="bad_request")

    if workspace is None:
        workspace = run.get("workspace") or _implicit_workspace()
    model = resolve_contract_model(violation.get("service"), contract=contract, workspace=workspace)
    kwargs = {"window_ms": window_ms} if window_ms else {}
    try:
        pack = build_evidence_pack(run, list(events), seq, contract_model=model, **kwargs)
    except LookupError as exc:
        raise AIError(str(exc), status=404, code="not_found") from None

    schedule = _kernel_schedule(run, list(events), seq, workspace)
    if schedule is not None:
        pack.payload["kernel_schedule"] = schedule

    user_text = EXPLAIN_INSTRUCTIONS + "\n" + json.dumps(pack.payload, ensure_ascii=False, separators=(",", ":"), default=str)

    if client is None:
        client = _client.make_client()
    result = _client.call_structured(
        client,
        system=_client.system_prompt(PERSONA, EVENT_SPEC),
        user_text=user_text,
        schema=EXPLAIN_SCHEMA,
        schema_name="trace_explanation",
        max_output_tokens=16000,
    )

    checked = validate_explanation(result.data, pack)
    if not checked["summary"] and not checked["hypotheses"]:
        raise AIError("The model returned an empty explanation.", status=502, code="invalid_output")

    return {
        "model": result.model,
        "summary": checked["summary"],
        "facts": checked["facts"],
        "hypotheses": checked["hypotheses"],
        "next_steps": checked["next_steps"],
        "disclaimer": DISCLAIMER,
        "violation_seq": seq,
        "evidence_seqs": sorted(pack.seqs),
        "simulated": pack.simulated,
        "validation": checked["validation"],
        "usage": result.usage,
    }
