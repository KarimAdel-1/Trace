"""Python contract checker mirroring ``libtrace-engine`` (``target/engine/src/checker.c``).

The checker consumes *observations* (what ``libtrace-shim`` records around ``MsgSend``,
``MsgReply`` and ``MsgSendPulse``) and produces evidence events (PROTOCOL.md section 5): one
``msg``/``reply``/``pulse`` event per observation (a failed MsgSend still ends its round trip
with a ``reply`` event), followed by any ``violation`` events it causes.  Every violation cites
in ``evidence`` the ``seq`` numbers of the events that prove it.

This is a port of the C engine: rules, ``expected``/``observed``/``message`` strings, evidence
lists, severities, ``corr`` handling and statistics are identical, and
``host/tests/test_sim_engine_parity.py`` proves it by feeding the same observations through both
and comparing every event.  Summary of the semantics:

* ``unknown_type``     request type, or non-negative pulse code, not declared for a service
  under contract (also a request too short to carry its 16-bit type).
* ``size``             request size outside ``size min..max``.
* ``field.eq|range|oneof|monotonic``  per-field constraints, checked in that order per field.
  Fields that do not fit in the payload are skipped.  ``f32`` values compare at single
  precision, so ``9.81f`` satisfies ``range 0 9.81``; NaN fails ``range`` and ``monotonic``.
  ``monotonic`` is strictly increasing per (service, message, field); evidence = previous,
  current.  On replies every field constraint is reported as ``reply.field``.
* ``prio.min``         sender priority known (>= 0) and below ``min_prio``.
* ``protocol.order``   only messages that appear in at least one transition are order-checked;
  an illegal message leaves the state unchanged.  Evidence = the message that caused the last
  transition (if any) and the offending one.
* ``reply.type|size|field``  checks on the reply to an observed request against the reply that
  request declares.
* ``timing.reply_within``  ``latency_ns > within_us * 1000`` (MsgSend start to reply received).
* ``timing.no_reply``  raised by :meth:`Checker.tick` once a request has gone unanswered for
  ``within_us + max(within_us, 100 ms)``, timestamped at that moment.  The grace keeps a merely
  late reply from being double-reported; a reply arriving after it is recorded, not re-reported.
* ``transport.error``  the client's ``MsgSend`` failed (error observation or negative status).
* ``pulse.period``     (warning) interval between consecutive pulses outside ``period +/- jitter``.
* ``pulse.missing``    raised by :meth:`Checker.tick` once per gap, when a periodic pulse seen at
  least once is not seen again within ``period + jitter`` -- unless the process that sent it
  last has exited (:meth:`Checker.sender_exited`): a stopped sender is not a missing pulse.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Callable

from .kct import Contracts, FieldDef, MsgDef, Number, PulseDef, ServiceDef, compare, round_f32

PAYLOAD_MAX = 256           # TRC_PAYLOAD_MAX
MAX_EVIDENCE = 8            # TRC_MAX_EVIDENCE
MAX_DECODED = 32            # TRC_MAX_DECODED
EXPECTED_MAX = 95           # char expected[96] / observed[96] (NUL excluded)
MESSAGE_MAX = 191           # char message[192]
LIST_CAP = 80               # char allowed[80] / from[80] in check_protocol
ONEOF_SET_CAP = 96          # char set[96] used for oneof sets
PENDING_MAX = 1024          # TRC_PENDING_MAX: outstanding sends tracked at once
NO_REPLY_MIN_GRACE_NS = 100_000_000
GONE_MAX = 32               # TRC_GONE_MAX: exited pulse senders remembered
UINT64_MAX = (1 << 64) - 1
INT64_MAX = (1 << 63) - 1

#: QNX 8.0 ``<errno.h>`` names the engine prints for a failed MsgSend.
QNX_ERRNO_NAMES = {
    1: "EPERM", 2: "ENOENT", 3: "ESRCH", 4: "EINTR", 5: "EIO", 9: "EBADF", 11: "EAGAIN",
    12: "ENOMEM", 13: "EACCES", 14: "EFAULT", 16: "EBUSY", 22: "EINVAL", 89: "ENOSYS",
    260: "ETIMEDOUT", 312: "ESRVRFAULT",
}

OBS_SEND = "send"
OBS_REPLY = "reply"
OBS_PULSE = "pulse"
OBS_ERROR = "error"


@dataclass(frozen=True)
class Endpoint:
    """``trc_endpoint``: component name, pid, tid and priority (-1 when unknown)."""

    comp: str
    pid: int
    tid: int = 1
    prio: int = -1

    def src(self) -> dict:
        return {"comp": self.comp, "pid": self.pid, "tid": self.tid, "prio": self.prio}

    def dst(self) -> dict:
        return {"comp": self.comp, "pid": self.pid}


UNKNOWN_ENDPOINT = Endpoint("", -1, -1, -1)


@dataclass
class Observation:
    """Mirror of ``trc_observation``."""

    kind: str
    t_ns: int
    service: str
    src: Endpoint
    dst: Endpoint = UNKNOWN_ENDPOINT
    corr: int = 0
    status: int = 0
    pulse_code: int = 0
    pulse_value: int = 0
    data: bytes = b""


@dataclass
class _Pending:
    corr: int
    service: ServiceDef | None
    msg: MsgDef | None
    t_send: int
    seq: int
    expire_ns: int                    # when timing.no_reply fires, 0: never
    client: Endpoint
    server: Endpoint
    no_reply_seq: int = 0


@dataclass
class _PulseState:
    seen: bool = False
    last_t: int = 0
    last_seq: int = 0
    missing_seq: int = 0
    last_pid: int = 0
    sender_gone: bool = False


@dataclass
class CheckerStats:
    """``trc_checker_stats``."""

    msgs: int = 0
    replies: int = 0
    pulses: int = 0
    violations_error: int = 0
    violations_warning: int = 0


# ------------------------------------------------------------------------------------ formatting


def _g_shortest(d: float, max_prec: int, roundtrip: Callable[[float], float]) -> str:
    text = ""
    for prec in range(1, max_prec + 1):
        text = "%.*g" % (prec, d)
        if roundtrip(float(text)) == d:
            break
    return text


def format_double(d: float) -> str:
    """``trc_format_double``: shortest ``%.Ng`` that reads back as exactly ``d``."""
    return _g_shortest(d, 17, lambda x: x)


def format_value(v: Number, ftype: str) -> str:
    """``kval_format``: integers in decimal; floats as ``NaN``/``inf``/shortest round trip
    (single-precision shortest for f32 values)."""
    if not isinstance(v, float):
        return str(v)
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "inf" if v > 0 else "-inf"
    if ftype == "f32" and round_f32(v) == v:
        return _g_shortest(v, 9, round_f32)
    return format_double(v)


def fmt_dur(ns: int) -> str:
    """Durations as the engine prints them: ``7.21 ms``, or ``9.50 us`` below 10 us."""
    if ns >= 10_000:
        return "%.2f ms" % (ns / 1e6)
    return "%.2f us" % (ns / 1e3)


def _fmt_size(m: MsgDef) -> str:
    if m.size_min == m.size_max:
        return f"{m.size_min} bytes"
    return f"{m.size_min}..{m.size_max} bytes"


def _fmt_size_req(m: MsgDef) -> str:
    if m.size_min == m.size_max:
        return f"exactly {m.size_min}"
    return f"between {m.size_min} and {m.size_max}"


def _fmt_who(e: Endpoint) -> str:
    if e.comp:
        return e.comp
    if e.pid > 0:
        return f"pid {e.pid}"
    return "the sender"


def _fmt_oneof(fd: FieldDef) -> str:
    """``{0, 1, 2}``, truncated with ``, ...`` exactly where the engine's 96-byte buffer would."""
    buf = "{"
    for i, o in enumerate(fd.oneof or ()):
        v = format_value(o, fd.ftype)
        if len(buf) + len(v) + 8 >= ONEOF_SET_CAP:
            if len(buf) + 6 < ONEOF_SET_CAP:
                buf += ", ..."
            break
        if i > 0:
            buf += ", "
        buf += v
    if len(buf) + 2 <= ONEOF_SET_CAP:
        buf += "}"
    return buf


def fmt_errno(status: int) -> str:
    """``ETIMEDOUT (errno 260)``, or ``errno N`` for codes without a known name."""
    code = -status if status < 0 else status
    name = QNX_ERRNO_NAMES.get(code)
    return f"{name} (errno {code})" if name else f"errno {code}"


def _list_add_unique(items: str, ident: str, cap: int = LIST_CAP) -> str:
    """Append ``ident`` to a ", "-separated list unless present; "..." once it would not fit."""
    if ident in items.split(", "):
        return items
    if items.endswith("..."):
        return items
    if len(items) + len(ident) + 2 + 5 >= cap:
        if len(items) + 5 < cap:
            items += ", ..." if items else "..."
        return items
    return f"{items}, {ident}" if items else ident


def _sat_add(a: int, b: int) -> int:
    """``sat_add``: timestamps are uint64 in the engine and saturate instead of wrapping."""
    return min(a + b, UINT64_MAX)


def _elapsed(t_from: int, t_to: int) -> int:
    """``elapsed_ns``: non-negative duration (0 when time went backwards), clamped to int64."""
    return min(max(t_to - t_from, 0), INT64_MAX)


def _has_type(svc: ServiceDef | None, data: bytes) -> bool:
    return svc.has_type(data) if svc is not None else len(data) >= 2


def _read_type(svc: ServiceDef | None, data: bytes) -> int:
    if svc is not None:
        return svc.read_type(data)
    return struct.unpack_from("<H", data, 0)[0] if len(data) >= 2 else 0


def _is_nan(v: Number) -> bool:
    return isinstance(v, float) and math.isnan(v)


# --------------------------------------------------------------------------------------- checker


class Checker:
    """Deterministic contract checker, API-compatible with ``trc_checker_*``.

    ``next_seq`` allocates the shared seq space (the agent interleaves its own events);
    ``emit`` receives each complete event dict (``seq``, ``t_ns``, ``kind`` first, no run_id).
    """

    def __init__(self, contracts: Contracts, next_seq: Callable[[], int],
                 emit: Callable[[dict], None]) -> None:
        self.contracts = contracts
        self._next_seq = next_seq
        self._emit = emit
        self._pending: dict[int, _Pending] = {}
        self._mono: dict[tuple[str, str, str], tuple[Number, int]] = {}
        self._max_lat: dict[tuple[str, str], int] = {}
        self._pulse: dict[tuple[str, str], _PulseState] = {}
        self._gone: list[int] = []                 # exited senders, at most GONE_MAX
        self._ngone = 0
        self._state: dict[str, str | None] = {s.name: s.initial_state for s in contracts.services}
        self._state_seq: dict[str, int] = {s.name: 0 for s in contracts.services}
        self.stats = CheckerStats()

    # ------------------------------------------------------------------------------- public API

    def observe(self, obs: Observation) -> None:
        if obs.kind == OBS_SEND:
            self._observe_send(obs)
        elif obs.kind in (OBS_REPLY, OBS_ERROR):
            self._observe_reply(obs, is_error=obs.kind == OBS_ERROR)
        elif obs.kind == OBS_PULSE:
            self._observe_pulse(obs)
        else:
            raise ValueError(f"unknown observation kind {obs.kind!r}")

    def tick(self, now_ns: int) -> None:
        """``trc_checker_tick``: ``timing.no_reply`` then ``pulse.missing`` for deadlines that
        have passed by ``now_ns``.  The agent calls it every millisecond."""
        self._tick_no_reply(now_ns)
        self._tick_pulses(now_ns)

    def sender_exited(self, pid: int) -> None:
        """``trc_checker_sender_exited``: periodic pulses last sent by ``pid`` are no longer
        expected, so ``pulse.missing`` stays quiet for them until another process sends one."""
        if pid <= 0:
            return
        if pid not in self._gone:
            if len(self._gone) < GONE_MAX:
                self._gone.append(pid)
            else:
                self._gone[self._ngone % GONE_MAX] = pid
            self._ngone += 1
        for st in self._pulse.values():
            if st.seen and st.last_pid == pid:
                st.sender_gone = True

    def max_latency(self, service: str, msg_id: str) -> int:
        """``trc_checker_max_latency``: -1 when no reply to that request was seen."""
        return self._max_lat.get((service, msg_id), -1)

    # ------------------------------------------------------------------------------- plumbing

    def _base(self, kind: str, t_ns: int, fields: dict) -> dict:
        ev = {"seq": self._next_seq(), "t_ns": int(t_ns), "kind": kind, **fields}
        self._emit(ev)
        return ev

    def _violation(self, rule: str, t_ns: int, service: str, msg_id: str, *, expected: str,
                   observed: str, message: str, evidence: list[int], corr: int = 0,
                   field_name: str = "", severity: str = "error") -> dict:
        fields: dict = {"rule": rule, "severity": severity, "service": service, "msg_id": msg_id}
        if field_name:
            fields["field"] = field_name
        fields["expected"] = expected[:EXPECTED_MAX]
        fields["observed"] = observed[:EXPECTED_MAX]
        fields["message"] = message[:MESSAGE_MAX]
        fields["evidence"] = [e for e in evidence if e][:MAX_EVIDENCE]
        if corr:
            fields["corr"] = corr
        if severity == "error":
            self.stats.violations_error += 1
        else:
            self.stats.violations_warning += 1
        return self._base("violation", t_ns, fields)

    @staticmethod
    def _decoded(m: MsgDef | None, data: bytes) -> tuple[dict, list[tuple[FieldDef, Number]]]:
        if m is None:
            return {}, []
        decoded = dict(list(m.decode(data).items())[:MAX_DECODED])
        return decoded, m.values(data)

    # ------------------------------------------------------------------------- field checks

    def _check_fields(self, svc: ServiceDef, m: MsgDef, values: list[tuple[FieldDef, Number]],
                      base: dict, req_seq: int = 0) -> None:
        """Value constraints; ``req_seq`` (0 = none) is the request a reply answers, cited
        before the event itself."""
        is_reply = m.is_reply
        t, corr, seq = base["t_ns"], base["corr"], base["seq"]
        for fd, v in values:
            nan = _is_nan(v)
            obs = format_value(v, fd.ftype)

            if fd.eq is not None and compare(v, fd.eq, fd.ftype) != 0:
                a = format_value(fd.eq, fd.ftype)
                self._violation(
                    "reply.field" if is_reply else "field.eq", t, svc.name, m.id,
                    field_name=fd.name, expected=f"== {a}", observed=obs,
                    message=f"{m.id}.{fd.name} is {obs}; contract requires {a}",
                    evidence=[req_seq, seq], corr=corr)

            if fd.range is not None:
                lo_c, hi_c = compare(v, fd.range[0], fd.ftype), compare(v, fd.range[1], fd.ftype)
                if lo_c is None or hi_c is None or lo_c < 0 or hi_c > 0:
                    a, b = format_value(fd.range[0], fd.ftype), format_value(fd.range[1], fd.ftype)
                    msg = (f"{m.id}.{fd.name} is NaN; contract requires a value in [{a}, {b}]" if nan
                           else f"{m.id}.{fd.name} is {obs}, outside the allowed range [{a}, {b}]")
                    self._violation(
                        "reply.field" if is_reply else "field.range", t, svc.name, m.id,
                        field_name=fd.name, expected=f"[{a}, {b}]", observed=obs, message=msg,
                        evidence=[req_seq, seq], corr=corr)

            if fd.oneof is not None and not any(compare(v, o, fd.ftype) == 0 for o in fd.oneof):
                allowed = _fmt_oneof(fd)
                self._violation(
                    "reply.field" if is_reply else "field.oneof", t, svc.name, m.id,
                    field_name=fd.name, expected=f"one of {allowed}", observed=obs,
                    message=f"{m.id}.{fd.name} is {obs}; contract allows only {allowed}",
                    evidence=[req_seq, seq], corr=corr)

            if fd.monotonic:
                key = (svc.name, m.id, fd.name)
                prev = self._mono.get(key)
                if prev is not None and compare(v, prev[0], fd.ftype) != 1:
                    a = format_value(prev[0], fd.ftype)
                    msg = (f"{m.id}.{fd.name} is NaN, so it cannot increase from {a} in the "
                           f"previous {m.id}" if nan else
                           f"{m.id}.{fd.name} is {obs}, not greater than {a} in the previous {m.id}")
                    self._violation(
                        "reply.field" if is_reply else "field.monotonic", t, svc.name, m.id,
                        field_name=fd.name, expected=f"> {a}", observed=obs, message=msg,
                        evidence=[prev[1], seq], corr=corr)
                if not nan:
                    self._mono[key] = (v, seq)

    def _check_size(self, svc: ServiceDef, m: MsgDef, size: int, base: dict, req_seq: int,
                    rule: str, what: str) -> bool:
        if m.size_min <= size <= m.size_max:
            return True
        self._violation(
            rule, base["t_ns"], svc.name, m.id, expected=_fmt_size(m), observed=f"{size} bytes",
            message=f"{what} is {size} bytes; contract requires {_fmt_size_req(m)} bytes",
            evidence=[req_seq, base["seq"]], corr=base["corr"])
        return False

    # ---------------------------------------------------------------------------------- SEND

    def _observe_send(self, o: Observation) -> None:
        data = o.data
        svc = self.contracts.service(o.service)
        mtype = _read_type(svc, data)
        m = svc.request_by_type(mtype) if (svc is not None and _has_type(svc, data)) else None
        decoded, values = self._decoded(m, data)
        self.stats.msgs += 1
        e = self._base("msg", o.t_ns, {
            "service": o.service, "msg_id": m.id if m else "?", "type": mtype, "size": len(data),
            "src": o.src.src(), "dst": o.dst.dst(), "payload_hex": data[:PAYLOAD_MAX].hex(),
            "decoded": decoded, "corr": o.corr})
        seq = e["seq"]

        expire = 0
        if m is not None and m.within_us and m.reply:
            w = m.within_us * 1000
            expire = _sat_add(o.t_ns, w + max(w, NO_REPLY_MIN_GRACE_NS))
        if o.corr not in self._pending and len(self._pending) >= PENDING_MAX:
            oldest = min(self._pending.values(), key=lambda p: p.seq)   # replies are being lost
            del self._pending[oldest.corr]
        self._pending[o.corr] = _Pending(o.corr, svc, m, o.t_ns, seq, expire, o.src, o.dst)

        if svc is None:
            return
        declared = f"a message type declared in contract {svc.contract_id}"
        if not _has_type(svc, data):
            self._violation(
                "unknown_type", o.t_ns, svc.name, "?", expected=declared,
                observed=f"{len(data)}-byte message",
                message=(f"{len(data)}-byte message sent to {svc.name} is too short to carry its "
                         f"16-bit type"), evidence=[seq], corr=o.corr)
            return
        if m is None:
            as_reply = svc.reply_by_type(mtype)
            message = (f"Type 0x{mtype:04x} sent to {svc.name} is the reply {as_reply.id}, not a "
                       f"request" if as_reply is not None else
                       f"Message type 0x{mtype:04x} sent to {svc.name} is not declared in contract "
                       f"{svc.contract_id}")
            self._violation(
                "unknown_type", o.t_ns, svc.name, "?", expected=declared, observed=f"0x{mtype:04x}",
                message=message, evidence=[seq], corr=o.corr)
            return

        self._check_size(svc, m, len(data), e, 0, "size", m.id)
        self._check_fields(svc, m, values, e)

        if m.min_prio is not None and 0 <= o.src.prio < m.min_prio:
            self._violation(
                "prio.min", o.t_ns, svc.name, m.id, expected=f">= {m.min_prio}",
                observed=str(o.src.prio),
                message=(f"{_fmt_who(o.src)} sent {m.id} at priority {o.src.prio}; contract "
                         f"requires at least {m.min_prio}"),
                evidence=[seq], corr=o.corr)

        if svc.has_protocol:
            self._check_protocol(svc, m, e)

    def _check_protocol(self, svc: ServiceDef, m: MsgDef, e: dict) -> None:
        """Advance the service's state machine on request ``m`` or report ``protocol.order``.
        Messages that appear in no transition are not governed by the state machine."""
        state = self._state[svc.name]
        governed = False
        for frm, mid, to in svc.transitions:
            if mid != m.id:
                continue
            governed = True
            if frm == state:
                self._state[svc.name] = to
                self._state_seq[svc.name] = e["seq"]
                return
        if not governed:
            return
        allowed = legal_from = ""
        for frm, mid, _ in svc.transitions:
            if frm == state:
                allowed = _list_add_unique(allowed, mid)
            if mid == m.id:
                legal_from = _list_add_unique(legal_from, frm)
        if allowed:
            message = (f"{m.id} arrived in state '{state}' but is only legal from '{legal_from}'; "
                       f"in '{state}' the contract allows {allowed}")
        else:
            message = (f"{m.id} arrived in state '{state}' but is only legal from '{legal_from}'; "
                       f"no message is legal in '{state}'")
        self._violation(
            "protocol.order", e["t_ns"], svc.name, m.id,
            expected=f"{allowed or 'no message'} in state {state}",
            observed=f"{m.id} in state {state}", message=message,
            evidence=[self._state_seq[svc.name], e["seq"]], corr=e["corr"])

    # ------------------------------------------------------------------------- REPLY / ERROR

    def _transport_error(self, e: dict, svc: ServiceDef, pe: _Pending | None,
                         req: MsgDef | None, status: int, t_ns: int) -> None:
        err = fmt_errno(status)
        if pe is not None and req is not None:
            message = (f"MsgSend of {req.id} to {svc.name} failed after "
                       f"{fmt_dur(max(t_ns - pe.t_send, 0))}: {err}")
        else:
            message = f"MsgSend to {svc.name} failed: {err}"
        self._violation("transport.error", t_ns, svc.name, req.id if req else "?",
                        expected="MsgSend completes", observed=err, message=message,
                        evidence=[pe.seq if pe else 0, e["seq"]], corr=e["corr"])

    def _observe_reply(self, o: Observation, is_error: bool) -> None:
        """The client's MsgSend returned (REPLY) or failed (ERROR, or REPLY with status < 0)."""
        failed = is_error or o.status < 0
        data = o.data
        pe = self._pending.pop(o.corr, None)
        late_after_no_reply = pe is not None and pe.no_reply_seq != 0
        svc = pe.service if (pe is not None and pe.service is not None) else \
            self.contracts.service(o.service)
        rtype = 0 if failed else _read_type(svc, data)
        req = pe.msg if (pe is not None and svc is not None) else None
        got = svc.reply_by_type(rtype) if (svc is not None and not failed and _has_type(svc, data)) else None
        latency = _elapsed(pe.t_send, o.t_ns) if pe is not None else None
        decoded, values = self._decoded(got, data)
        self.stats.replies += 1
        # The reply travels server -> client; the client cannot know the server's thread.
        e = self._base("reply", o.t_ns, {
            "service": o.service, "msg_id": got.id if got else "?", "type": rtype,
            "size": len(data), "corr": o.corr, "latency_ns": latency, "status": o.status,
            "payload_hex": data[:PAYLOAD_MAX].hex(), "decoded": decoded,
            "src": Endpoint(o.dst.comp, o.dst.pid, -1, -1).src(), "dst": o.src.dst()})
        seq = e["seq"]

        if svc is None:
            return                          # not under contract: observe only
        if failed:
            self._transport_error(e, svc, pe, req, o.status, o.t_ns)
            return
        if req is None or pe is None or latency is None:
            return                          # request not observed: nothing to hold it to

        key = (svc.name, req.id)
        if latency > self._max_lat.get(key, -1):
            self._max_lat[key] = latency

        if req.reply:
            want = svc.messages[req.reply]
            if not _has_type(svc, data) or rtype != want.type:
                if not _has_type(svc, data):
                    observed = f"{len(data)}-byte reply"
                    message = f"Reply to {req.id} is {len(data)} bytes; contract expects {want.id}"
                else:
                    observed = f"0x{rtype:04x}"
                    named = f" ({got.id})" if got is not None else ""
                    message = (f"Reply to {req.id} has type 0x{rtype:04x}{named}; contract "
                               f"expects {want.id} (0x{want.type:04x})")
                self._violation(
                    "reply.type", o.t_ns, svc.name, req.id,
                    expected=f"{want.id} (0x{want.type:04x})", observed=observed,
                    message=message, evidence=[pe.seq, seq], corr=o.corr)
            else:
                self._check_size(svc, want, len(data), e, pe.seq, "reply.size",
                                 f"{want.id} (reply to {req.id})")
                self._check_fields(svc, want, values, e, req_seq=pe.seq)

        if req.within_us and not late_after_no_reply and latency > req.within_us * 1000:
            rid = got.id if got is not None else (req.reply or "Reply")
            a, b = fmt_dur(latency), fmt_dur(req.within_us * 1000)
            self._violation(
                "timing.reply_within", o.t_ns, svc.name, req.id, expected=f"<= {b}", observed=a,
                message=f"{rid} arrived {a} after {req.id}; contract allows {b}",
                evidence=[pe.seq, seq], corr=o.corr)

    # ---------------------------------------------------------------------------------- PULSE

    def _observe_pulse(self, o: Observation) -> None:
        svc = self.contracts.service(o.service)
        pu: PulseDef | None = svc.pulse_by_code(o.pulse_code) if svc is not None else None
        st = self._pulse.setdefault((svc.name, pu.id), _PulseState()) if pu is not None else None
        fields: dict = {"service": o.service, "pulse_id": pu.id if pu else "?",
                        "code": o.pulse_code, "value": o.pulse_value, "src": o.src.src()}
        interval = None
        if st is not None and st.seen:
            interval = _elapsed(st.last_t, o.t_ns)
            fields["interval_ns"] = interval
        self.stats.pulses += 1
        e = self._base("pulse", o.t_ns, fields)

        if svc is None:
            return
        if pu is None or st is None:
            # Negative codes are kernel/system pulses (_PULSE_CODE_DISCONNECT, ...), which a
            # contract does not describe; an undeclared application code is a violation.
            if o.pulse_code < 0:
                return
            self._violation(
                "unknown_type", o.t_ns, svc.name, "?",
                expected=f"a pulse code declared by {svc.contract_id}",
                observed=f"pulse code {o.pulse_code}",
                message=(f"Pulse code {o.pulse_code} sent to {svc.name} is not declared in "
                         f"contract {svc.contract_id}"),
                evidence=[e["seq"]])
            return

        if pu.period_us is not None and interval is not None:
            per, jit = pu.period_us * 1000, (pu.jitter_us or 0) * 1000
            lo, hi = max(per - jit, 0), per + jit
            if interval < lo or interval > hi:
                a, b, c = fmt_dur(interval), fmt_dur(per), fmt_dur(jit)
                # Jitter is a quality-of-service finding, not a functional failure.
                self._violation(
                    "pulse.period", o.t_ns, svc.name, pu.id, expected=f"{b} +/- {c}", observed=a,
                    message=(f"{pu.id} arrived {a} after the previous one; contract expects "
                             f"{b} +/- {c}"),
                    evidence=[st.last_seq, e["seq"], st.missing_seq], severity="warning")
        st.seen = True
        st.last_t = o.t_ns
        st.last_seq = e["seq"]
        st.missing_seq = 0
        st.last_pid = o.src.pid
        st.sender_gone = o.src.pid in self._gone

    # ---------------------------------------------------------------------------------- ticks

    def _tick_no_reply(self, now_ns: int) -> None:
        due = sorted((p for p in self._pending.values()
                      if p.expire_ns and not p.no_reply_seq and now_ns >= p.expire_ns),
                     key=lambda p: p.seq)
        for pe in due:
            assert pe.service is not None and pe.msg is not None and pe.msg.reply
            m = pe.msg
            r = pe.service.messages[m.reply]
            d, dl = fmt_dur(pe.expire_ns - pe.t_send), fmt_dur(m.within_us * 1000)
            # Timestamped when the grace period ran out, not when the tick noticed it.
            v = self._violation(
                "timing.no_reply", pe.expire_ns, pe.service.name, m.id,
                expected=f"{r.id} within {dl}", observed=f"no reply after {d}",
                message=f"No {r.id} to {m.id} after {d}; contract requires one within {dl}",
                evidence=[pe.seq], corr=pe.corr)
            pe.no_reply_seq = v["seq"]

    def _tick_pulses(self, now_ns: int) -> None:
        for svc in self.contracts.services:
            for pu in svc.pulses:
                st = self._pulse.get((svc.name, pu.id))
                if (pu.period_us is None or st is None or not st.seen or st.missing_seq
                        or st.sender_gone or now_ns <= st.last_t):
                    continue
                jit = pu.jitter_us or 0
                limit = (pu.period_us + jit) * 1000
                if now_ns - st.last_t <= limit:
                    continue
                a, b, c = fmt_dur(limit), fmt_dur(pu.period_us * 1000), fmt_dur(jit * 1000)
                v = self._violation(
                    "pulse.missing", st.last_t + limit, svc.name, pu.id,
                    expected=f"every {b} +/- {c}", observed=f"none for more than {a}",
                    message=(f"{pu.id} not seen for more than {a}; contract expects one every "
                             f"{b} +/- {c}"),
                    evidence=[st.last_seq])
                st.missing_seq = v["seq"]
