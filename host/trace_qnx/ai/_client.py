"""Thin, testable wrapper around the OpenAI Responses API for Trace's AI assist.

Everything that touches the network lives here so the rest of ``trace_qnx.ai`` is pure,
deterministic Python that can be unit tested with a fake client.

Design notes
------------
* The ``openai`` SDK is imported lazily: Trace's core runs with stdlib + PyYAML only.
* Output shape is enforced with *structured outputs* (``text.format`` with a strict JSON
  schema): the reply text is JSON valid against the schema.
* Static instructions are sent as ``instructions`` ahead of the run data, so the persona + format
  spec prefix can be served from the API's automatic prompt cache on repeat calls. Nothing
  volatile (timestamps, run ids) is ever placed there.
* Requests are streamed so long reasoning turns never trip HTTP read timeouts. The terminal
  event is read directly, which keeps the reason when an answer is cut off or fails.
* ``store=False``: evidence packs hold project data, so the API is asked not to retain them as
  stored responses.
* The API key is read by the SDK from ``OPENAI_API_KEY``; this module never logs or echoes its
  value.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("trace_qnx.ai")

DEFAULT_MODEL = "gpt-6.2-sol"
DEFAULT_EFFORT = "high"
DEFAULT_TIMEOUT_S = 180.0
DEFAULT_MAX_RETRIES = 2

_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
_TERMINAL_EVENTS = ("response.completed", "response.incomplete", "response.failed")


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
    return importlib.util.find_spec("openai") is not None


def is_enabled() -> bool:
    """AI assist is enabled iff an API key is configured and the SDK is installed."""
    return bool(os.environ.get("OPENAI_API_KEY", "").strip()) and sdk_available()


def model_name() -> str:
    return os.environ.get("TRACE_AI_MODEL", "").strip() or DEFAULT_MODEL


def _effort() -> str:
    value = os.environ.get("TRACE_AI_EFFORT", "").strip().lower()
    return value if value in _EFFORT_LEVELS else DEFAULT_EFFORT


def _timeout_s() -> float:
    try:
        value = float(os.environ.get("TRACE_AI_TIMEOUT_S", ""))
        return value if value > 0 else DEFAULT_TIMEOUT_S
    except ValueError:
        return DEFAULT_TIMEOUT_S


def disabled_reason() -> str:
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        return "AI assist is disabled: set OPENAI_API_KEY (in .env or the environment) to enable it."
    if not sdk_available():
        return "AI assist is disabled: the 'openai' Python package is not installed (pip install openai)."
    return "AI assist is disabled."


def make_client() -> Any:
    """Create a real SDK client. Raises AIError(disabled) when AI is not configured."""
    if not is_enabled():
        raise AIError(disabled_reason(), status=503, code="disabled")
    import openai  # lazy: optional dependency

    return openai.OpenAI(timeout=_timeout_s(), max_retries=DEFAULT_MAX_RETRIES)


# --------------------------------------------------------------------------- request


@dataclass
class StructuredResult:
    data: dict[str, Any]
    model: str
    usage: dict[str, int] = field(default_factory=dict)


def system_prompt(*texts: str) -> str:
    """The static instructions, joined in a fixed order so the cached prefix is byte-stable."""
    return "\n\n".join(t for t in texts if t)


def call_structured(
    client: Any,
    *,
    system: str,
    user_text: str,
    schema: dict[str, Any],
    schema_name: str = "trace_answer",
    max_output_tokens: int = 32000,
) -> StructuredResult:
    """Send one request whose answer must be a JSON object matching ``schema``."""
    model = model_name()
    kwargs: dict[str, Any] = {
        "model": model,
        "instructions": system,
        "input": user_text,
        "text": {"format": {"type": "json_schema", "name": schema_name, "schema": schema, "strict": True}},
        "reasoning": {"effort": _effort()},
        "max_output_tokens": max_output_tokens,  # includes reasoning tokens
        "store": False,
        "stream": True,
    }

    response = _send(client, kwargs)

    status = getattr(response, "status", None)
    if status == "failed":
        raise _failed(getattr(response, "error", None))
    if status == "incomplete":
        reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
        if reason == "content_filter":
            raise AIError("The model declined this request (content filter).", status=422, code="refused")
        raise AIError(f"The model's answer was cut off ({reason or 'unknown reason'}).",
                      status=502, code="invalid_output")

    data = _parse_answer(getattr(response, "output", None) or [])
    return StructuredResult(
        data=data,
        model=str(getattr(response, "model", None) or model),
        usage=_usage_dict(getattr(response, "usage", None)),
    )


def _send(client: Any, kwargs: dict[str, Any]) -> Any:
    """Stream the request and return the final response, mapping SDK errors to AIError."""
    try:
        import openai  # noqa: F401  (only to resolve exception classes below)
    except ImportError:  # fake clients in tests do not need the SDK
        openai = None  # type: ignore[assignment]

    try:
        with client.responses.create(**kwargs) as stream:
            for event in stream:
                kind = getattr(event, "type", None)
                if kind in _TERMINAL_EVENTS:
                    return event.response
                if kind == "error":
                    raise _failed(event)
    except AIError:
        raise
    except Exception as exc:  # noqa: BLE001 - translated into a typed AIError below
        raise _translate(exc, openai) from exc
    raise AIError("The connection closed before the model finished answering.", status=502, code="upstream")


def _failed(error: Any) -> AIError:
    """The API accepted the request and then reported a failure."""
    code = getattr(error, "code", None)
    if code == "rate_limit_exceeded":
        return AIError("Rate limited by the OpenAI API; try again shortly.", status=429, code="rate_limited")
    return AIError(f"OpenAI could not complete the request: {_api_message(error) if error else 'no detail given'}",
                   status=502, code="upstream")


def _translate(exc: Exception, openai: Any) -> AIError:
    if openai is not None:
        if isinstance(exc, openai.APITimeoutError):
            return AIError("The AI request timed out.", status=504, code="timeout")
        if isinstance(exc, openai.APIConnectionError):
            return AIError("Could not reach the OpenAI API (network error).", status=502, code="upstream")
        if isinstance(exc, openai.AuthenticationError):
            return AIError("The OpenAI API rejected the configured API key.", status=502, code="upstream")
        if isinstance(exc, openai.PermissionDeniedError):
            return AIError("The API key is not permitted to use this model.", status=502, code="upstream")
        if isinstance(exc, openai.NotFoundError):
            return AIError(f"Model '{model_name()}' was not found; check TRACE_AI_MODEL.", status=502, code="upstream")
        if isinstance(exc, openai.RateLimitError):
            if getattr(exc, "code", None) == "insufficient_quota":
                return AIError("The OpenAI account has no remaining quota; check its billing.",
                               status=429, code="rate_limited")
            return AIError("Rate limited by the OpenAI API; try again shortly.", status=429, code="rate_limited")
        if isinstance(exc, openai.BadRequestError):
            return AIError(f"The OpenAI API rejected the request: {_api_message(exc)}", status=502, code="upstream")
        if isinstance(exc, openai.APIStatusError):
            return AIError(
                f"OpenAI API error {getattr(exc, 'status_code', '?')}: {_api_message(exc)}",
                status=502,
                code="upstream",
            )
        if isinstance(exc, openai.APIError):  # an error raised in the middle of a stream
            return AIError(f"OpenAI API error: {_api_message(exc)}", status=502, code="upstream")
    # Failures while reading the stream come straight from the HTTP transport, unwrapped.
    if isinstance(exc, TimeoutError) or type(exc).__name__.endswith("Timeout"):
        return AIError("The AI request timed out.", status=504, code="timeout")
    if type(exc).__module__.startswith("httpx"):
        return AIError("Lost the connection to the OpenAI API (network error).", status=502, code="upstream")
    log.exception("unexpected AI client failure")
    return AIError(f"AI request failed: {type(exc).__name__}", status=502, code="upstream")


def _api_message(exc: Any) -> str:
    return str(getattr(exc, "message", None) or exc)[:300]


def _parse_answer(output: list[Any]) -> dict[str, Any]:
    """The JSON object in the response's message items (reasoning items are ignored)."""
    texts: list[str] = []
    for item in output:
        if getattr(item, "type", None) != "message":
            continue
        for part in getattr(item, "content", None) or []:
            kind = getattr(part, "type", None)
            if kind == "refusal":
                raise AIError("The model declined this request.", status=422, code="refused")
            if kind == "output_text":
                texts.append(getattr(part, "text", "") or "")
    try:
        value = json.loads("".join(texts))
    except ValueError:
        value = None
    if isinstance(value, dict):
        return value
    raise AIError("The model did not return a valid JSON answer.", status=502, code="invalid_output")


def _usage_dict(usage: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for name, path in (
        ("input_tokens", ("input_tokens",)),
        ("output_tokens", ("output_tokens",)),
        ("cached_input_tokens", ("input_tokens_details", "cached_tokens")),
        ("reasoning_tokens", ("output_tokens_details", "reasoning_tokens")),
    ):
        value = usage
        for attr in path:
            value = getattr(value, attr, None)
        if isinstance(value, int):
            out[name] = value
    return out
