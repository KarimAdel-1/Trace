"""Shape-checking of evidence events received from an agent (PROTOCOL.md section 5).

The verdict, the reports, the CLI and Studio all read event fields by name and assume the types
the protocol defines.  An agent bug (or a corrupted stream) that sends, say, ``"evidence": 7`` or
``"src": [..]`` must not crash the verdict or the report of an otherwise useful run, so events
are normalised once, on ingestion:

* a field whose value has the wrong type is replaced (integers -> ``None``, strings -> their
  text, lists/objects -> ``None``/``[]``), and its name is listed in ``"malformed"`` so the
  evidence stays honest about what was received;
* well-formed events are returned unchanged (same keys, same values).

Events without an integer ``seq`` cannot be stored at all; :func:`normalize_event` raises
:class:`MalformedEvent` for them.
"""

from __future__ import annotations

import math
from typing import Any

INT_FIELDS = ("t_ns", "type", "size", "corr", "latency_ns", "status", "pid", "priority",
              "exit_status", "signal", "code", "interval_ns", "nbytes")
STR_FIELDS = ("kind", "run_id", "service", "msg_id", "rule", "severity", "field", "expected",
              "observed", "message", "label", "state", "comp", "pulse_id", "fault_kind", "level",
              "text", "path", "reason", "scenario", "payload_hex")
DICT_FIELDS = ("decoded", "target", "stats")
ENDPOINT_FIELDS = ("src", "dst")
ENDPOINT_INTS = ("pid", "tid", "prio")
MAX_TEXT = 64 * 1024          # longest string kept per field (payload_hex is <= 512 by protocol)


class MalformedEvent(ValueError):
    """The event cannot be stored (not an object, or no integer ``seq``)."""


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _as_int(v: Any) -> tuple[bool, int | None]:
    """(ok, value). Integral finite floats are accepted as integers."""
    if v is None or _is_int(v):
        return True, v
    if isinstance(v, float) and math.isfinite(v) and v.is_integer():
        return True, int(v)
    return False, None


def normalize_event(ev: Any) -> dict:
    if not isinstance(ev, dict):
        raise MalformedEvent(f"event is not a JSON object: {str(ev)[:120]}")
    if not _is_int(ev.get("seq")):
        raise MalformedEvent(f"event without integer seq: {str(ev)[:120]}")
    bad: list[str] = []
    out = dict(ev)

    for key in INT_FIELDS:
        if key in out:
            ok, value = _as_int(out[key])
            if not ok:
                bad.append(key)
            out[key] = value
    for key in STR_FIELDS:
        value = out.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            bad.append(key)
            value = str(value)
        if len(value) > MAX_TEXT:
            bad.append(key)
            value = value[:MAX_TEXT]
        out[key] = value
    for key in DICT_FIELDS:
        if key in out and out[key] is not None and not isinstance(out[key], dict):
            bad.append(key)
            out[key] = None
    for key in ENDPOINT_FIELDS:
        if key not in out or out[key] is None:
            continue
        ep = out[key]
        if not isinstance(ep, dict):
            bad.append(key)
            out[key] = None
            continue
        fixed = dict(ep)
        for sub in ENDPOINT_INTS:
            if sub in fixed:
                ok, value = _as_int(fixed[sub])
                if not ok:
                    bad.append(f"{key}.{sub}")
                fixed[sub] = value
        if "comp" in fixed and fixed["comp"] is not None and not isinstance(fixed["comp"], str):
            bad.append(f"{key}.comp")
            fixed["comp"] = str(fixed["comp"])
        out[key] = fixed
    if "evidence" in out:
        ev_list = out["evidence"]
        if not isinstance(ev_list, list) or not all(_is_int(s) for s in ev_list):
            bad.append("evidence")
            out["evidence"] = [s for s in ev_list if _is_int(s)] if isinstance(ev_list, list) else []
    if "contracts" in out:
        cl = out["contracts"]
        if not isinstance(cl, list) or not all(isinstance(c, str) for c in cl):
            bad.append("contracts")
            out["contracts"] = [str(c) for c in cl] if isinstance(cl, list) else []
    if "simulated" in out and not isinstance(out["simulated"], bool):
        bad.append("simulated")
        out["simulated"] = bool(out["simulated"])

    if bad:
        prior = ev.get("malformed") if isinstance(ev.get("malformed"), list) else []
        out["malformed"] = sorted(set(map(str, prior)) | set(bad))
        return out
    return ev
