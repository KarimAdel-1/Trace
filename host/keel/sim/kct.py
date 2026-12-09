"""KCT v1 parser and payload codec for the simulator (PROTOCOL.md section 2).

This is an independent Python implementation of what ``libkeel-engine`` does with
``keel_contracts_parse``: it reads the compiled, line-oriented contract text that the host sends
with ``LOAD`` and produces an immutable in-memory model.  The simulator never sees YAML; it is
deliberately fed exactly what a real agent is fed, so a contract that works against the simulator
was transported and parsed the same way it will be on a QNX target.

Limits are enforced exactly as the protocol requires and errors use the engine's
``"line N: reason"`` convention.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field
from typing import Iterable

# Limits from PROTOCOL.md section 2.
MAX_SERVICES = 32
MAX_MESSAGES = 64          # messages + replies per service
MAX_FIELDS = 32            # per message
MAX_PULSES = 16            # per service
MAX_STATES = 32
MAX_TRANSITIONS = 128
MAX_NAME = 63
MAX_SERVICE_NAME = 127

#: Field type -> (struct format, byte width, is_float)
FIELD_TYPES: dict[str, tuple[str, int, bool]] = {
    "u8": ("<B", 1, False), "u16": ("<H", 2, False), "u32": ("<I", 4, False),
    "u64": ("<Q", 8, False), "i8": ("<b", 1, False), "i16": ("<h", 2, False),
    "i32": ("<i", 4, False), "i64": ("<q", 8, False), "f32": ("<f", 4, True),
    "f64": ("<d", 8, True),
}

INT64_MAX = (1 << 63) - 1
INT64_MIN = -(1 << 63)
UINT64_MAX = (1 << 64) - 1
FLT_MAX = 3.4028234663852886e38

#: Integer range of every integer field type (used by saturating stub encoding).
INT_LIMITS: dict[str, tuple[int, int]] = {
    "u8": (0, 0xFF), "u16": (0, 0xFFFF), "u32": (0, 0xFFFFFFFF), "u64": (0, UINT64_MAX),
    "i8": (-0x80, 0x7F), "i16": (-0x8000, 0x7FFF), "i32": (-0x80000000, 0x7FFFFFFF),
    "i64": (INT64_MIN, INT64_MAX),
}

Number = int | float


def round_f32(x: float) -> float:
    """``(double)(float)x`` without overflow, exactly like the engine's ``round_f32``."""
    if math.isnan(x):
        return x
    if x > FLT_MAX:
        return math.inf
    if x < -FLT_MAX:
        return -math.inf
    return struct.unpack("<f", struct.pack("<f", x))[0]


class KctError(ValueError):
    """Raised for malformed KCT text.  ``str(err)`` is ``"line N: reason"``."""

    def __init__(self, line: int, reason: str) -> None:
        super().__init__(f"line {line}: {reason}")
        self.line = line
        self.reason = reason


@dataclass
class FieldDef:
    name: str
    ftype: str
    offset: int
    eq: Number | None = None
    range: tuple[Number, Number] | None = None
    oneof: tuple[Number, ...] | None = None
    monotonic: bool = False

    @property
    def width(self) -> int:
        return FIELD_TYPES[self.ftype][1]

    @property
    def is_float(self) -> bool:
        return FIELD_TYPES[self.ftype][2]

    def fits(self, payload_len: int) -> bool:
        return self.offset + self.width <= payload_len

    def read(self, payload: bytes) -> Number | None:
        """Exact value of this field (``kval_decode``): integers unclamped, f32 widened to
        double without rounding.  None when the payload is too short to contain the field."""
        fmt, width, _ = FIELD_TYPES[self.ftype]
        if self.offset + width > len(payload):
            return None
        return struct.unpack_from(fmt, payload, self.offset)[0]

    def write(self, payload: bytearray, value: Number) -> None:
        """Overwrite the field in place the way the shim's ``corrupt`` fault does: integers are
        truncated to the field width (two's complement), floats converted to the field type."""
        fmt, width, is_float = FIELD_TYPES[self.ftype]
        if self.offset + width > len(payload):
            return
        if is_float:
            v = float(value)
            struct.pack_into(fmt, payload, self.offset, round_f32(v) if self.ftype == "f32" else v)
            return
        raw = int(value) & ((1 << (width * 8)) - 1)
        payload[self.offset:self.offset + width] = raw.to_bytes(width, "little")

    def encode(self, payload: bytearray, value: Number) -> None:
        """Saturating conversion and store (``kval_encode``), used for stub replies."""
        fmt, _, is_float = FIELD_TYPES[self.ftype]
        if is_float:
            v = float(value)
            struct.pack_into(fmt, payload, self.offset, round_f32(v) if self.ftype == "f32" else v)
            return
        lo, hi = INT_LIMITS[self.ftype]
        if isinstance(value, float):
            if math.isnan(value):
                iv = 0
            elif value <= lo:
                iv = lo
            elif value >= hi:
                iv = hi
            else:
                iv = int(value)              # C conversion truncates toward zero
        else:
            iv = min(max(int(value), lo), hi)
        struct.pack_into(fmt, payload, self.offset, iv)


def decoded_value(value: Number) -> int | float | None:
    """A field value as the engine serialises it in ``decoded``: u64 values above INT64_MAX are
    clamped (``kval_to_decoded``) and non-finite floats become JSON null."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return min(value, INT64_MAX)


@dataclass
class StubValue:
    field: str
    number: float | None = None        # literal value
    request_field: str | None = None   # "$req.<field>": copy from the request


@dataclass
class MsgDef:
    id: str
    type: int
    size_min: int
    size_max: int
    is_reply: bool
    reply: str | None = None
    within_us: int | None = None
    min_prio: int | None = None
    fields: list[FieldDef] = field(default_factory=list)
    stubs: list[StubValue] = field(default_factory=list)
    line: int = 0

    def field_named(self, name: str) -> FieldDef | None:
        for f in self.fields:
            if f.name == name:
                return f
        return None

    def values(self, payload: bytes) -> list[tuple[FieldDef, Number]]:
        """Exact values of the fields that fit in ``payload``, in declaration order."""
        out = []
        for f in self.fields:
            value = f.read(payload)
            if value is not None:
                out.append((f, value))
        return out

    def decode(self, payload: bytes) -> dict[str, int | float | None]:
        """The ``decoded`` object of an evidence event (fields that fit, declaration order)."""
        return {f.name: decoded_value(v) for f, v in self.values(payload)}


@dataclass
class PulseDef:
    id: str
    code: int
    period_us: int | None = None
    jitter_us: int | None = None


@dataclass
class ServiceDef:
    name: str
    contract_id: str
    messages: dict[str, MsgDef] = field(default_factory=dict)   # requests and replies by id
    pulses: list[PulseDef] = field(default_factory=list)
    initial_state: str | None = None
    transitions: list[tuple[str, str, str]] = field(default_factory=list)

    def request_by_type(self, mtype: int) -> MsgDef | None:
        for m in self.messages.values():
            if not m.is_reply and m.type == mtype:
                return m
        return None

    def reply_by_type(self, mtype: int) -> MsgDef | None:
        for m in self.messages.values():
            if m.is_reply and m.type == mtype:
                return m
        return None

    def pulse_by_code(self, code: int) -> PulseDef | None:
        for p in self.pulses:
            if p.code == code:
                return p
        return None

    def pulse_by_id(self, pid: str) -> PulseDef | None:
        for p in self.pulses:
            if p.id == pid:
                return p
        return None

    @property
    def has_protocol(self) -> bool:
        return self.initial_state is not None

    @property
    def states(self) -> set[str]:
        s = {self.initial_state} if self.initial_state else set()
        for frm, _, to in self.transitions:
            s.add(frm)
            s.add(to)
        return s

    def build_stub_reply(self, request: bytes) -> tuple[int, bytes, str | None]:
        """Mirror of ``keel_contracts_build_stub_reply``.

        Returns ``(status, reply_bytes, reply_id)``: status ``-1`` when the request type is
        unknown, ``0`` when the request has no reply, ``1`` when ``reply_bytes`` is valid.
        The reply is ``size_min`` bytes (grown to cover every stubbed field), zero filled, with
        its type at offset 0; constrained fields without a stub line get a contract-valid
        default (eq, else first oneof, else the range lower bound when 0 is out of range); then
        ``stub`` lines apply: constants, or ``$req.<field>`` copied with numeric conversion
        (left at the default when the request lacks the field or is too short for it).
        """
        if len(request) < 2:
            return -1, b"", None
        req = self.request_by_type(struct.unpack_from("<H", request, 0)[0])
        if req is None:
            return -1, b"", None
        if req.reply is None:
            return 0, b"", None
        rep = self.messages[req.reply]
        size = rep.size_min
        for stub in rep.stubs:
            target = rep.field_named(stub.field)
            if target is not None:
                size = max(size, target.offset + target.width)
        buf = bytearray(max(size, 2))
        struct.pack_into("<H", buf, 0, rep.type)
        for fd in rep.fields:
            default = _stub_default(fd)
            if default is not None and fd.fits(size):
                fd.encode(buf, default)
        for stub in rep.stubs:
            target = rep.field_named(stub.field)
            if target is None:
                continue
            if stub.request_field is None:
                target.encode(buf, stub.number if stub.number is not None else 0)
                continue
            src = req.field_named(stub.request_field)
            value = src.read(request) if src is not None else None
            if value is not None:
                target.encode(buf, value)
        return 1, bytes(buf), rep.id


def compare(a: Number, b: Number, ftype: str) -> int | None:
    """``kval_cmp``: -1/0/1, or None when unordered (NaN).  Floats compare as doubles, rounded
    to single precision first for f32 fields; integers compare exactly."""
    if isinstance(a, float) or isinstance(b, float):
        x, y = float(a), float(b)
        if ftype == "f32":
            x, y = round_f32(x), round_f32(y)
        if math.isnan(x) or math.isnan(y):
            return None
        return -1 if x < y else (1 if x > y else 0)
    return -1 if a < b else (1 if a > b else 0)


def _stub_default(fd: FieldDef) -> Number | None:
    if fd.eq is not None:
        return fd.eq
    if fd.oneof:
        return fd.oneof[0]
    if fd.range is not None:
        lo, hi = fd.range
        if compare(0, lo, fd.ftype) == -1 or compare(0, hi, fd.ftype) == 1:
            return lo
    return None


@dataclass
class Contracts:
    services: list[ServiceDef] = field(default_factory=list)

    def service(self, name: str) -> ServiceDef | None:
        for s in self.services:
            if s.name == name:
                return s
        return None

    @property
    def contract_ids(self) -> list[str]:
        return [s.contract_id for s in self.services]


# ---------------------------------------------------------------------------------------- lexing


def tokenize(text: str) -> Iterable[tuple[int, list[str]]]:
    """Yield ``(line_no, tokens)`` for every non-blank, non-comment line (shared with KST)."""
    for no, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if line:
            yield no, line.split()


def parse_int(tok: str, line: int, what: str) -> int:
    try:
        return int(tok, 0)
    except ValueError:
        try:
            f = float(tok)
        except ValueError:
            raise KctError(line, f"{what}: expected an integer, got '{tok}'") from None
        if not f.is_integer():
            raise KctError(line, f"{what}: expected an integer, got '{tok}'")
        return int(f)


_HEX_INT = re.compile(r"^[+-]?0[xX][0-9a-fA-F]+$")
_DEC_INT = re.compile(r"^[+-]?[0-9]+$")
_DEC_FLOAT = re.compile(r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")


def parse_number(tok: str, line: int, what: str) -> Number:
    """A KCT number (``kval_parse``): decimal or ``0x`` hex integers stay exact ``int``s,
    decimal floats (``1.5``, ``-2e3``) become ``float``; ``inf``/``nan`` are rejected."""
    if _HEX_INT.match(tok):
        mag = int(tok.lstrip("+-")[2:], 16)
        value = -mag if tok.startswith("-") else mag
    elif _DEC_INT.match(tok):
        value = int(tok)
    elif _DEC_FLOAT.match(tok):
        f = float(tok)
        if not math.isfinite(f):
            raise KctError(line, f"{what}: number out of range '{tok}'")
        return f
    else:
        raise KctError(line, f"{what}: expected a number, got '{tok}'")
    if not INT64_MIN <= value <= UINT64_MAX:
        raise KctError(line, f"{what}: number out of range '{tok}'")
    return value


def _check_name(tok: str, line: int, what: str, limit: int = MAX_NAME) -> str:
    if len(tok) > limit:
        raise KctError(line, f"{what} '{tok[:20]}...' longer than {limit} characters")
    return tok


# --------------------------------------------------------------------------------------- parsing


def parse_kct(text: str) -> Contracts:
    """Parse KCT v1 text.  Raises :class:`KctError` with ``"line N: reason"`` on failure."""
    contracts = Contracts()
    current: ServiceDef | None = None
    seen_header = False
    last_line = 0

    for no, tok in tokenize(text):
        last_line = no
        kw = tok[0]
        if not seen_header:
            if tok != ["kct", "1"]:
                raise KctError(no, "expected header 'kct 1'")
            seen_header = True
            continue

        if kw == "service":
            if current is not None:
                raise KctError(no, f"'service' inside service '{current.name}' (missing 'end')")
            if len(tok) != 3:
                raise KctError(no, "usage: service <service-name> <contract-id>")
            if len(contracts.services) >= MAX_SERVICES:
                raise KctError(no, f"too many services (max {MAX_SERVICES})")
            name = _check_name(tok[1], no, "service name", MAX_SERVICE_NAME)
            if contracts.service(name) is not None:
                raise KctError(no, f"duplicate service '{name}'")
            current = ServiceDef(name=name, contract_id=_check_name(tok[2], no, "contract id"))
            continue

        if current is None:
            raise KctError(no, f"'{kw}' outside of a service block")

        if kw == "end":
            if len(tok) != 1:
                raise KctError(no, "'end' takes no arguments")
            _finish_service(current, no)
            contracts.services.append(current)
            current = None
        elif kw in ("msg", "rmsg"):
            _parse_msg(current, tok, no, is_reply=(kw == "rmsg"))
        elif kw == "field":
            _parse_field(current, tok, no)
        elif kw == "stub":
            _parse_stub(current, tok, no)
        elif kw == "pulse":
            _parse_pulse(current, tok, no)
        elif kw == "state":
            if len(tok) != 3 or tok[1] != "initial":
                raise KctError(no, "usage: state initial <STATE>")
            if current.initial_state is not None:
                raise KctError(no, "initial state declared twice")
            current.initial_state = _check_name(tok[2], no, "state name")
        elif kw == "trans":
            if len(tok) != 4:
                raise KctError(no, "usage: trans <FROM> <MSG_ID> <TO>")
            if len(current.transitions) >= MAX_TRANSITIONS:
                raise KctError(no, f"too many transitions (max {MAX_TRANSITIONS})")
            frm, msg, to = (_check_name(t, no, "name") for t in tok[1:])
            current.transitions.append((frm, msg, to))
            if len(current.states) > MAX_STATES:
                raise KctError(no, f"too many states (max {MAX_STATES})")
        else:
            raise KctError(no, f"unknown directive '{kw}'")

    if not seen_header:
        raise KctError(1, "empty contract text (expected 'kct 1')")
    if current is not None:
        raise KctError(last_line, f"service '{current.name}' is missing 'end'")
    return contracts


def _parse_msg(svc: ServiceDef, tok: list[str], no: int, is_reply: bool) -> None:
    kw = tok[0]
    if len(tok) < 7 or tok[2] != "type" or tok[4] != "size":
        raise KctError(no, f"usage: {kw} <ID> type <u16> size <min> <max> ...")
    mid = _check_name(tok[1], no, "message id")
    if mid in svc.messages:
        raise KctError(no, f"duplicate message id '{mid}'")
    if len(svc.messages) >= MAX_MESSAGES:
        raise KctError(no, f"too many messages and replies (max {MAX_MESSAGES})")
    mtype = parse_int(tok[3], no, "type")
    if not 0 <= mtype <= 0xFFFF:
        raise KctError(no, f"type {tok[3]} does not fit in u16")
    size_min = parse_int(tok[5], no, "size min")
    size_max = parse_int(tok[6], no, "size max")
    if size_min < 0 or size_max < size_min:
        raise KctError(no, f"invalid size range {size_min}..{size_max}")
    for other in svc.messages.values():
        if other.is_reply == is_reply and other.type == mtype:
            raise KctError(no, f"type 0x{mtype:04x} already used by '{other.id}'")
    m = MsgDef(id=mid, type=mtype, size_min=size_min, size_max=size_max, is_reply=is_reply, line=no)
    i = 7
    while i < len(tok):
        opt = tok[i]
        if is_reply:
            raise KctError(no, f"unexpected '{opt}' on rmsg")
        if i + 1 >= len(tok):
            raise KctError(no, f"'{opt}' needs a value")
        val = tok[i + 1]
        if opt == "reply":
            m.reply = _check_name(val, no, "reply id")
        elif opt == "within_us":
            m.within_us = parse_int(val, no, "within_us")
            if m.within_us <= 0:
                raise KctError(no, "within_us must be positive")
        elif opt == "min_prio":
            m.min_prio = parse_int(val, no, "min_prio")
            if not 0 <= m.min_prio <= 255:
                raise KctError(no, "min_prio must be 0..255")
        else:
            raise KctError(no, f"unknown msg option '{opt}'")
        i += 2
    svc.messages[mid] = m


def _parse_field(svc: ServiceDef, tok: list[str], no: int) -> None:
    if len(tok) < 5:
        raise KctError(no, "usage: field <MSG_OR_REPLY_ID> <name> <ftype> <offset> [constraints]")
    msg = svc.messages.get(tok[1])
    if msg is None:
        raise KctError(no, f"field for unknown message '{tok[1]}'")
    name = _check_name(tok[2], no, "field name")
    ftype = tok[3]
    if ftype not in FIELD_TYPES:
        raise KctError(no, f"unknown field type '{ftype}'")
    offset = parse_int(tok[4], no, "offset")
    if offset < 0:
        raise KctError(no, "offset must be >= 0")
    if msg.field_named(name) is not None:
        raise KctError(no, f"duplicate field '{name}' in '{msg.id}'")
    if len(msg.fields) >= MAX_FIELDS:
        raise KctError(no, f"too many fields in '{msg.id}' (max {MAX_FIELDS})")
    fd = FieldDef(name=name, ftype=ftype, offset=offset)
    if offset + fd.width > msg.size_max:
        raise KctError(no, f"field '{name}' ends at byte {offset + fd.width}, beyond size {msg.size_max}")
    i = 5
    while i < len(tok):
        opt = tok[i]
        if opt == "monotonic":
            fd.monotonic = True
            i += 1
            continue
        if opt == "eq":
            if i + 1 >= len(tok):
                raise KctError(no, "'eq' needs a value")
            fd.eq = parse_number(tok[i + 1], no, "eq")
            i += 2
        elif opt == "range":
            if i + 2 >= len(tok):
                raise KctError(no, "'range' needs <lo> <hi>")
            lo = parse_number(tok[i + 1], no, "range lo")
            hi = parse_number(tok[i + 2], no, "range hi")
            if lo > hi:
                raise KctError(no, f"range lo {tok[i + 1]} > hi {tok[i + 2]}")
            fd.range = (lo, hi)
            i += 3
        elif opt == "oneof":
            if i + 1 >= len(tok):
                raise KctError(no, "'oneof' needs a comma separated list")
            items = [s for s in tok[i + 1].split(",") if s]
            if not items:
                raise KctError(no, "'oneof' list is empty")
            fd.oneof = tuple(parse_number(s, no, "oneof") for s in items)
            i += 2
        else:
            raise KctError(no, f"unknown field option '{opt}'")
    msg.fields.append(fd)


def _parse_stub(svc: ServiceDef, tok: list[str], no: int) -> None:
    if len(tok) != 4:
        raise KctError(no, "usage: stub <REPLY_ID> <field-name> <number | $req.<field>>")
    msg = svc.messages.get(tok[1])
    if msg is None:
        raise KctError(no, f"stub for unknown reply '{tok[1]}'")
    if msg.field_named(tok[2]) is None:
        raise KctError(no, f"stub refers to unknown field '{tok[2]}' of '{msg.id}'")
    val = tok[3]
    if val.startswith("$req."):
        ref = val[len("$req."):]
        if not ref:
            raise KctError(no, "'$req.' needs a field name")
        msg.stubs.append(StubValue(field=tok[2], request_field=ref))
    else:
        msg.stubs.append(StubValue(field=tok[2], number=parse_number(val, no, "stub value")))


def _parse_pulse(svc: ServiceDef, tok: list[str], no: int) -> None:
    if len(tok) not in (4, 8) or tok[2] != "code":
        raise KctError(no, "usage: pulse <ID> code <n> [period_us <n> jitter_us <n>]")
    if len(svc.pulses) >= MAX_PULSES:
        raise KctError(no, f"too many pulses (max {MAX_PULSES})")
    pid = _check_name(tok[1], no, "pulse id")
    if svc.pulse_by_id(pid) is not None:
        raise KctError(no, f"duplicate pulse '{pid}'")
    code = parse_int(tok[3], no, "pulse code")
    if not -128 <= code <= 127:
        raise KctError(no, f"pulse code {code} does not fit in a signed byte")
    p = PulseDef(id=pid, code=code)
    if len(tok) == 8:
        if tok[4] != "period_us" or tok[6] != "jitter_us":
            raise KctError(no, "usage: pulse <ID> code <n> [period_us <n> jitter_us <n>]")
        p.period_us = parse_int(tok[5], no, "period_us")
        p.jitter_us = parse_int(tok[7], no, "jitter_us")
        if p.period_us <= 0 or p.jitter_us < 0:
            raise KctError(no, "period_us must be > 0 and jitter_us >= 0")
    svc.pulses.append(p)


def _finish_service(svc: ServiceDef, no: int) -> None:
    """Cross-reference checks that need the whole service block."""
    for m in svc.messages.values():
        if m.reply is not None:
            rep = svc.messages.get(m.reply)
            if rep is None:
                raise KctError(m.line, f"'{m.id}' replies with unknown message '{m.reply}'")
        # "$req.<field>" may name a field that only some of the requests answered by this reply
        # carry (BRAKE_ACK.seq copies BRAKE_REQ.seq; BRAKE_INIT has no seq).  Missing fields are
        # written as 0 when the stub reply is built, exactly like the C engine.
    if svc.transitions and svc.initial_state is None:
        raise KctError(no, f"service '{svc.name}' has transitions but no 'state initial'")
    for _, msg, _ in svc.transitions:
        target = svc.messages.get(msg)
        if target is None or target.is_reply:
            raise KctError(no, f"transition on unknown message '{msg}'")
