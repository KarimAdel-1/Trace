"""Contract YAML -> validated model -> KCT v1 compiler (PROTOCOL.md sections 1 and 2).

All diagnostics carry the YAML line they refer to. The compiler keeps going after an error so
that one pass reports every problem in the file; KCT is only produced when there are no errors.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from .diagnostics import Diagnostic, DiagnosticSink
from .kct import fmt_type, render_kct
from .yamlnodes import YList, YMap, Validator, coerce_number, load_located, parse_number_text

# name -> (width in bytes, signed, is_float)
FIELD_TYPES: dict[str, tuple[int, bool, bool]] = {
    "u8": (1, False, False), "u16": (2, False, False), "u32": (4, False, False), "u64": (8, False, False),
    "i8": (1, True, False), "i16": (2, True, False), "i32": (4, True, False), "i64": (8, True, False),
    "f32": (4, True, True), "f64": (8, True, True),
}

CONTRACT_ID_RE = re.compile(r"^[a-z0-9_]+$")
MSG_ID_RE = re.compile(r"^[A-Z0-9_]+$")
FIELD_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
STATE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SERVICE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
STUB_REF_RE = re.compile(r"^\$request\.([A-Za-z_][A-Za-z0-9_]*)$")

# Engine limits (PROTOCOL.md section 2); exceeding them would be rejected on the target.
MAX_MESSAGES = 64       # messages + replies per service
MAX_FIELDS = 32
MAX_PULSES = 16
MAX_STATES = 32
MAX_TRANSITIONS = 128
MAX_NAME = 63
MAX_SERVICE = 127

QNX_IO_MAX = 0x200          # types below this collide with QNX _IO_* messages
PULSE_CODE_MIN, PULSE_CODE_MAX = 0, 127   # _PULSE_CODE_MINAVAIL .. _PULSE_CODE_MAXAVAIL
TYPE_BYTES = 2
MAX_TYPE_OFFSET = 62        # the recording library looks for the type in the first 64 bytes

TOP_KEYS = ("contract", "version", "service", "description", "type_offset", "messages", "replies", "pulses", "protocol")
MESSAGE_KEYS = ("id", "type", "size", "reply", "reply_within_us", "min_sender_priority", "fields", "description")
REPLY_KEYS = ("id", "type", "size", "fields", "stub", "description")
FIELD_KEYS = ("name", "offset", "type", "eq", "range", "oneof", "monotonic", "description")
PULSE_KEYS = ("id", "code", "period_us", "jitter_us", "description")


@dataclass
class CompileResult:
    ok: bool
    kct: str
    model: dict
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "error"]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "warning"]

    def to_dict(self) -> dict:
        return {"ok": self.ok, "kct": self.kct, "model": self.model,
                "diagnostics": [d.to_dict() for d in self.diagnostics]}


def type_bounds(ftype: str) -> tuple[float, float]:
    """Representable value range of a field type."""
    width, signed, is_float = FIELD_TYPES[ftype]
    if is_float:
        big = 3.4028234663852886e38 if width == 4 else 1.7976931348623157e308
        return -big, big
    bits = width * 8
    if signed:
        return -(2 ** (bits - 1)), 2 ** (bits - 1) - 1
    return 0, 2 ** bits - 1


def compile_yaml(text: str, path: str | None = None) -> CompileResult:
    """Compile one contract YAML document. ``path`` is only used for messages by callers."""
    sink = DiagnosticSink()
    doc = load_located(text, sink)
    if doc is None:
        return CompileResult(False, "", {}, sink.sorted())
    if not isinstance(doc, YMap):
        sink.error(1, "a contract file must be a YAML mapping with a 'contract:' key at the top level")
        return CompileResult(False, "", {}, sink.sorted())
    model = public_model(_ContractCompiler(sink).compile(doc))
    ok = not sink.has_errors
    return CompileResult(ok, render_kct([model]) if ok else "", model, sink.sorted())


class _ContractCompiler(Validator):
    def compile(self, doc: YMap) -> dict:
        self.check_keys(doc, TOP_KEYS, "contract")
        model: dict[str, Any] = {
            "id": self.name(doc, "contract", "contract id", pattern=CONTRACT_ID_RE, pattern_desc="[a-z0-9_]+"),
            "version": self.integer(doc, "version", "version", lo=1),
            "service": self.name(doc, "service", "service name", pattern=SERVICE_RE,
                                 pattern_desc="[A-Za-z0-9_./-]+ (no spaces)", maxlen=MAX_SERVICE),
            "description": self.text(doc, "description", "description"),
        }
        if model["version"] is None and "version" not in doc:
            model["version"] = 1

        self.type_offset = self.integer(doc, "type_offset", "type_offset", lo=0, hi=MAX_TYPE_OFFSET) or 0
        model["type_offset"] = self.type_offset

        # id -> (kind, line) for duplicate detection across messages, replies and pulses
        self.ids: dict[str, tuple[str, int]] = {}
        self.types: dict[tuple[str, int], tuple[str, int]] = {}   # requests and replies are separate
        self.pulse_codes: dict[int, str] = {}

        model["messages"] = self._list(doc, "messages", self._message)
        model["replies"] = self._list(doc, "replies", self._reply)
        model["pulses"] = self._list(doc, "pulses", self._pulse)

        if len(model["messages"]) + len(model["replies"]) > MAX_MESSAGES:
            self.error(doc.line_of("messages"), f"too many messages and replies "
                       f"({len(model['messages']) + len(model['replies'])} > {MAX_MESSAGES})")
        if len(model["pulses"]) > MAX_PULSES:
            self.error(doc.line_of("pulses"), f"too many pulses ({len(model['pulses'])} > {MAX_PULSES})")
        if not model["messages"] and not model["pulses"] and "messages" not in doc:
            self.warning(doc.line, "contract declares no messages and no pulses")

        self._cross_check_replies(model)
        model["protocol"] = self._protocol(doc, model)
        return model

    # ------------------------------------------------------------------ helpers

    def _list(self, doc: YMap, key: str, item_fn) -> list[dict]:
        seq = self.sequence(doc, key, f"'{key}'")
        out: list[dict] = []
        if seq is None:
            return out
        for i, item in enumerate(seq):
            m = self.mapping(item, seq.line_at(i), f"each entry of '{key}'")
            if m is None:
                continue
            result = item_fn(m)
            if result is not None:
                out.append(result)
        return out

    def _register_id(self, ident: str | None, kind: str, line: int) -> None:
        if ident is None:
            return
        if ident in self.ids:
            other_kind, other_line = self.ids[ident]
            self.error(line, f"duplicate id '{ident}' (already used by a {other_kind} on line {other_line})")
        else:
            self.ids[ident] = (kind, line)

    def _type_word(self, m: YMap, ident: str | None, kind: str) -> int | None:
        if "type" not in m or m["type"] is None:
            self.error(m.line, f"{kind} '{ident or '?'}' needs a 'type:' (u16 message type, e.g. 0x2001)")
            return None
        line = m.line_of("type")
        value = m["type"]
        if isinstance(value, bool) or not isinstance(value, int):
            parsed = parse_number_text(value) if isinstance(value, str) else None
            if not isinstance(parsed, int):
                self.error(line, f"type of '{ident or '?'}' is not a u16: {value!r}")
                return None
            value = parsed
        if not 0 <= value <= 0xFFFF:
            self.error(line, f"type of '{ident or '?'}' is not a u16: {value} is outside 0x0000..0xffff")
            return None
        if value < QNX_IO_MAX and self.type_offset == 0:
            self.warning(line, f"type {fmt_type(value)} of '{ident or '?'}' is below 0x0200 and collides with "
                               f"the QNX _IO_* message range; use 0x1000 or above")
        if (kind, value) in self.types:
            other, other_line = self.types[kind, value]
            self.error(line, f"duplicate type {fmt_type(value)}: '{ident or '?'}' and '{other}' (line {other_line})")
        else:
            self.types[kind, value] = (ident or "?", line)
        return value

    def _size(self, m: YMap, ident: str | None) -> tuple[int | None, int | None]:
        if "size" not in m or m["size"] is None:
            self.error(m.line, f"'{ident or '?'}' needs a 'size:' (exact bytes, or {{min: N, max: M}})")
            return None, None
        line = m.line_of("size")
        value = m["size"]
        if isinstance(value, YMap):
            self.check_keys(value, ("min", "max"), f"size of '{ident}'")
            lo = self.integer(value, "min", f"minimum size of '{ident}'", required=True, lo=0)
            hi = self.integer(value, "max", f"maximum size of '{ident}'", required=True, lo=0)
            if lo is not None and hi is not None and lo > hi:
                self.error(line, f"size of '{ident}': min {lo} is greater than max {hi}")
                return None, None
        else:
            exact = self.integer(m, "size", f"size of '{ident}'", lo=0)
            lo = hi = exact
        if lo is not None and lo < self.type_offset + TYPE_BYTES:
            where = f" at offset {self.type_offset}" if self.type_offset else " header"
            self.error(line, f"size of '{ident}' ({lo}) is smaller than the 2-byte type{where}")
            return None, None
        return lo, hi

    # ------------------------------------------------------------------ fields

    def _fields(self, m: YMap, owner: str | None, size_min: int | None, size_max: int | None) -> list[dict]:
        seq = self.sequence(m, "fields", f"fields of '{owner}'")
        fields: list[dict] = []
        if seq is None:
            return fields
        names: dict[str, int] = {}
        spans: list[tuple[int, int, str, int]] = []
        for i, item in enumerate(seq):
            fm = self.mapping(item, seq.line_at(i), f"each field of '{owner}'")
            if fm is None:
                continue
            f = self._field(fm, owner)
            if f is None:
                continue
            line = fm.line
            if f["name"] in names:
                self.error(line, f"duplicate field '{f['name']}' in '{owner}' (line {names[f['name']]})")
                continue
            names[f["name"]] = line
            width = FIELD_TYPES[f["type"]][0]
            end = f["offset"] + width
            if size_max is not None and end > size_max:
                self.error(line, f"field '{f['name']}' ({f['type']} at offset {f['offset']}, bytes "
                                 f"{f['offset']}..{end - 1}) lies outside '{owner}' (size {size_max})")
            elif size_min is not None and end > size_min:
                self.warning(line, f"field '{f['name']}' extends past the minimum size of '{owner}' "
                                   f"({size_min}); it is only checked in messages long enough to contain it")
            at = self.type_offset
            if f["offset"] < at + TYPE_BYTES and at < end and f["name"] != "type":
                self.warning(line, f"field '{f['name']}' overlaps the 2-byte type header at offset {at}")
            for s_lo, s_hi, s_name, s_line in spans:
                if f["offset"] < s_hi and s_lo < end:
                    self.error(line, f"field '{f['name']}' (bytes {f['offset']}..{end - 1}) overlaps field "
                                     f"'{s_name}' (bytes {s_lo}..{s_hi - 1}, line {s_line})")
                    break
            spans.append((f["offset"], end, f["name"], line))
            fields.append(f)
        if len(fields) > MAX_FIELDS:
            self.error(seq.line, f"'{owner}' has too many fields ({len(fields)} > {MAX_FIELDS})")
        return fields

    def _field(self, fm: YMap, owner: str | None) -> dict | None:
        self.check_keys(fm, FIELD_KEYS, f"a field of '{owner}'")
        name = self.name(fm, "name", f"field name in '{owner}'", pattern=FIELD_NAME_RE,
                         pattern_desc="[A-Za-z_][A-Za-z0-9_]*")
        offset = self.integer(fm, "offset", f"offset of field '{name}'", required=True, lo=0)
        ftype = self.name(fm, "type", f"type of field '{name}'")
        if ftype is not None and ftype not in FIELD_TYPES:
            self.error(fm.line_of("type"), f"unknown field type '{ftype}' for '{name}'; expected one of "
                                           f"{' '.join(FIELD_TYPES)}")
            ftype = None
        if name is None or offset is None or ftype is None:
            return None
        lo_b, hi_b = type_bounds(ftype)
        is_float = FIELD_TYPES[ftype][2]
        label = f"'{owner}.{name}'"

        def fits(value: float, line: int, what: str) -> None:
            if not lo_b <= value <= hi_b:
                self.warning(line, f"{what} {value} of {label} is outside the range of {ftype} "
                                   f"({lo_b}..{hi_b}) and can never match")
            elif not is_float and isinstance(value, float) and not value.is_integer():
                self.warning(line, f"{what} {value} of {label} is not an integer but {ftype} is integral")

        eq = self.number(fm, "eq", f"eq of {label}")
        if eq is not None:
            fits(eq, fm.line_of("eq"), "eq value")

        rng = None
        if "range" in fm and fm["range"] is not None:
            line = fm.line_of("range")
            value = fm["range"]
            if not isinstance(value, YList) or len(value) != 2:
                self.error(line, f"range of {label} must be a two-element list [lo, hi]")
            else:
                lo = self.number_item(value, 0, f"range low bound of {label}")
                hi = self.number_item(value, 1, f"range high bound of {label}")
                if lo is not None and hi is not None:
                    if lo > hi:
                        self.error(line, f"range of {label} is empty: lo {lo} > hi {hi}")
                    else:
                        rng = [lo, hi]
                        if hi < lo_b or lo > hi_b:
                            self.warning(line, f"range of {label} lies entirely outside what {ftype} can hold")

        oneof = None
        if "oneof" in fm and fm["oneof"] is not None:
            line = fm.line_of("oneof")
            value = fm["oneof"]
            if not isinstance(value, YList) or len(value) == 0:
                self.error(line, f"oneof of {label} must be a non-empty list of numbers")
            else:
                items = [self.number_item(value, i, f"oneof value of {label}") for i in range(len(value))]
                if all(v is not None for v in items):
                    oneof = items
                    for v in items:
                        fits(v, line, "oneof value")
                    if len(set(items)) != len(items):
                        self.warning(line, f"oneof of {label} lists the same value more than once")

        monotonic = self.boolean(fm, "monotonic", f"monotonic of {label}", False)
        if eq is not None and (rng is not None or oneof is not None):
            self.warning(fm.line, f"{label} combines eq with range/oneof; eq alone already fixes the value")
        if eq is not None and monotonic:
            self.error(fm.line, f"{label} cannot be both eq and monotonic (a constant never increases)")
        return {"name": name, "offset": offset, "type": ftype, "eq": eq, "range": rng,
                "oneof": oneof, "monotonic": monotonic}

    # ------------------------------------------------------------------ messages

    def _message(self, m: YMap) -> dict | None:
        self.check_keys(m, MESSAGE_KEYS, "a message")
        ident = self.name(m, "id", "message id", pattern=MSG_ID_RE, pattern_desc="[A-Z0-9_]+")
        self._register_id(ident, "message", m.line)
        mtype = self._type_word(m, ident, "message")
        size_min, size_max = self._size(m, ident)
        reply = self.name(m, "reply", f"reply of '{ident}'", required=False, pattern=MSG_ID_RE,
                          pattern_desc="[A-Z0-9_]+")
        within = self.integer(m, "reply_within_us", f"reply_within_us of '{ident}'", lo=1)
        prio = self.integer(m, "min_sender_priority", f"min_sender_priority of '{ident}'", lo=1, hi=255)
        fields = self._fields(m, ident, size_min, size_max)
        if ident is None or mtype is None or size_min is None or size_max is None:
            return None
        if reply is not None and within is None:
            self.warning(m.line_of("reply"), f"'{ident}' expects reply '{reply}' but has no reply_within_us; "
                                             f"latency is measured but never checked")
        return {"id": ident, "type": mtype, "size_min": size_min, "size_max": size_max, "reply": reply,
                "reply_within_us": within, "min_sender_priority": prio, "fields": fields,
                "_line": m.line, "_reply_line": m.line_of("reply")}

    def _reply(self, m: YMap) -> dict | None:
        self.check_keys(m, REPLY_KEYS, "a reply")
        ident = self.name(m, "id", "reply id", pattern=MSG_ID_RE, pattern_desc="[A-Z0-9_]+")
        self._register_id(ident, "reply", m.line)
        rtype = self._type_word(m, ident, "reply")
        size_min, size_max = self._size(m, ident)
        fields = self._fields(m, ident, size_min, size_max)
        stub, stub_lines = self._stub(m, ident, fields)
        if ident is None or rtype is None or size_min is None or size_max is None:
            return None
        return {"id": ident, "type": rtype, "size_min": size_min, "size_max": size_max, "fields": fields,
                "stub": stub, "_line": m.line, "_stub_lines": stub_lines}

    def _stub(self, m: YMap, ident: str | None, fields: list[dict]) -> tuple[dict | None, dict[str, int]]:
        """Stub reply values, plus the YAML line of each (for later cross-reference errors)."""
        lines: dict[str, int] = {}
        if "stub" not in m or m["stub"] is None:
            return None, lines
        sm = self.mapping(m["stub"], m.line_of("stub"), f"stub of '{ident}'")
        if sm is None:
            return None, lines
        by_name = {f["name"]: f for f in fields}
        stub: dict[str, Any] = {}
        for key, value in sm.items():
            line = sm.line_of(key)
            if key not in by_name:
                self.error(line, f"stub of '{ident}' refers to unknown field '{key}'")
                continue
            if isinstance(value, str) and value.startswith("$"):
                if not STUB_REF_RE.match(value):
                    self.error(line, f"stub value '{value}' is invalid; use a number or \"$request.<field>\"")
                    continue
                stub[key] = value
            else:
                num = coerce_number(value, sm.raw.get(key))
                if num is None:
                    self.error(line, f"stub value for '{ident}.{key}' must be a number or \"$request.<field>\"")
                    continue
                lo_b, hi_b = type_bounds(by_name[key]["type"])
                if not lo_b <= num <= hi_b:
                    self.warning(line, f"stub value {num} does not fit {by_name[key]['type']} field '{key}'")
                stub[key] = num
            lines[key] = line
        return (stub or None), lines

    def _pulse(self, m: YMap) -> dict | None:
        self.check_keys(m, PULSE_KEYS, "a pulse")
        ident = self.name(m, "id", "pulse id", pattern=MSG_ID_RE, pattern_desc="[A-Z0-9_]+")
        self._register_id(ident, "pulse", m.line)
        code = self.integer(m, "code", f"code of pulse '{ident}'", required=True, lo=-128, hi=127)
        period = self.integer(m, "period_us", f"period_us of pulse '{ident}'", lo=1)
        jitter = self.integer(m, "jitter_us", f"jitter_us of pulse '{ident}'", lo=0)
        if code is not None and not PULSE_CODE_MIN <= code <= PULSE_CODE_MAX:
            self.warning(m.line_of("code"), f"pulse code {code} of '{ident}' is outside "
                                            f"_PULSE_CODE_MINAVAIL..MAXAVAIL (0..127); negative codes "
                                            f"are reserved for the kernel")
        if jitter is not None and period is None:
            self.error(m.line_of("jitter_us"), f"pulse '{ident}' has jitter_us but no period_us")
            jitter = None
        if period is not None and jitter is None:
            jitter = 0
        if period is not None and jitter is not None and jitter >= period:
            self.warning(m.line_of("jitter_us"), f"jitter_us {jitter} of pulse '{ident}' is not smaller than "
                                                 f"its period {period}; the period check is meaningless")
        if ident is None or code is None:
            return None
        if code in self.pulse_codes:
            self.error(m.line_of("code"), f"duplicate pulse code {code} ('{ident}' and '{self.pulse_codes[code]}')")
        else:
            self.pulse_codes[code] = ident
        return {"id": ident, "code": code, "period_us": period, "jitter_us": jitter}

    # ------------------------------------------------------------------ cross references

    def _cross_check_replies(self, model: dict) -> None:
        replies = {r["id"]: r for r in model["replies"]}
        requests = {m["id"] for m in model["messages"]}
        used: set[str] = set()
        for msg in model["messages"]:
            reply = msg["reply"]
            if reply is None:
                continue
            if reply not in replies:
                hint = " (it is a request message; declare replies under 'replies:')" if reply in requests else ""
                self.error(msg["_reply_line"], f"'{msg['id']}' refers to unknown reply id '{reply}'{hint}")
                continue
            used.add(reply)
        for rep in model["replies"]:
            users = [m for m in model["messages"] if m["reply"] == rep["id"]]
            if rep["id"] not in used:
                self.warning(rep["_line"], f"reply '{rep['id']}' is never used as the reply of any message")
            for field_name, value in (rep["stub"] or {}).items():
                if not isinstance(value, str):
                    continue
                src = STUB_REF_RE.match(value).group(1)
                if users and not any(src in {f["name"] for f in u["fields"]} for u in users):
                    self.error(rep["_stub_lines"].get(field_name, rep["_line"]),
                               f"stub '{rep['id']}.{field_name}' copies $request.{src}, but no request answered "
                               f"by '{rep['id']}' ({', '.join(u['id'] for u in users)}) has a field '{src}'")

    def _protocol(self, doc: YMap, model: dict) -> dict | None:
        if "protocol" not in doc or doc["protocol"] is None:
            return None
        pm = self.mapping(doc["protocol"], doc.line_of("protocol"), "protocol")
        if pm is None:
            return None
        self.check_keys(pm, ("initial", "transitions"), "protocol")
        initial = self.name(pm, "initial", "protocol initial state", pattern=STATE_RE,
                            pattern_desc="[A-Za-z_][A-Za-z0-9_]*")
        requests = {m["id"]: m for m in model["messages"]}
        replies = {r["id"] for r in model["replies"]}
        pulses = {p["id"] for p in model["pulses"]}
        transitions: list[dict] = []
        seen: dict[tuple[str, str], tuple[str, int]] = {}
        seq = self.sequence(pm, "transitions", "protocol transitions")
        if seq is not None:
            for i, item in enumerate(seq):
                tm = self.mapping(item, seq.line_at(i), "each protocol transition")
                if tm is None:
                    continue
                self.check_keys(tm, ("from", "on", "to"), "a transition")
                src = self.name(tm, "from", "transition 'from' state", pattern=STATE_RE,
                                pattern_desc="[A-Za-z_][A-Za-z0-9_]*")
                on = self.name(tm, "on", "transition 'on' message", pattern=MSG_ID_RE, pattern_desc="[A-Z0-9_]+")
                dst = self.name(tm, "to", "transition 'to' state", pattern=STATE_RE,
                                pattern_desc="[A-Za-z_][A-Za-z0-9_]*")
                if on is not None and on not in requests:
                    kind = " (it is a reply)" if on in replies else " (it is a pulse)" if on in pulses else ""
                    self.error(tm.line_of("on"), f"transition on unknown message '{on}'{kind}")
                    continue
                if src is None or on is None or dst is None:
                    continue
                key = (src, on)
                if key in seen:
                    prev_to, prev_line = seen[key]
                    if prev_to == dst:
                        self.warning(tm.line, f"transition {src} --{on}--> {dst} is listed twice (line {prev_line})")
                        continue
                    self.error(tm.line, f"nondeterministic protocol: {src} --{on}--> goes to both '{prev_to}' "
                                        f"(line {prev_line}) and '{dst}'")
                    continue
                seen[key] = (dst, tm.line)
                transitions.append({"from": src, "on": on, "to": dst})
        if initial is None:
            return None
        if len(transitions) > MAX_TRANSITIONS:
            self.error(pm.line, f"too many transitions ({len(transitions)} > {MAX_TRANSITIONS})")
        states = {initial} | {t["from"] for t in transitions} | {t["to"] for t in transitions}
        if len(states) > MAX_STATES:
            self.error(pm.line, f"too many protocol states ({len(states)} > {MAX_STATES})")

        # Reachability: states reachable from initial, and the messages legal in any of them.
        reachable = {initial}
        queue = deque([initial])
        while queue:
            state = queue.popleft()
            for t in transitions:
                if t["from"] == state and t["to"] not in reachable:
                    reachable.add(t["to"])
                    queue.append(t["to"])
        for state in sorted(states - reachable):
            self.warning(pm.line, f"protocol state '{state}' is unreachable from initial state '{initial}'")
        enabled = {t["on"] for t in transitions if t["from"] in reachable}
        for msg in model["messages"]:
            if msg["id"] not in enabled:
                self.warning(msg["_line"], f"message '{msg['id']}' is never reachable in the protocol; every "
                                           f"'{msg['id']}' will be reported as protocol.order")
        return {"initial": initial, "transitions": transitions}


def public_model(model: dict) -> dict:
    """Strip compiler-internal keys (prefixed with '_') from a model, recursively."""
    if isinstance(model, dict):
        return {k: public_model(v) for k, v in model.items() if not str(k).startswith("_")}
    if isinstance(model, list):
        return [public_model(v) for v in model]
    return model
