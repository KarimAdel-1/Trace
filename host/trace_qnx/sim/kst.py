"""KST v1 parser for the simulator (PROTOCOL.md section 3).

Parses the compiled scenario text that the host sends with ``SCENARIO``.  Like :mod:`trace_qnx.sim.kct`
this mirrors what ``trace-agent`` parses, so the simulator exercises the real wire format.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .kct import KctError, parse_int, parse_number, tokenize

FAULT_KINDS = ("delay_us", "drop", "corrupt", "duplicate")
EXPECT_KINDS = ("no_violation", "violation", "max_latency_us")
_HEX_RE = re.compile(r"^(?:[0-9a-fA-F]{2})*$")


class KstError(KctError):
    """Raised for malformed KST text; ``str(err)`` is ``"line N: reason"``."""


@dataclass
class Launch:
    component: str
    priority: int | None
    observe: bool
    path: str
    args: list[str] = field(default_factory=list)


@dataclass
class Fault:
    at_ms: float
    kind: str
    service: str
    message: str            # MSG_ID or "*"
    value: float | None
    count: int              # 0 = every matching message until the end of the run
    field: str | None = None


@dataclass
class Mark:
    at_ms: float
    label: str


@dataclass
class Send:
    at_us: int
    service: str
    payload: bytes


@dataclass
class Expect:
    kind: str
    args: list[str]


@dataclass
class Scenario:
    name: str = ""
    duration_ms: int = 0
    trace: bool = False
    launches: list[Launch] = field(default_factory=list)
    stubs: list[str] = field(default_factory=list)
    faults: list[Fault] = field(default_factory=list)
    marks: list[Mark] = field(default_factory=list)
    sends: list[Send] = field(default_factory=list)
    expects: list[Expect] = field(default_factory=list)


def parse_kst(text: str) -> Scenario:
    """Parse KST v1 text.  Raises :class:`KstError` (``"line N: reason"``) on failure."""
    sc = Scenario()
    seen_header = False
    ended = False
    seen_name = seen_duration = False
    last = 0
    for no, tok in tokenize(text):
        last = no
        kw = tok[0]
        if not seen_header:
            if tok != ["kst", "1"]:
                raise KstError(no, "expected header 'kst 1'")
            seen_header = True
            continue
        if ended:
            raise KstError(no, "content after 'end'")
        try:
            if kw == "name":
                if len(tok) != 2:
                    raise KstError(no, "usage: name <scenario-name>")
                sc.name = tok[1]
                seen_name = True
            elif kw == "duration_ms":
                if len(tok) != 2:
                    raise KstError(no, "usage: duration_ms <n>")
                sc.duration_ms = parse_int(tok[1], no, "duration_ms")
                if not 1 <= sc.duration_ms <= 24 * 3600 * 1000:
                    raise KstError(no, "duration_ms must be between 1 and 86400000")
                seen_duration = True
            elif kw == "trace":
                if len(tok) != 2 or tok[1] not in ("on", "off"):
                    raise KstError(no, "usage: trace on|off")
                sc.trace = tok[1] == "on"
            elif kw == "launch":
                if len(tok) < 5:
                    raise KstError(no, "usage: launch <component> <priority|-> <observe:1|0> <path> [args...]")
                prio = None if tok[2] == "-" else parse_int(tok[2], no, "priority")
                if prio is not None and not 1 <= prio <= 255:
                    raise KstError(no, f"priority {prio} outside 1..255")
                if tok[3] not in ("0", "1"):
                    raise KstError(no, "observe must be 1 or 0")
                sc.launches.append(Launch(tok[1], prio, tok[3] == "1", tok[4], tok[5:]))
            elif kw == "stub":
                if len(tok) != 2:
                    raise KstError(no, "usage: stub <service-name>")
                sc.stubs.append(tok[1])
            elif kw == "fault":
                sc.faults.append(_parse_fault(tok, no))
            elif kw == "mark":
                if len(tok) < 3:
                    raise KstError(no, "usage: mark <at_ms> <label words...>")
                sc.marks.append(Mark(parse_number(tok[1], no, "at_ms"), " ".join(tok[2:])))
            elif kw == "send":
                if len(tok) != 4:
                    raise KstError(no, "usage: send <at_us> <service> <hexpayload>")
                if not _HEX_RE.match(tok[3]):
                    raise KstError(no, "payload must be an even number of hex digits")
                sc.sends.append(Send(parse_int(tok[1], no, "at_us"), tok[2], bytes.fromhex(tok[3])))
            elif kw == "expect":
                if len(tok) < 2 or tok[1] not in EXPECT_KINDS:
                    raise KstError(no, f"usage: expect {'|'.join(EXPECT_KINDS)} ...")
                sc.expects.append(Expect(tok[1], tok[2:]))
            elif kw == "end":
                ended = True
            else:
                raise KstError(no, f"unknown directive '{kw}'")
        except KstError:
            raise
        except KctError as exc:                 # number parsing helpers raise the base class
            raise KstError(exc.line, exc.reason) from None
    if not seen_header:
        raise KstError(1, "empty scenario text (expected 'kst 1')")
    if not ended:
        raise KstError(last, "missing 'end'")
    if not seen_name:
        raise KstError(last, "missing 'name'")
    if not seen_duration:
        raise KstError(last, "missing 'duration_ms'")
    sc.faults.sort(key=lambda f: f.at_ms)
    sc.marks.sort(key=lambda m: m.at_ms)
    sc.sends.sort(key=lambda s: s.at_us)
    return sc


def _parse_fault(tok: list[str], no: int) -> Fault:
    if len(tok) not in (7, 8):
        raise KstError(no, "usage: fault <at_ms> <kind> <service> <MSG_ID|*> <value|-> <count> [<field>]")
    kind = tok[2]
    if kind not in FAULT_KINDS:
        raise KstError(no, f"unknown fault kind '{kind}' (expected {', '.join(FAULT_KINDS)})")
    value = None if tok[5] == "-" else parse_number(tok[5], no, "fault value")
    count = parse_int(tok[6], no, "count")
    if count < 0:
        raise KstError(no, "count must be >= 0")
    fld = tok[7] if len(tok) == 8 else None
    if kind == "delay_us" and (value is None or value < 0):
        raise KstError(no, "delay_us needs a non-negative value")
    if kind == "corrupt" and (value is None or fld is None):
        raise KstError(no, "corrupt needs a value and a field")
    return Fault(parse_number(tok[1], no, "at_ms"), kind, tok[3], tok[4], value, count, fld)
