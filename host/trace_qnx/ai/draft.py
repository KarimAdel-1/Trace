"""draft_contract: requirements text and/or a C header -> compiled Trace contract YAML.

The model drafts; Trace's own contract compiler is the judge. If the draft does not compile, the
compiler's diagnostics are fed back for up to ``MAX_REPAIR_ROUNDS`` repair rounds.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from . import _client
from ._client import AIError
from .prompts import CONTRACT_SPEC, DRAFT_INSTRUCTIONS, DRAFT_SCHEMA, PERSONA, REPAIR_INSTRUCTIONS

MAX_REPAIR_ROUNDS = 2
MAX_INPUT_CHARS = 60_000

_FENCE = re.compile(r"^\s*```[a-zA-Z]*\s*\n(.*?)\n?```\s*$", re.DOTALL)

CompileFn = Callable[[str], Any]


def _default_compile(text: str) -> Any:
    try:
        from trace_qnx.contracts import compile_yaml  # lazy: sibling module
    except ImportError as exc:
        raise AIError("trace_qnx.contracts is not available to validate the draft.", status=500, code="internal") from exc
    return compile_yaml(text, None)


def _strip_fences(text: str) -> str:
    match = _FENCE.match(text)
    return (match.group(1) if match else text).strip() + "\n"


def _diag_dict(d: Any) -> dict[str, Any]:
    if isinstance(d, dict):
        return {"level": d.get("level"), "line": d.get("line"), "message": d.get("message")}
    if hasattr(d, "to_dict"):
        return d.to_dict()
    return {"level": getattr(d, "level", "error"), "line": getattr(d, "line", None), "message": str(getattr(d, "message", d))}


def _compile(compile_fn: CompileFn, text: str) -> tuple[bool, dict | None, str | None, list[dict[str, Any]]]:
    """Run the compiler, never letting a compiler exception escape as anything but a diagnostic."""
    try:
        result = compile_fn(text)
    except AIError:
        raise
    except Exception as exc:  # noqa: BLE001 - reported back to the model as a diagnostic
        return False, None, None, [{"level": "error", "line": None, "message": f"compiler failed: {exc}"}]
    diagnostics = [_diag_dict(d) for d in getattr(result, "diagnostics", None) or []]
    has_errors = any(d.get("level") == "error" for d in diagnostics)
    ok = bool(getattr(result, "ok", not has_errors)) and not has_errors
    return ok, getattr(result, "model", None), getattr(result, "kct", None), diagnostics


def _format_diagnostics(diagnostics: list[dict[str, Any]]) -> str:
    lines = []
    for d in diagnostics:
        where = f"line {d['line']}: " if d.get("line") else ""
        lines.append(f"- {d.get('level', 'error')}: {where}{d.get('message')}")
    return "\n".join(lines) or "- (no diagnostics)"


def _inputs_block(requirements: str, header: str | None) -> str:
    parts = []
    if requirements.strip():
        parts.append("<requirements>\n" + requirements.strip() + "\n</requirements>")
    if header and header.strip():
        parts.append("<c_header>\n" + header.strip() + "\n</c_header>")
    return "\n\n".join(parts)


def draft_contract(
    requirements: str,
    header: str | None = None,
    *,
    client: Any = None,
    compile_fn: CompileFn | None = None,
    max_repairs: int = MAX_REPAIR_ROUNDS,
) -> dict[str, Any]:
    """Draft a contract and validate it with Trace's compiler (with up to two repair rounds).

    Returns ``{model, yaml, notes, diagnostics}`` (PROTOCOL.md section 6) plus ``ok`` (compiled
    without errors), ``contract`` (compiled model or None), ``kct``, ``attempts``, ``usage``.
    A draft that still has errors after the repair rounds is returned with ``ok: false`` and its
    diagnostics, so the engineer can finish it in the editor.
    """
    requirements = requirements if isinstance(requirements, str) else ""
    header = header if isinstance(header, str) else None
    if not requirements.strip() and not (header and header.strip()):
        raise AIError("Provide requirements text and/or a C header.", status=400, code="bad_request")
    if len(requirements) + len(header or "") > MAX_INPUT_CHARS:
        raise AIError(f"Input too large (limit {MAX_INPUT_CHARS} characters).", status=400, code="bad_request")
    if client is None and not _client.is_enabled():
        raise AIError(_client.disabled_reason(), status=503, code="disabled")

    compile_fn = compile_fn or _default_compile
    if client is None:
        client = _client.make_client()
    system = _client.system_prompt(PERSONA, CONTRACT_SPEC)
    inputs = _inputs_block(requirements, header)
    usage: dict[str, int] = {}

    def ask(user_text: str) -> tuple[str, list[str], str]:
        result = _client.call_structured(client, system=system, user_text=user_text, schema=DRAFT_SCHEMA,
                                         schema_name="trace_contract_draft")
        for k, v in result.usage.items():
            usage[k] = usage.get(k, 0) + v
        text = result.data.get("yaml")
        if not isinstance(text, str) or not text.strip():
            raise AIError("The model returned no contract YAML.", status=502, code="invalid_output")
        notes = [str(n).strip() for n in result.data.get("notes") or [] if str(n).strip()]
        return _strip_fences(text), notes, result.model

    yaml_text, notes, served_by = ask(DRAFT_INSTRUCTIONS + "\n" + inputs)
    ok, model, kct, diagnostics = _compile(compile_fn, yaml_text)
    attempts = 1

    while not ok and attempts <= max_repairs:
        repair_prompt = (
            REPAIR_INSTRUCTIONS
            + "\n<compiler_diagnostics>\n" + _format_diagnostics(diagnostics) + "\n</compiler_diagnostics>\n\n"
            + "<previous_yaml>\n" + yaml_text + "</previous_yaml>\n\n"
            + "Original input:\n" + inputs
        )
        yaml_text, notes, served_by = ask(repair_prompt)
        ok, model, kct, diagnostics = _compile(compile_fn, yaml_text)
        attempts += 1

    if not ok:
        notes = notes + [
            f"Trace's compiler still reports errors after {attempts - 1} repair round(s); fix them in the editor."
        ]

    return {
        "model": served_by,
        "yaml": yaml_text,
        "notes": notes,
        "diagnostics": diagnostics,
        "ok": ok,
        "contract": model if ok else None,
        "kct": kct if ok else None,
        "attempts": attempts,
        "disclaimer": "AI-generated draft. Review every message layout and constraint before relying on it.",
        "usage": usage,
    }
