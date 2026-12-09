"""Thin, testable wrapper around the Anthropic Messages API for Keel's AI assist.

Everything that touches the network lives here so the rest of ``keel.ai`` is pure,
deterministic Python that can be unit tested with a fake client.

Design notes
------------
* The ``anthropic`` SDK is imported lazily: Keel's core runs with stdlib + PyYAML only.
* Output shape is enforced with *structured outputs* (``output_config.format`` with a JSON
  schema). Forced ``tool_choice`` is not supported on current Opus models, and structured
  outputs give the same guarantee (the reply text is JSON valid against the schema).
* Static instructions are sent as system blocks with a ``cache_control`` breakpoint on the last
  one, so the persona + format spec prefix is served from the prompt cache on repeat calls.
  Nothing volatile (timestamps, run ids) is ever placed in the system prompt.
* Requests are streamed and collected with ``get_final_message()`` so long adaptive-thinking
  turns never trip HTTP read timeouts.
* The API key is read by the SDK from ``ANTHROPIC_API_KEY``; this module never reads, logs or
  echoes its value.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("keel.ai")

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "high"
DEFAULT_TIMEOUT_S = 180.0
DEFAULT_MAX_RETRIES = 2

# Models that accept the server-side refusal fallback parameter. On a policy decline the API
# re-runs the request on a fallback model inside the same call instead of returning nothing.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_FALLBACK_MODELS = frozenset(
    {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1", "claude-sonnet-5-5"}
)
_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


class AIError(Exception):
    """Raised for every AI-assist failure. ``status`` is the HTTP status the server should use.

    ``code`` is a stable machine-readable reason:
    ``disabled`` (503), ``bad_request`` (400), ``not_found`` (404), ``timeout`` (504),
    ``rate_limited`` (429), ``refused`` (422), ``invalid_output`` (502), ``upstream`` (502),
    ``internal`` (500).
    """

    def __init__(self, message: str, *, status: int = 502, code: str = "upstream") -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.message, "code": self.code}


# --------------------------------------------------------------------------- configuration


def sdk_available() -> bool:
    return importlib.util.find_spec("anthropic") is not None


def is_enabled() -> bool:
    """AI assist is enabled iff an API key is configured and the SDK is installed."""
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip()) and sdk_available()


def model_name() -> str:
    return os.environ.get("KEEL_AI_MODEL", "").strip() or DEFAULT_MODEL


def _effort() -> str:
    value = os.environ.get("KEEL_AI_EFFORT", "").strip().lower()
    return value if value in _EFFORT_LEVELS else DEFAULT_EFFORT


def _timeout_s() -> float:
    try:
        value = float(os.environ.get("KEEL_AI_TIMEOUT_S", ""))
        return value if value > 0 else DEFAULT_TIMEOUT_S
    except ValueError:
        return DEFAULT_TIMEOUT_S


def _fallbacks_enabled(model: str) -> bool:
    if os.environ.get("KEEL_AI_FALLBACKS", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    return model in _FALLBACK_MODELS


def disabled_reason() -> str:
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return "AI assist is disabled: set ANTHROPIC_API_KEY to enable it."
    if not sdk_available():
        return "AI assist is disabled: the 'anthropic' Python package is not installed (pip install anthropic)."
    return "AI assist is disabled."


def make_client() -> Any:
    """Create a real SDK client. Raises AIError(disabled) when AI is not configured."""
    if not is_enabled():
        raise AIError(disabled_reason(), status=503, code="disabled")
    import anthropic  # lazy: optional dependency

    return anthropic.Anthropic(timeout=_timeout_s(), max_retries=DEFAULT_MAX_RETRIES)


# --------------------------------------------------------------------------- request


@dataclass
class StructuredResult:
    data: dict[str, Any]
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    fallback_used: bool = False


def system_blocks(*texts: str) -> list[dict[str, Any]]:
    """Static system prompt blocks with one cache breakpoint on the last block."""
    blocks: list[dict[str, Any]] = [{"type": "text", "text": t} for t in texts if t]
    if blocks:
        blocks[-1]["cache_control"] = {"type": "ephemeral"}
    return blocks


def call_structured(
    client: Any,
    *,
    system: list[dict[str, Any]],
    user_text: str,
    schema: dict[str, Any],
    max_tokens: int = 32000,
) -> StructuredResult:
    """Send one request whose answer must be a JSON object matching ``schema``."""
    model = model_name()
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": [{"type": "text", "text": user_text}]}],
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": _effort(), "format": {"type": "json_schema", "schema": schema}},
    }
    if _fallbacks_enabled(model):
        kwargs["betas"] = [_FALLBACK_BETA]
        kwargs["fallbacks"] = "default"

    message = _send(client, kwargs)

    stop_reason = getattr(message, "stop_reason", None)
    if stop_reason == "refusal":
        details = getattr(message, "stop_details", None)
        category = getattr(details, "category", None) if details is not None else None
        suffix = f" (category: {category})" if category else ""
        raise AIError(f"The model declined this request{suffix}.", status=422, code="refused")
    if stop_reason == "max_tokens":
        raise AIError("The model's answer was cut off (max_tokens reached).", status=502, code="invalid_output")

    data = _parse_json_text(getattr(message, "content", None) or [])
    return StructuredResult(
        data=data,
        model=str(getattr(message, "model", None) or model),
        usage=_usage_dict(getattr(message, "usage", None)),
        fallback_used=any(getattr(b, "type", None) == "fallback" for b in getattr(message, "content", None) or []),
    )


def _send(client: Any, kwargs: dict[str, Any]) -> Any:
    """Stream the request and return the final message, mapping SDK errors to AIError."""
    try:
        import anthropic  # noqa: F401  (only to resolve exception classes below)
    except ImportError:  # fake clients in tests do not need the SDK
        anthropic = None  # type: ignore[assignment]

    try:
        with client.beta.messages.stream(**kwargs) as stream:
            return stream.get_final_message()
    except AIError:
        raise
    except Exception as exc:  # noqa: BLE001 - translated into a typed AIError below
        raise _translate(exc, anthropic) from exc


def _translate(exc: Exception, anthropic: Any) -> AIError:
    if anthropic is not None:
        if isinstance(exc, anthropic.APITimeoutError):
            return AIError("The AI request timed out.", status=504, code="timeout")
        if isinstance(exc, anthropic.APIConnectionError):
            return AIError("Could not reach the Anthropic API (network error).", status=502, code="upstream")
        if isinstance(exc, anthropic.AuthenticationError):
            return AIError("The Anthropic API rejected the configured API key.", status=502, code="upstream")
        if isinstance(exc, anthropic.PermissionDeniedError):
            return AIError("The API key is not permitted to use this model.", status=502, code="upstream")
        if isinstance(exc, anthropic.NotFoundError):
            return AIError(f"Model '{model_name()}' was not found; check KEEL_AI_MODEL.", status=502, code="upstream")
        if isinstance(exc, anthropic.RateLimitError):
            return AIError("Rate limited by the Anthropic API; try again shortly.", status=429, code="rate_limited")
        if isinstance(exc, anthropic.BadRequestError):
            return AIError(f"The Anthropic API rejected the request: {_api_message(exc)}", status=502, code="upstream")
        if isinstance(exc, anthropic.APIStatusError):
            return AIError(
                f"Anthropic API error {getattr(exc, 'status_code', '?')}: {_api_message(exc)}",
                status=502,
                code="upstream",
            )
    if isinstance(exc, TimeoutError):
        return AIError("The AI request timed out.", status=504, code="timeout")
    log.exception("unexpected AI client failure")
    return AIError(f"AI request failed: {type(exc).__name__}", status=502, code="upstream")


def _api_message(exc: Exception) -> str:
    return str(getattr(exc, "message", None) or exc)[:300]


def _parse_json_text(content: list[Any]) -> dict[str, Any]:
    texts = [getattr(b, "text", "") for b in content if getattr(b, "type", None) == "text"]
    # Normally exactly one text block. If a fallback model continued after a decline, the last
    # text block is the answer that completed, so try candidates from the end.
    candidates = [t for t in reversed(texts) if t and t.strip()]
    if len(texts) > 1:
        candidates.append("".join(texts))
    for text in candidates:
        try:
            value = json.loads(text)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise AIError("The model did not return a valid JSON answer.", status=502, code="invalid_output")


def _usage_dict(usage: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        value = getattr(usage, key, None) if usage is not None else None
        if isinstance(value, int):
            out[key] = value
    return out
