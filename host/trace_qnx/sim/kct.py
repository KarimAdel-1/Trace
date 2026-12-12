"""KCT v1 parser and payload codec for the simulator (PROTOCOL.md section 2).

This is an independent Python implementation of what ``libtrace-engine`` does with
``trc_contracts_parse``: it reads the compiled, line-oriented contract text that the host sends
with ``LOAD`` and produces an immutable in-memory model.  The simulator never sees YAML; it is
deliberately fed exactly what a real agent is fed, so a contract that works against the simulator
was transported and parsed the same way it will be on a QNX target.

The lexer, every check and every error text (``"line N: reason"``) are a port of
``target/engine/src/kct_parse.c``: the simulator accepts exactly the bundles trace-agent accepts.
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
MAX_TYPE_AT = 62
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
    type_at: int = 0                                            # offset of the 16-bit message type

    def has_type(self, data: bytes) -> bool:
        return len(data) >= self.type_at + 2

    def read_type(self, data: bytes) -> int:
        return struct.unpack_from("<H", data, self.type_at)[0] if self.has_type(data) else 0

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
        """Mirror of ``trc_contracts_build_stub_reply``.

        Returns ``(status, reply_bytes, reply_id)``: status ``-1`` when the request type is
        unknown, ``0`` when the request has no reply, ``1`` when ``reply_bytes`` is valid.
        The reply is ``size_min`` bytes (grown to cover every stubbed field), zero filled, with
        its type at the service's type offset; constrained fields without a stub line get a contract-valid
        default (eq, else first oneof, else the range lower bound when 0 is out of range); then
        ``stub`` lines apply: constants, or ``$req.<field>`` copied with numeric conversion
        (left at the default when the request lacks the field or is too short for it).
        """
        if not self.has_type(request):
            return -1, b"", None
        req = self.request_by_type(self.read_type(request))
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
        struct.pack_into("<H", buf, self.type_at, rep.type)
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
    """Yield ``(line_no, tokens)`` for every non-blank, non-comment line.  Used by the KST
    parser; KCT has its own lexer (:func:`_kct_lines`) that mirrors the engine byte for byte."""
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


_HEX_INT = re.compile(r"[+-]?0[xX][0-9a-fA-F]+\Z")
_DEC_INT = re.compile(r"[+-]?[0-9]+\Z")
_DEC_FLOAT = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")


def kval_parse(tok: str) -> tuple[int, Number | None]:
    """The engine's ``kval_parse``: ``(0, value)``, ``(-1, None)`` for bad syntax or
    ``(-2, None)`` when out of range (integers outside INT64_MIN..UINT64_MAX, non-finite
    floats).  Decimal and ``0x`` hex integers stay exact ``int``; decimal floats are ``float``;
    ``inf``, ``nan``, hex floats, ``_`` separators and ``0o``/``0b`` prefixes are rejected."""
    if _HEX_INT.match(tok) or _DEC_INT.match(tok):
        digits = tok.lstrip("+-")
        mag = int(digits[2:], 16) if digits[:2] in ("0x", "0X") else int(digits)
        if mag > UINT64_MAX:
            return -2, None
        if tok.startswith("-") and mag:
            if mag > 1 << 63:
                return -2, None
            return 0, -mag
        return 0, mag
    if tok[:1] in ("+", "-") and tok[1:3] in ("0x", "0X"):
        return -1, None
    if _DEC_FLOAT.match(tok):
        f = float(tok)
        return (0, f) if math.isfinite(f) else (-2, None)
    return -1, None


def parse_number(tok: str, line: int, what: str) -> Number:
    """A KCT number (``kval_parse``); raises :class:`KctError` when it is not one."""
    rc, value = kval_parse(tok)
    if rc == -1:
        raise KctError(line, f"{what}: expected a number, got '{tok}'")
    if rc == -2:
        raise KctError(line, f"{what}: number out of range '{tok}'")
    return value  # type: ignore[return-value]


def fits(value: Number, ftype: str) -> bool:
    """``kval_fits``: integers within the field type, any finite number for floats (f32:
    magnitude at most FLT_MAX)."""
    if FIELD_TYPES[ftype][2]:
        d = float(value)
        return math.isfinite(d) and (ftype == "f64" or abs(d) <= FLT_MAX)
    if isinstance(value, float):
        return False
    lo, hi = INT_LIMITS[ftype]
    return lo <= value <= hi


# --------------------------------------------------------------------------------------- parsing
#
# A line-for-line port of target/engine/src/kct_parse.c: the same lexer (lines end at '\n', one
# trailing '\r' is dropped, '#' starts a comment, tokens are separated by spaces and tabs only,
# control characters, NUL bytes, lines over 4095 bytes and more than 32 tokens are errors, a UTF-8
# BOM is skipped), the same checks in the same order and the same "line N: reason" texts.  A
# bundle the simulator accepts is a bundle trace-agent accepts, and a bundle it rejects fails with
# the error the agent would report (host/tests/test_sim_kct_parity.py checks both).

KCT_LINE_MAX = 4096          # line buffer incl. NUL
KCT_MAX_TOKENS = 32
MAX_ONEOF = 32
_MSG_TEXT_MAX = 319          # char msg[320] in the parser
_TOKEN = re.compile(rb"[^ \t]+")
_IDENT = re.compile(r"[A-Za-z0-9_]+\Z")
_FTYPE_LIST = "u8, u16, u32, u64, i8, i16, i32, i64, f32 or f64"


class _Fail(Exception):
    def __init__(self, line: int, reason: str) -> None:
        super().__init__(reason)
        self.line = line
        self.reason = reason


def _clip(text: str) -> str:
    """The engine formats reasons into a 320-byte buffer."""
    raw = text.encode("utf-8", "surrogateescape")
    if len(raw) <= _MSG_TEXT_MAX:
        return text
    return raw[:_MSG_TEXT_MAX].decode("utf-8", "replace")


def _pfx(s: str, n: int) -> str:
    """``%.<n>s`` (bytes)."""
    return s.encode("utf-8", "surrogateescape")[:n].decode("utf-8", "replace")


def _blen(s: str) -> int:
    return len(s.encode("utf-8", "surrogateescape"))


def _kct_lines(text: str) -> Iterable[tuple[int, list[str]]]:
    """``read_line``: yield ``(line_no, tokens)`` for every line, blank ones included."""
    data = text.encode("utf-8", "surrogateescape")
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    if not data:
        return
    lines = data.split(b"\n")
    if data.endswith(b"\n"):
        lines.pop()
    for no, raw in enumerate(lines, start=1):
        nul = raw.find(b"\0")
        if nul != -1 and nul < KCT_LINE_MAX:
            raise _Fail(no, "NUL byte in input")
        if len(raw) >= KCT_LINE_MAX:
            raise _Fail(no, f"line is longer than {KCT_LINE_MAX - 1} characters")
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        raw = raw.split(b"#", 1)[0]
        toks: list[str] = []
        for i, m in enumerate(_TOKEN.finditer(raw)):
            if i == KCT_MAX_TOKENS:
                raise _Fail(no, f"too many tokens on one line (limit {KCT_MAX_TOKENS})")
            for b in m.group():
                if b < 0x20 or b == 0x7F:
                    raise _Fail(no, f"unexpected control character 0x{b:02x}")
            toks.append(m.group().decode("utf-8", "surrogateescape"))
        yield no, toks


class _KctParser:
    def __init__(self) -> None:
        self.line = 0
        self.tok: list[str] = []
        self.have_header = False
        self.contracts = Contracts()
        self.cur: ServiceDef | None = None
        # Per open service: declaration lines and parse-time bookkeeping the model lacks.
        self.svc_line = 0
        self.lines: dict[str, int] = {}             # msg id -> line
        self.svc_lines: dict[str, int] = {}         # service name -> line
        self.stub_lines: dict[tuple[str, str], int] = {}
        self.trans_lines: list[int] = []
        self.states: list[str] = []

    def fail(self, reason: str, line: int | None = None) -> None:
        raise _Fail(self.line if line is None else line, reason)

    # ------------------------------------------------------------------- token checks

    def check_ident(self, what: str, s: str, digit_first_ok: bool) -> None:
        n = _blen(s)
        if n > MAX_NAME:
            self.fail(f"{what} '{_pfx(s, 24)}...' is {n} characters long; the limit is {MAX_NAME}")
        if not _IDENT.match(s) or (not digit_first_ok and s[0].isdigit()):
            self.fail(f"{what} '{s}' is not a valid name (use letters, digits and '_'"
                      f"{'' if digit_first_ok else ', not starting with a digit'})")

    def check_name(self, what: str, s: str) -> None:
        self.check_ident(what, s, False)

    def check_id(self, what: str, s: str) -> None:
        self.check_ident(what, s, True)

    def tok_uint(self, tok: str, hi: int, what: str) -> int:
        rc, v = kval_parse(tok)
        if rc == -1:
            self.fail(f"{what}: '{tok}' is not a number")
        if rc == 0 and isinstance(v, float):
            self.fail(f"{what} must be an integer, got '{tok}'")
        if rc == -2 or v < 0 or v > hi:  # type: ignore[operator]
            self.fail(f"{what} {tok} is out of range (0..{hi})")
        return v  # type: ignore[return-value]

    def tok_int(self, tok: str, lo: int, hi: int, what: str) -> int:
        rc, v = kval_parse(tok)
        if rc == -1:
            self.fail(f"{what}: '{tok}' is not a number")
        if rc == 0 and isinstance(v, float):
            self.fail(f"{what} must be an integer, got '{tok}'")
        if rc == -2 or not lo <= v <= hi:  # type: ignore[operator]
            self.fail(f"{what} {tok} is out of range ({lo}..{hi})")
        return v  # type: ignore[return-value]

    def tok_value(self, tok: str, what: str) -> Number:
        rc, v = kval_parse(tok)
        if rc == -1:
            self.fail(f"{what} '{tok}' is not a number (decimal, 0x hex or decimal float)")
        if rc == -2:
            self.fail(f"{what} '{tok}' is out of range")
        return v  # type: ignore[return-value]

    def require_service(self, directive: str) -> ServiceDef:
        if self.cur is None:
            self.fail(f"'{directive}' outside of a service block (start one with "
                      f"'service <name> <contract-id>')")
        return self.cur  # type: ignore[return-value]

    def check_unique_id(self, ident: str) -> None:
        s = self.cur
        assert s is not None
        if ident in s.messages:
            self.fail(f"duplicate id '{ident}' (already declared on line {self.lines[ident]})")
        if s.pulse_by_id(ident) is not None:
            self.fail(f"duplicate id '{ident}' (already declared as a pulse)")

    # ------------------------------------------------------------------- directives

    def d_kct(self) -> None:
        if self.have_header:
            self.fail("duplicate 'kct' header")
        if len(self.tok) != 2:
            self.fail("expected 'kct 1'")
        ver = self.tok_uint(self.tok[1], 0xFFFFFFFF, "KCT version")
        if ver != 1:
            self.fail(f"unsupported KCT version {ver} (this engine reads version 1)")
        self.have_header = True

    def d_service(self) -> None:
        tok = self.tok
        if len(tok) != 3 and (len(tok) != 5 or tok[3] != "type_at"):
            self.fail("expected 'service <service-name> <contract-id> [type_at <offset>]'")
        at = 0
        if len(tok) == 5:
            at = self.tok_uint(tok[4], UINT64_MAX, "type_at")
            if at > MAX_TYPE_AT:
                self.fail(f"type_at {at} is too large; the limit is {MAX_TYPE_AT}")
        if self.cur is not None:
            self.fail(f"service '{self.cur.name}' (opened on line {self.svc_line}) is still open; "
                      f"close it with 'end' first")
        if len(self.contracts.services) >= MAX_SERVICES:
            self.fail(f"too many services (limit {MAX_SERVICES})")
        name, cid = tok[1], tok[2]
        n = _blen(name)
        if n > MAX_SERVICE_NAME:
            self.fail(f"service name '{_pfx(name, 24)}...' is {n} characters long; the limit is "
                      f"{MAX_SERVICE_NAME}")
        n = _blen(cid)
        if n > MAX_NAME:
            self.fail(f"contract id '{_pfx(cid, 24)}...' is {n} characters long; the limit is "
                      f"{MAX_NAME}")
        if not _IDENT.match(cid):
            self.fail(f"contract id '{cid}' may only contain letters, digits and '_'")
        if self.contracts.service(name) is not None:
            self.fail(f"duplicate service '{name}' (already declared on line {self.svc_lines[name]})")
        self.cur = ServiceDef(name=name, contract_id=cid, type_at=at)
        self.svc_line = self.line
        self.lines, self.stub_lines, self.trans_lines, self.states = {}, {}, [], []

    def d_msg(self, is_reply: bool) -> None:
        d = "rmsg" if is_reply else "msg"
        s = self.require_service(d)
        tok = self.tok
        if len(tok) < 7 or tok[2] != "type" or tok[4] != "size":
            self.fail(f"expected '{d} <ID> type <u16> size <min> <max>"
                      f"{'' if is_reply else ' [reply <REPLY_ID>] [within_us <n>] [min_prio <n>]'}'")
        self.check_id("message id", tok[1])
        self.check_unique_id(tok[1])
        if len(s.messages) >= MAX_MESSAGES:
            self.fail(f"too many messages and replies in service {s.name} (limit {MAX_MESSAGES})")
        mid = tok[1]
        mtype = self.tok_uint(tok[3], UINT64_MAX, "type")
        if mtype > 0xFFFF:
            self.fail(f"{d} {mid}: type {tok[3]} does not fit in 16 bits")
        for other in s.messages.values():
            if other.type == mtype and other.is_reply == is_reply:
                self.fail(f"{d} {mid}: type 0x{mtype:04x} is already used by {other.id} "
                          f"(line {self.lines[other.id]})")
        smin = self.tok_uint(tok[5], 0xFFFFFFFF, "minimum size")
        smax = self.tok_uint(tok[6], 0xFFFFFFFF, "maximum size")
        if smin < s.type_at + 2:
            self.fail(f"{d} {mid}: minimum size {smin} is too small; every message has its 2-byte "
                      f"type at offset {s.type_at}")
        if smin > smax:
            self.fail(f"{d} {mid}: minimum size {smin} is greater than maximum size {smax}")
        m = MsgDef(id=mid, type=mtype, size_min=smin, size_max=smax, is_reply=is_reply,
                   line=self.line)
        i = 7
        while i < len(tok):
            key = tok[i]
            if is_reply:
                self.fail(f"rmsg {mid}: unexpected '{key}' (rmsg takes no options)")
            if i + 1 >= len(tok):
                self.fail(f"msg {mid}: '{key}' needs a value")
            if key == "reply":
                if m.reply is not None:
                    self.fail(f"msg {mid}: duplicate 'reply'")
                self.check_id("reply id", tok[i + 1])
                m.reply = tok[i + 1]
            elif key == "within_us":
                if m.within_us is not None:
                    self.fail(f"msg {mid}: duplicate 'within_us'")
                v = self.tok_uint(tok[i + 1], 0xFFFFFFFF * 1000, "within_us")
                if v == 0:
                    self.fail(f"msg {mid}: within_us must be at least 1")
                m.within_us = v
            elif key == "min_prio":
                if m.min_prio is not None:
                    self.fail(f"msg {mid}: duplicate 'min_prio'")
                m.min_prio = self.tok_uint(tok[i + 1], 255, "min_prio")
            else:
                self.fail(f"msg {mid}: unknown option '{key}' (expected reply, within_us or min_prio)")
            i += 2
        if m.within_us is not None and m.reply is None:
            self.fail(f"msg {mid}: within_us needs a 'reply' (the deadline is measured until the "
                      f"reply arrives)")
        s.messages[mid] = m
        self.lines[mid] = self.line

    def parse_oneof(self, lst: str, fname: str) -> tuple[Number, ...]:
        vals: list[Number] = []
        rest = lst
        while True:
            item, comma, after = rest.partition(",")
            if not item:
                self.fail(f"field {fname}: empty value in oneof list '{lst}'")
            if _blen(item) >= 64:
                self.fail(f"field {fname}: oneof value '{_pfx(rest, 20)}...' is too long")
            if len(vals) == MAX_ONEOF:
                self.fail(f"field {fname}: oneof list has more than {MAX_ONEOF} values")
            vals.append(self.tok_value(item, "oneof value"))
            if not comma:
                return tuple(vals)
            rest = after

    def d_field(self) -> None:
        s = self.require_service("field")
        tok = self.tok
        if len(tok) < 5:
            self.fail("expected 'field <MSG_OR_REPLY_ID> <name> <ftype> <offset> [eq <v>] "
                      "[range <lo> <hi>] [oneof <v1,v2,...>] [monotonic]'")
        m = s.messages.get(tok[1])
        if m is None:
            if s.pulse_by_id(tok[1]) is not None:
                self.fail(f"'{tok[1]}' is a pulse; pulses have no fields")
            self.fail(f"field for unknown message '{tok[1]}' (declare it with msg/rmsg before its "
                      f"fields)")
        assert m is not None
        self.check_name("field name", tok[2])
        if m.field_named(tok[2]) is not None:
            self.fail(f"duplicate field '{tok[2]}' in {m.id}")
        if len(m.fields) >= MAX_FIELDS:
            self.fail(f"too many fields in {m.id} (limit {MAX_FIELDS})")
        if tok[3] not in FIELD_TYPES:
            self.fail(f"unknown field type '{tok[3]}' (expected {_FTYPE_LIST})")
        off = self.tok_uint(tok[4], 0xFFFFFFFF, "offset")
        f = FieldDef(name=tok[2], ftype=tok[3], offset=off)
        w = f.width
        if off + w > m.size_max:
            self.fail(f"field {m.id}.{f.name} ({f.ftype} at offset {off}) extends past the maximum "
                      f"size of {m.id} ({m.size_max} bytes)")
        for o in m.fields:
            if off < o.offset + o.width and o.offset < off + w:
                self.fail(f"field {m.id}.{f.name} (bytes {off}..{off + w - 1}) overlaps "
                          f"{m.id}.{o.name} (bytes {o.offset}..{o.offset + o.width - 1})")
        i = 5
        while i < len(tok):
            key = tok[i]
            if key == "monotonic":
                if f.monotonic:
                    self.fail(f"field {f.name}: duplicate '{key}'")
                f.monotonic = True
                i += 1
            elif key == "eq":
                if f.eq is not None:
                    self.fail(f"field {f.name}: duplicate '{key}'")
                if i + 1 >= len(tok):
                    self.fail(f"field {f.name}: '{key}' needs a value")
                f.eq = self.tok_value(tok[i + 1], "eq value")
                i += 2
            elif key == "range":
                if f.range is not None:
                    self.fail(f"field {f.name}: duplicate '{key}'")
                if i + 2 >= len(tok):
                    self.fail(f"field {f.name}: 'range' needs two values <lo> <hi>")
                lo = self.tok_value(tok[i + 1], "range lower bound")
                hi = self.tok_value(tok[i + 2], "range upper bound")
                if compare(lo, hi, "f64") == 1:
                    self.fail(f"field {f.name}: range lower bound {tok[i + 1]} is greater than "
                              f"upper bound {tok[i + 2]}")
                f.range = (lo, hi)
                i += 3
            elif key == "oneof":
                if f.oneof is not None:
                    self.fail(f"field {f.name}: duplicate '{key}'")
                if i + 1 >= len(tok):
                    self.fail(f"field {f.name}: '{key}' needs a value")
                f.oneof = self.parse_oneof(tok[i + 1], f.name)
                i += 2
            else:
                self.fail(f"field {f.name}: unknown constraint '{key}' (expected eq, range, oneof "
                          f"or monotonic)")
        m.fields.append(f)

    def d_stub(self) -> None:
        s = self.require_service("stub")
        tok = self.tok
        if len(tok) != 4:
            self.fail("expected 'stub <REPLY_ID> <field-name> <number | $req.<request-field>>'")
        m = s.messages.get(tok[1])
        if m is None:
            self.fail(f"stub for unknown reply '{tok[1]}' (declare it with rmsg first)")
        assert m is not None
        if not m.is_reply:
            self.fail(f"stub target '{m.id}' is a request message; stub lines describe replies (rmsg)")
        target = m.field_named(tok[2])
        if target is None:
            self.fail(f"stub refers to unknown field '{tok[2]}' of {m.id}")
        assert target is not None
        if (m.id, tok[2]) in self.stub_lines:
            self.fail(f"duplicate stub for {m.id}.{tok[2]} (first on line "
                      f"{self.stub_lines[(m.id, tok[2])]})")
        val = tok[3]
        if val.startswith("$"):
            if not val.startswith("$req."):
                self.fail(f"stub value '{val}' must be a number or $req.<request-field>")
            self.check_name("request field", val[5:])
            m.stubs.append(StubValue(field=tok[2], request_field=val[5:]))
        else:
            v = self.tok_value(val, "stub value")
            if not fits(v, target.ftype):
                self.fail(f"stub value {val} does not fit {m.id}.{target.name} ({target.ftype})")
            m.stubs.append(StubValue(field=tok[2], number=v))
        self.stub_lines[(m.id, tok[2])] = self.line

    def d_pulse(self) -> None:
        s = self.require_service("pulse")
        tok = self.tok
        if len(tok) < 4 or tok[2] != "code":
            self.fail("expected 'pulse <ID> code <n> [period_us <n> jitter_us <n>]'")
        self.check_id("pulse id", tok[1])
        self.check_unique_id(tok[1])
        if len(s.pulses) >= MAX_PULSES:
            self.fail(f"too many pulses in service {s.name} (limit {MAX_PULSES})")
        code = self.tok_int(tok[3], -128, 127, "pulse code")
        other = s.pulse_by_code(code)
        if other is not None:
            self.fail(f"pulse {tok[1]}: code {code} is already used by pulse {other.id}")
        p = PulseDef(id=tok[1], code=code)
        i = 4
        while i < len(tok):
            key = tok[i]
            if i + 1 >= len(tok):
                self.fail(f"pulse {p.id}: '{key}' needs a value")
            if key == "period_us":
                if p.period_us is not None:
                    self.fail(f"pulse {p.id}: duplicate 'period_us'")
                v = self.tok_uint(tok[i + 1], 0xFFFFFFFF * 1000, "period_us")
                if v == 0:
                    self.fail(f"pulse {p.id}: period_us must be at least 1")
                p.period_us = v
            elif key == "jitter_us":
                if p.jitter_us is not None:
                    self.fail(f"pulse {p.id}: duplicate 'jitter_us'")
                p.jitter_us = self.tok_uint(tok[i + 1], 0xFFFFFFFF * 1000, "jitter_us")
            else:
                self.fail(f"pulse {p.id}: unknown option '{key}' (expected period_us or jitter_us)")
            i += 2
        if p.jitter_us is not None and p.period_us is None:
            self.fail(f"pulse {p.id}: jitter_us needs period_us")
        s.pulses.append(p)

    def add_state(self, name: str) -> None:
        if name in self.states:
            return
        self.check_name("state", name)
        assert self.cur is not None
        if len(self.states) >= MAX_STATES:
            self.fail(f"too many protocol states in service {self.cur.name} (limit {MAX_STATES})")
        self.states.append(name)

    def d_state(self) -> None:
        s = self.require_service("state")
        if len(self.tok) != 3 or self.tok[1] != "initial":
            self.fail("expected 'state initial <STATE>'")
        if s.initial_state is not None:
            self.fail(f"duplicate 'state initial' (already '{s.initial_state}')")
        self.add_state(self.tok[2])
        s.initial_state = self.tok[2]

    def d_trans(self) -> None:
        s = self.require_service("trans")
        tok = self.tok
        if len(tok) != 4:
            self.fail("expected 'trans <FROM> <MSG_ID> <TO>'")
        if len(s.transitions) >= MAX_TRANSITIONS:
            self.fail(f"too many transitions in service {s.name} (limit {MAX_TRANSITIONS})")
        self.check_id("message id", tok[2])
        self.add_state(tok[1])
        self.add_state(tok[3])
        s.transitions.append((tok[1], tok[2], tok[3]))
        self.trans_lines.append(self.line)

    def d_end(self) -> None:
        s = self.require_service("end")
        if len(self.tok) != 1:
            self.fail(f"unexpected '{self.tok[1]}' after 'end'")
        for m in s.messages.values():
            if m.reply is None:
                continue
            r = s.messages.get(m.reply)
            if r is None:
                self.fail(f"msg {m.id}: reply '{m.reply}' is not declared in service {s.name}",
                          m.line)
            elif not r.is_reply:
                self.fail(f"msg {m.id}: reply '{m.reply}' is a request message, not an rmsg", m.line)
        for i, (frm, mid, _) in enumerate(s.transitions):
            line = self.trans_lines[i]
            target = s.messages.get(mid)
            if target is None:
                self.fail(f"transition on unknown message '{mid}'", line)
            elif target.is_reply:
                self.fail(f"transition on reply '{mid}'; transitions are driven by request messages",
                          line)
            for j in range(i):
                if s.transitions[j][0] == frm and s.transitions[j][1] == mid:
                    self.fail(f"duplicate transition from '{frm}' on {mid} (first on line "
                              f"{self.trans_lines[j]})", line)
        if s.transitions and s.initial_state is None:
            self.fail(f"service {s.name} has transitions but no 'state initial <STATE>'")
        for r in s.messages.values():
            for st in r.stubs:
                if st.request_field is None:
                    continue
                answered = [m for m in s.messages.values() if m.reply == r.id]
                line = self.stub_lines[(r.id, st.field)]
                if not answered:
                    self.fail(f"stub {r.id}.{st.field} copies $req.{st.request_field}, but no message "
                              f"declares {r.id} as its reply", line)
                if all(m.field_named(st.request_field) is None for m in answered):
                    self.fail(f"stub {r.id}.{st.field} refers to unknown request field "
                              f"'{st.request_field}' (no request answered by {r.id} has it)", line)
        self.contracts.services.append(s)
        self.svc_lines[s.name] = self.svc_line
        self.cur = None

    def dispatch(self) -> None:
        d = self.tok[0]
        if d == "kct":
            self.d_kct()
            return
        if not self.have_header:
            self.fail(f"expected 'kct 1' header before '{d}'")
        handler = {
            "service": self.d_service, "msg": lambda: self.d_msg(False),
            "rmsg": lambda: self.d_msg(True), "field": self.d_field, "stub": self.d_stub,
            "pulse": self.d_pulse, "state": self.d_state, "trans": self.d_trans, "end": self.d_end,
        }.get(d)
        if handler is None:
            self.fail(f"unknown directive '{d}' (expected service, msg, rmsg, field, stub, pulse, "
                      f"state, trans or end)")
        handler()  # type: ignore[misc]

    def run(self, text: str) -> Contracts:
        for no, tok in _kct_lines(text):
            self.line = no
            if tok:
                self.tok = tok
                self.dispatch()
        if not self.have_header:
            self.fail("empty input; expected 'kct 1' header", self.line or 1)
        if self.cur is not None:
            self.fail(f"service '{self.cur.name}' (opened on line {self.svc_line}) is missing 'end'")
        return self.contracts


def parse_kct(text: str) -> Contracts:
    """Parse KCT v1 text exactly as ``trc_contracts_parse`` does.  Raises :class:`KctError`
    with the engine's ``"line N: reason"`` on failure."""
    try:
        return _KctParser().run(text)
    except _Fail as exc:
        raise KctError(exc.line, _clip(exc.reason)) from None
