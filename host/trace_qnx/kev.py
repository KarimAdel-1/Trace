"""Read QNX kernel event traces (``.kev``, written by ``tracelogger -w``) without the SDP.

Only what scheduling analysis needs is kept: thread states, which server a blocked thread sent
its message to, process and thread names, and the string events Trace inserts. The layout is documented in ``<sys/trace.h>``: a text header, the
system page, then 16-byte events (``traceevent_t``: one header word, the low half of the clock,
two data words). Events longer than two words continue in further entries with the same header.
"""

from __future__ import annotations

import sys
from array import array
from dataclasses import dataclass, field

_HEADER_END = b"TRACE_HEADER_END::"
_CLASS_CONTROL, _CLASS_COMM, _CLASS_THREAD, _CLASS_USER = 1, 7, 4, 6
_CONTROL_TIME, _CONTROL_DROPPED = 1, 8
_SEND_MESSAGE = 0                       # a COMM event: (rcvid, pid of the receiving process)
_MAX_STATE = 64                         # thread state changes are events below this number
_PROC_NAME, _THREAD_NAME = 3 << 6, 5 << 6
_SIMPLE, _BEGIN, _CONTINUE, _END = range(4)

RUNNING, READY, SEND, RECEIVE, REPLY = 1, 2, 4, 5, 6
#: ``<sys/states.h>``; 24 and up are only used by kernel tracing
STATE_NAMES = {0: "dead", 1: "running", 2: "ready", 3: "stopped", 4: "send", 5: "receive", 6: "reply",
               7: "mq_send", 8: "mq_receive", 9: "waitpage", 10: "sigsuspend", 11: "sigwaitinfo",
               12: "nanosleep", 13: "mutex", 14: "condvar", 15: "join", 16: "intr", 17: "sem",
               18: "waitctx", 19: "rwlock_read", 20: "rwlock_write", 21: "barrier", 22: "pipe",
               26: "muon_mutex", 27: "tracebuffer", 30: "send_notify"}
CREATE, DESTROY, _INTR_ATTACH, _TIMER_DELEGATE = 24, 25, 28, 29
NOT_STATES = (CREATE, _INTR_ATTACH, _TIMER_DELEGATE)


class KevError(Exception):
    """The file is not a kernel trace this reader understands."""


@dataclass
class KernelTrace:
    info: dict[str, str]
    cpus: int
    #: ``(t_ns, cpu, pid, tid, state, priority)`` in time order; priority is the effective one
    states: list[tuple[int, int, int, int, int, int]] = field(default_factory=list)
    #: ``(t_ns, code, text)`` of string events inserted with TraceEvent()
    user: list[tuple[int, int, str]] = field(default_factory=list)
    #: per sending thread: ``{t_ns: pid}``, the process it sent to when it blocked at that moment
    sent_to: dict[tuple[int, int], dict[int, int]] = field(default_factory=dict)
    processes: dict[int, str] = field(default_factory=dict)
    threads: dict[tuple[int, int], str] = field(default_factory=dict)
    dropped: bool = False                # the kernel lost events, so gaps are possible

    def process(self, pid: int) -> str:
        """Short process name: ``/tmp/trace/cpu_hog`` becomes ``cpu_hog``."""
        path = self.processes.get(pid)
        return path.rsplit("/", 1)[-1] if path else f"pid {pid}"


def _words_text(words: list[int]) -> str:
    raw = b"".join(w.to_bytes(4, "little") for w in words)
    return raw.split(b"\0", 1)[0].decode("utf-8", "replace")


def parse(data: bytes) -> KernelTrace:
    at = data.find(_HEADER_END, 0, 4096)
    if not data.startswith(b"TRACE_HEADER_BEGIN::") or at < 0:
        raise KevError("not a QNX kernel trace")
    # KEY::value KEY::value ... with no separator between a value and the next key
    info: dict[str, str] = {}
    for part in data[:at].decode("ascii", "replace").split("TRACE_")[1:]:
        key, sep, value = part.partition("::")
        if sep:
            info[key] = value
    if info.get("LITTLE_ENDIAN") != "TRUE" or not info.get("ENCODING", "").startswith("16 byte"):
        raise KevError(f"unsupported trace encoding ({info.get('ENCODING', 'unknown')})")
    try:
        cps, start = int(info["CYCLES_PER_SEC"]), at + len(_HEADER_END) + int(info["SYSPAGE_LEN"])
        cpus = int(info.get("CPU_NUM", "1"))
    except (KeyError, ValueError) as exc:
        raise KevError(f"incomplete trace header: {exc}") from None
    if cps <= 0:
        raise KevError("the trace header gives no clock rate")

    words = array("I")
    body = data[start:len(data) - (len(data) - start) % 16] if start < len(data) else b""
    words.frombytes(body)
    if sys.byteorder == "big":
        words.byteswap()

    out = KernelTrace(info=info, cpus=cpus)
    high: dict[int, int] = {}            # per CPU: high half of the clock, and the last low half
    low: dict[int, int] = {}
    partial: dict[int, list[int]] = {}   # per CPU: data words of an unfinished event
    sending: dict[int, int] = {}         # per CPU: receiver of a message whose sender has not blocked yet
    for i, head in enumerate(words[0::4]):
        cls = (head >> 10) & 0x1F
        if cls != _CLASS_THREAD and cls != _CLASS_USER and cls != _CLASS_CONTROL and cls != _CLASS_COMM:
            continue
        at, cpu, code, shape = i * 4, (head >> 24) & 0x3F, head & 0x3FF, head >> 30
        lsb, d0, d1 = words[at + 1], words[at + 2], words[at + 3]
        if cls == _CLASS_CONTROL:
            if code == _CONTROL_TIME:
                high[cpu], low[cpu] = d0, d1
            elif code & _CONTROL_DROPPED:
                out.dropped = True
            continue
        if cpu not in high:
            continue                     # no absolute time yet
        if lsb < low[cpu] and low[cpu] - lsb > 1 << 31:
            high[cpu] += 1
        low[cpu] = lsb
        if shape == _BEGIN:
            partial[cpu] = [d0, d1]
            continue
        if shape == _CONTINUE:
            partial.setdefault(cpu, []).extend((d0, d1))
            continue
        vals = partial.pop(cpu, []) + [d0, d1] if shape == _END else [d0, d1]
        t_ns = ((high[cpu] << 32) | lsb) * 1_000_000_000 // cps
        if cls == _CLASS_COMM:
            if code == _SEND_MESSAGE:
                sending[cpu] = vals[1]
        elif cls == _CLASS_USER:
            out.user.append((t_ns, code, _words_text(vals)))
        elif code in NOT_STATES:
            continue
        elif code < _MAX_STATE:
            prio = vals[2] if len(vals) > 2 else -1
            out.states.append((t_ns, cpu, vals[0], vals[1], code, prio))
            # The sender blocks before any other thread runs on its CPU; if another runs first, the
            # send was interrupted and the kernel will log it again.
            if cpu in sending and code in (RUNNING, SEND, REPLY):
                to = sending.pop(cpu)
                if code != RUNNING:
                    out.sent_to.setdefault((vals[0], vals[1]), {})[t_ns] = to
        elif code == _PROC_NAME:
            out.processes[vals[1]] = _words_text(vals[2:])
        elif code == _THREAD_NAME:
            out.threads[(vals[0], vals[1])] = _words_text(vals[2:])
    if cpus > 1:                         # each CPU writes its own buffers
        out.states.sort(key=lambda s: s[0])
        out.user.sort(key=lambda u: u[0])
    return out
