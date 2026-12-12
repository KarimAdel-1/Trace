"""KCT v1 text rendering (PROTOCOL.md section 2).

The renderer consumes *validated* contract models (see ``compiler.py``); it never decides
anything, it only serialises. Output is deterministic so it can be golden-tested and diffed.
"""

from __future__ import annotations

import math
from typing import Iterable

KCT_HEADER = "kct 1"


def fmt_number(value: int | float) -> str:
    """Render a number so that C ``strtod``/``strtoll`` reads back exactly the same value.

    Integers are printed in decimal. Floats with an integral value (and a magnitude where that is
    exact) are printed without a fractional part (``0.0`` -> ``0``); other floats use Python's
    shortest round-trip ``repr`` (``9.81``, ``1e-07``, ``1.5e+20``).
    """
    if isinstance(value, bool):  # bool is an int subclass; never valid here
        raise TypeError("booleans are not numbers")
    if isinstance(value, int):
        return str(value)
    if math.isnan(value) or math.isinf(value):
        raise ValueError("KCT numbers must be finite")
    if value.is_integer() and abs(value) < 2**53:
        return str(int(value))
    return repr(value)


def fmt_type(value: int) -> str:
    """Message type word, always as 4-digit lowercase hex (``0x2001``)."""
    return f"0x{value:04x}"


def _field_line(owner: str, f: dict) -> str:
    parts = ["field", owner, f["name"], f["type"], str(f["offset"])]
    if f.get("eq") is not None:
        parts += ["eq", fmt_number(f["eq"])]
    if f.get("range") is not None:
        lo, hi = f["range"]
        parts += ["range", fmt_number(lo), fmt_number(hi)]
    if f.get("oneof") is not None:
        parts += ["oneof", ",".join(fmt_number(v) for v in f["oneof"])]
    if f.get("monotonic"):
        parts.append("monotonic")
    return " ".join(parts)


def _stub_value(value: int | float | str) -> str:
    if isinstance(value, str):
        # "$request.<field>" in YAML becomes "$req.<field>" in KCT.
        return "$req." + value.split(".", 1)[1]
    return fmt_number(value)


def render_service(model: dict) -> list[str]:
    """KCT lines (``service`` .. ``end``) for one validated contract model."""
    lines: list[str] = []
    desc = (model.get("description") or "").replace("\r", " ").replace("\n", " ").strip()
    comment = f"# contract {model['id']} v{model.get('version') or 1}"
    if desc:
        comment += f": {desc}"
    lines.append(comment)
    at = f" type_at {model['type_offset']}" if model.get("type_offset") else ""
    lines.append(f"service {model['service']} {model['id']}{at}")

    for m in model.get("messages") or []:
        parts = ["msg", m["id"], "type", fmt_type(m["type"]), "size", str(m["size_min"]), str(m["size_max"])]
        if m.get("reply"):
            parts += ["reply", m["reply"]]
        if m.get("reply_within_us") is not None:
            parts += ["within_us", str(m["reply_within_us"])]
        if m.get("min_sender_priority") is not None:
            parts += ["min_prio", str(m["min_sender_priority"])]
        lines.append(" ".join(parts))
        lines.extend(_field_line(m["id"], f) for f in m.get("fields") or [])

    answered = {m.get("reply") for m in model.get("messages") or []}
    for r in model.get("replies") or []:
        lines.append(" ".join(["rmsg", r["id"], "type", fmt_type(r["type"]), "size",
                               str(r["size_min"]), str(r["size_max"])]))
        lines.extend(_field_line(r["id"], f) for f in r.get("fields") or [])
        # A stub never sends a reply that no request expects. Its values would be unused, and the engine
        # rejects one that copies a request field, because there is no request to copy it from.
        for field_name, value in (r.get("stub") or {}).items() if r["id"] in answered else ():
            lines.append(f"stub {r['id']} {field_name} {_stub_value(value)}")

    for p in model.get("pulses") or []:
        line = f"pulse {p['id']} code {p['code']}"
        if p.get("period_us") is not None:
            line += f" period_us {p['period_us']} jitter_us {p.get('jitter_us') or 0}"
        lines.append(line)

    proto = model.get("protocol")
    if proto:
        lines.append(f"state initial {proto['initial']}")
        for t in proto.get("transitions") or []:
            lines.append(f"trans {t['from']} {t['on']} {t['to']}")

    lines.append("end")
    return lines


def render_kct(models: Iterable[dict]) -> str:
    """A complete KCT document for one or more validated contract models."""
    lines = [KCT_HEADER]
    for model in models:
        lines.extend(render_service(model))
    return "\n".join(lines) + "\n"
