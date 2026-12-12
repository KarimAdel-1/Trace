"""Behavioural model of the brake-by-wire demo system, used by the simulator.

The model is a small discrete-event simulation of the four demo processes (ARCHITECTURE.md
section 5) running on a QNX target.  It generates the *observations* that ``libtrace-shim`` would
record (MsgSend start, reply received, pulse sent) and feeds them through the Python contract
checker, so every ``msg``/``reply``/``pulse``/``violation`` event is produced by the same rules the
C engine applies.  The model itself never decides that something is a violation.

Model topology (documented so the numbers can be explained).  It is calibrated against the
reference target, QNX 8.0 on QEMU x86_64 with 2 vCPUs, running the binaries in target/demo:

* Two CPUs.  ``cpu_hog`` runs one SCHED_FIFO thread per CPU, so while it bursts at priority H
  (default 30, 8 ms every ~503 ms) *every* CPU is taken by it: any work at priority <= H makes no
  progress until the burst ends.  Work above H keeps one CPU while the hog spins on the other;
  the two vCPUs then share host time, so that work advances at ``HOG_SHARE_RATE`` of full speed
  (this is why a 2.5 ms request served during a burst takes up to ~4.5 ms on the target).
  For a few ms after each burst (``CATCHUP_MS``, drawn per burst) the system threads the hog
  starved (io-sock, the agent's output path) catch up first, so work at or below the hog's
  priority runs at ``CATCHUP_RATE``; the request fusion sends right after the burst may then
  just miss 5 ms too.
  Bursts follow cpu_hog.c's absolute schedule: start + k * (``-i`` + ``-s``) ms.
* QNX priority inheritance: ``brake_ctrl``'s receive thread runs each request at the *sender's*
  priority, i.e. fusion's control priority (``fusion -p``).  BRAKE_REQ costs ``-w`` us of CPU
  (default 3000, like ``brake_ctrl -w``) plus a little IPC/system noise.  So ``fusion -p 10`` with
  ``cpu_hog -p 30`` stalls brake work for a whole burst and misses the 5 ms BRAKE_ACK deadline.
* ``radar`` (default priority 35) sends a SENSOR_TICK pulse to fusion every 10 ms on an absolute
  timer grid (small Gaussian jitter) and, right after every second tick, a RADAR_FRAME (50 Hz).
* ``fusion`` (default control priority 20) has a receive thread, which runs at the *sender's*
  priority (radar's 35 for RADAR_FRAME), stores the latest frame and replies RADAR_ACK; and a
  control thread that, on every SENSOR_TICK, computes the braking demand
  ``decel = v^2 / (2 (range - 1 m))`` from the latest frame and sends BRAKE_REQ to brake_ctrl.
  Ticks that arrive while a BRAKE_REQ is outstanding coalesce into one follow-up request.
  ``--clamp-bug`` skips the [0, 9.81] clamp when range < 4 m; ``--skip-init`` starts the control
  loop before sending BRAKE_INIT and only initialises after brake_ctrl rejects the first request.
* Frame handler vs brake work: a RADAR_FRAME arrives right after the tick that starts a
  BRAKE_REQ, so fusion's frame handler and brake_ctrl's work run at the same moment.  Usually
  they get one CPU each, but with probability ``SHARED_CPU_P`` (the other CPU is busy with radar,
  the agent's drain thread or the kernel; calibrated to the ~10 % late RADAR_ACKs the target
  shows at ``fusion -p 40``) they share one CPU and the
  higher priority wins.  If brake work runs at a priority >= the handler's (``fusion -p 40`` above
  radar's 35), the handler waits for the rest of the brake work and RADAR_ACK misses its 2 ms
  deadline; below it (``-p 32``, ``-p 20``) the handler preempts the brake work instead.
* The scripted world is an approaching obstacle: range falls from 40 m to about 2.8 m over the run
  while the required deceleration rises from about 1.2 to 12.4 m/s^2.
* BRAKE_INIT costs 150-300 us; BRAKE_REQ while not armed is answered with status 1 at once.

Faults are applied in the sender's "shim" exactly as PROTOCOL.md section 3 describes; stubs answer
from the loaded contract via :meth:`ServiceDef.build_stub_reply`; ``send`` lines are replayed by the
agent as ``trace-replay``.  All randomness comes from RNG streams seeded from the scenario name, so
the same scenario always produces the same events.
"""

from __future__ import annotations

import bisect
import heapq
import math
import random
import struct
from dataclasses import dataclass, field
from typing import Callable

from .checker import Checker, Endpoint, Observation, OBS_ERROR, OBS_PULSE, OBS_REPLY, OBS_SEND
from .checker import UNKNOWN_ENDPOINT
from .kct import Contracts, ServiceDef
from .kst import Fault, Scenario

US = 1_000
MS = 1_000_000

FUSION_SERVICE = "trace_demo/fusion"
BRAKE_SERVICE = "trace_demo/brake_ctrl"

T_RADAR_FRAME, T_RADAR_ACK = 0x1001, 0x1081
T_BRAKE_INIT, T_BRAKE_REQ, T_BRAKE_ACK = 0x2000, 0x2001, 0x2081
SENSOR_TICK_CODE = 1

DECEL_MAX = struct.unpack("<f", struct.pack("<f", 9.81))[0]   # what `9.81f` is in C
STANDOFF_M = 1.0
CLAMP_BUG_RANGE_M = 4.0

#: QNX errno values
ETIMEDOUT, ENOSYS, EEXIST = 260, 89, 17

DEFAULT_PRIORITY = {"radar": 35, "fusion": 20, "brake_ctrl": 20, "cpu_hog": 30}
BRAKE_DEFAULT_WORK_US = 3000  # brake_ctrl -w default: CPU time per BRAKE_REQ
HOG_SHARE_RATE = 0.62         # speed of work above the hog's priority while the hog bursts
CATCHUP_MS = (2.0, 6.5)       # after a burst, the system threads it starved catch up first...
CATCHUP_RATE = 0.45           # ...so work at or below the hog's priority runs at this speed
SHARED_CPU_P = 0.10           # P(fusion's frame handler shares a CPU with brake work)
TICKS_PER_FRAME = 2           # radar: 100 Hz ticks, a RADAR_FRAME after every second one
AGENT_PRIORITY = 21           # trace-agent's stub and replay threads
REPLAY_TID, STUB_TID = 9, 8
DROP_TIMEOUT_US = 5000        # client-side timeout for a dropped message without within_us
TICK_NS = 1 * MS              # trace-agent's drain thread calls trc_checker_tick() every 1 ms

TRACE_PLACEHOLDER = (
    b"TRACE-SIM-NOT-A-KEV\n"
    b"This file was produced by the Trace simulator. It is NOT a QNX kernel event trace and cannot\n"
    b"be opened in System Profiler. Run the scenario against a real QNX 8.0 target (trace-agent)\n"
    b"with 'trace: true' to capture a genuine .kev file.\n"
)


# ------------------------------------------------------------------------------------- helpers


def _rng(scenario: str, stream: str) -> random.Random:
    """Independent deterministic RNG stream; adding a fault never perturbs unrelated streams."""
    return random.Random(f"trace-sim/{scenario}/{stream}")


def parse_flags(args: list[str]) -> tuple[dict[str, str], set[str]]:
    """Parse ``-x value`` options and ``--flag`` switches the demo binaries accept."""
    opts: dict[str, str] = {}
    flags: set[str] = set()
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            if "=" in a:
                k, v = a[2:].split("=", 1)
                opts[k] = v
            else:
                flags.add(a[2:])
        elif a.startswith("-") and len(a) == 2 and i + 1 < len(args):
            opts[a[1:]] = args[i + 1]
            i += 1
        elif a.startswith("-") and len(a) > 2 and a[2:].lstrip("-").replace(".", "", 1).isdigit():
            opts[a[1]] = a[2:]                      # "-p10"
        i += 1
    return opts, flags


def _opt_int(opts: dict[str, str], key: str, default: int) -> int:
    try:
        return int(float(opts[key]))
    except (KeyError, ValueError):
        return default


def model_name(component: str, path: str) -> str:
    """Which behavioural model a launch entry maps to (by component name, else binary name)."""
    for cand in (component, path.replace("\\", "/").rsplit("/", 1)[-1]):
        if cand in DEFAULT_PRIORITY:
            return cand
    return ""


def world(u: float) -> tuple[float, float]:
    """Scripted approaching-obstacle profile at normalised run time ``u`` in [0, 1].

    Returns ``(range_m, closing_mps)``.  The profile is built so that the braking demand
    ``v^2 / (2 (r - 1))`` rises smoothly from 1.2 to 12.4 m/s^2 and range drops below 4 m at u~0.82.
    """
    u = min(max(u, 0.0), 1.0)
    rng_m = 2.8 + 37.2 * (1.0 - u) ** 2
    demand = 1.2 + 11.2 * u ** 1.2
    closing = math.sqrt(2.0 * (rng_m - STANDOFF_M) * demand)
    return rng_m, closing


# ---------------------------------------------------------------------------------- CPU model


class Core0:
    """CPU-time model for the brake path under cpu_hog load.

    The timeline is split into segments with a speed for work at or below the hog's priority
    and one for work above it: during a burst (0, ``HOG_SHARE_RATE``); for a catch-up period
    (``CATCHUP_MS``, drawn per burst) after it (``CATCHUP_RATE``, 1); full speed elsewhere."""

    def __init__(self) -> None:
        self.segments: list[tuple[int, int, float, float]] = []   # sorted [start, end), rates
        self._starts: list[int] = []
        self.bursts: list[tuple[int, int]] = []
        self.hog_prio = -1

    def set_bursts(self, bursts: list[tuple[int, int]], prio: int, catchup_ns: list[int]) -> None:
        self.bursts = sorted(bursts)
        self.hog_prio = prio
        segs: list[tuple[int, int, float, float]] = []
        for k, (b0, b1) in enumerate(self.bursts):
            segs.append((b0, b1, 0.0, HOG_SHARE_RATE))
            c1 = b1 + catchup_ns[k]
            if k + 1 < len(self.bursts):
                c1 = min(c1, self.bursts[k + 1][0])
            if c1 > b1:
                segs.append((b1, c1, CATCHUP_RATE, 1.0))
        self.segments = segs
        self._starts = [g[0] for g in segs]

    def run(self, start: int, cost: int, prio: int) -> int:
        """Finish time of ``cost`` ns of CPU work at ``prio`` that becomes ready at ``start``."""
        if not self.segments or cost <= 0:
            return start + max(cost, 0)
        low = prio <= self.hog_prio
        t, remaining = start, float(cost)
        i = max(bisect.bisect_right(self._starts, t) - 1, 0)
        n = len(self.segments)
        while True:
            while i < n and self.segments[i][1] <= t:
                i += 1
            if i < n and self.segments[i][0] <= t:          # inside segment i
                _, end, r_low, r_high = self.segments[i]
                rate = r_low if low else r_high
                if rate > 0.0:
                    need = remaining / rate
                    if t + need <= end:
                        return int(math.ceil(t + need))
                    remaining -= (end - t) * rate
                t = end
                i += 1
                continue
            next_start = self.segments[i][0] if i < n else None
            if next_start is None or t + remaining <= next_start:
                return int(math.ceil(t + remaining))
            remaining -= next_start - t
            t = next_start


# ----------------------------------------------------------------------------- process models


@dataclass
class Proc:
    comp: str
    pid: int
    prio: int
    observed: bool
    spawn_t: int
    exit_t: int | None = None
    exit_status: int = 0

    def ep(self, tid: int = 1, prio: int | None = None) -> Endpoint:
        return Endpoint(self.comp, self.pid, tid, self.prio if prio is None else prio)


ReplyFn = Callable[[int, bytes], None]          # (status, payload) delivered at sim.now


class Server:
    """Something that has ``name_attach``ed a service."""

    service: str
    endpoint: Endpoint
    attached_at: int

    def handle(self, payload: bytes, prio: int, reply: ReplyFn, corr: int) -> None:  # pragma: no cover
        raise NotImplementedError

    def pulse(self, code: int, value: int) -> None:
        """Pulses are fire-and-forget; most servers ignore them."""


class BrakeCtrl(Server):
    def __init__(self, sim: "Simulation", proc: Proc, opts: dict[str, str]) -> None:
        self.sim, self.proc = sim, proc
        self.service = BRAKE_SERVICE
        self.endpoint = proc.ep()
        self.attached_at = proc.spawn_t + 1_800 * US
        self.armed = False
        self.busy_until = 0
        self.work_us = max(_opt_int(opts, "w", BRAKE_DEFAULT_WORK_US), 0)
        #: Recent BRAKE_REQ work intervals ``(start, end, priority)``, newest last.
        self.jobs: list[tuple[int, int, int]] = []
        self.rng = _rng(sim.name, "brake_ctrl.service")

    def handle(self, payload: bytes, prio: int, reply: ReplyFn, corr: int) -> None:
        now = self.sim.now
        mtype = struct.unpack_from("<H", payload, 0)[0] if len(payload) >= 2 else -1
        actuator = mtype == T_BRAKE_REQ and len(payload) >= 8 and self.armed
        if mtype == T_BRAKE_INIT:
            cost = int((150 + 150 * self.rng.random()) * US)
        elif actuator:
            # demo_burn_cpu_us(work_us) plus IPC and the odd kernel/agent preemption.
            cost = int((self.work_us * self.rng.uniform(1.0, 1.03) + self.rng.uniform(20, 80)) * US)
        else:
            cost = int((20 + 40 * self.rng.random()) * US)
        # Now and then an interrupt or the agent's drain thread (priority 50) takes the CPU.
        stolen = int(self.rng.uniform(100, 600) * US) if self.rng.random() < 0.03 else 0
        start = max(now, self.busy_until)
        # Priority inheritance: the receive thread does this work at the sender's priority.
        done = self.sim.core0.run(start, cost, prio) + stolen
        self.busy_until = done
        if actuator:
            self.jobs = self.jobs[-3:] + [(start, done, prio)]

        def finish() -> None:
            if mtype == T_BRAKE_INIT and len(payload) >= 4:
                version = struct.unpack_from("<H", payload, 2)[0]
                ok = version == 1
                self.armed = self.armed or ok
                reply(0, struct.pack("<HHI", T_BRAKE_ACK, 0 if ok else 1, 0))
            elif mtype == T_BRAKE_REQ and len(payload) >= 8:
                seq = struct.unpack_from("<I", payload, 4)[0]
                reply(0, struct.pack("<HHI", T_BRAKE_ACK, 0 if self.armed else 1, seq))
            else:
                reply(-ENOSYS, b"")                  # MsgError(rcvid, ENOSYS)
        self.sim.at(done, finish)


class Fusion(Server):
    def __init__(self, sim: "Simulation", proc: Proc, flags: set[str]) -> None:
        self.sim, self.proc = sim, proc
        self.service = FUSION_SERVICE
        self.endpoint = proc.ep()
        self.attached_at = proc.spawn_t + 2_000 * US
        self.clamp_bug = "clamp-bug" in flags
        self.skip_init = "skip-init" in flags
        self.latest: tuple[float, float] | None = None
        self.ready = False
        self.inited = False
        self.busy = False
        self.pending = False
        self.seq = 0
        self.rng = _rng(sim.name, "fusion.compute")
        self.cpu_rng = _rng(sim.name, "fusion.cpu")
        sim.at(proc.spawn_t + 3_000 * US, lambda: sim.connect(proc, BRAKE_SERVICE, self._start))

    # receive thread ------------------------------------------------------------------------
    def handle(self, payload: bytes, prio: int, reply: ReplyFn, corr: int) -> None:
        mtype = struct.unpack_from("<H", payload, 0)[0] if len(payload) >= 2 else -1
        cost = int((40 + 120 * self.rng.random()) * US)
        if self.rng.random() < 0.02:
            cost += int(self.rng.uniform(100, 450) * US)       # kernel / agent preemption
        if mtype == T_RADAR_FRAME and len(payload) >= 16:
            seq, rng_m, closing = struct.unpack_from("<Iff", payload, 4)
            arrived = self.sim.now

            def ack() -> None:
                if math.isfinite(rng_m) and math.isfinite(closing):
                    self.latest = (rng_m, closing)
                reply(0, struct.pack("<HHI", T_RADAR_ACK, 0, seq))

            def handled() -> None:
                # The receive thread runs at the sender's priority.  If brake work at a priority
                # >= that overlapped the handler and the two shared a CPU, the handler only
                # completes once that work is done.
                job = self._blocking_brake_job(arrived, self.sim.now, prio)
                if job is not None and self.cpu_rng.random() < SHARED_CPU_P:
                    start, end, _ = job
                    residual = max(cost - max(start - arrived, 0), 0)
                    self.sim.at(end + residual, ack)
                    return
                ack()
            self.sim.at(arrived + cost, handled)
        else:
            self.sim.at(self.sim.now + cost, lambda: reply(-ENOSYS, b""))

    def _blocking_brake_job(self, t0: int, t1: int, prio: int) -> tuple[int, int, int] | None:
        """brake_ctrl work at priority >= ``prio`` that was running during [t0, t1]."""
        brake = self.sim.servers.get(BRAKE_SERVICE)
        if not isinstance(brake, BrakeCtrl):
            return None
        for job in reversed(brake.jobs):
            start, end, jprio = job
            if jprio >= prio and start <= t1 and end > t0:
                return job
        return None

    def pulse(self, code: int, value: int) -> None:
        if code != SENSOR_TICK_CODE or not self.ready or self.latest is None:
            return
        if self.busy:
            self.pending = True
            return
        self._control_step()

    # control thread ------------------------------------------------------------------------
    def _start(self) -> None:
        if self.skip_init:
            self.ready = True                       # the planted defect: control loop first
        else:
            self._send_init(then=self._set_ready)

    def _set_ready(self) -> None:
        self.ready = True

    def _send_init(self, then: Callable[[], None]) -> None:
        self.busy = True

        def done(status: int, data: bytes) -> None:
            self.busy = False
            if status >= 0 and len(data) >= 4 and struct.unpack_from("<H", data, 2)[0] == 0:
                self.inited = True
            then()
            self._after_reply()
        self.sim.client_send(self.proc, 2, self.proc.prio, BRAKE_SERVICE,
                             struct.pack("<HH", T_BRAKE_INIT, 1), done)

    def decel(self) -> float:
        assert self.latest is not None
        rng_m, closing = self.latest
        raw = closing * closing / (2.0 * max(rng_m - STANDOFF_M, 0.1))
        raw = max(raw, 0.0)
        if self.clamp_bug and rng_m < CLAMP_BUG_RANGE_M:
            return raw                              # the planted defect: clamp skipped up close
        return min(raw, DECEL_MAX)

    def _control_step(self) -> None:
        self.busy = True
        decel = self.decel()
        # The control thread runs at fusion's -p priority: cpu_hog bursts stall it too.
        compute = self.sim.core0.run(self.sim.now, int((10 + 30 * self.rng.random()) * US),
                                     self.proc.prio) - self.sim.now

        def send() -> None:
            self.seq = (self.seq + 1) & 0xFFFFFFFF
            flags = 1 if decel > 0.05 else 0
            payload = struct.pack("<HHIfI", T_BRAKE_REQ, flags, self.seq, decel, 5000)
            self.sim.client_send(self.proc, 2, self.proc.prio, BRAKE_SERVICE, payload, self._on_ack)
        self.sim.at(self.sim.now + compute, send)

    def _on_ack(self, status: int, data: bytes) -> None:
        self.busy = False
        rejected = status >= 0 and len(data) >= 4 and struct.unpack_from("<H", data, 2)[0] == 1
        if rejected and self.skip_init and not self.inited:
            self.sim.log("warning", "fusion: brake_ctrl rejected BRAKE_REQ (not armed); "
                                    "sending BRAKE_INIT late")
            self._send_init(then=lambda: None)
            return
        self._after_reply()

    def _after_reply(self) -> None:
        if self.pending and not self.busy and self.ready and self.latest is not None:
            self.pending = False
            self._control_step()


class Radar:
    """radar.c: a SENSOR_TICK pulse every 10 ms and, right after every second tick, a
    RADAR_FRAME (MsgSend, blocks until RADAR_ACK)."""

    def __init__(self, sim: "Simulation", proc: Proc) -> None:
        self.sim, self.proc = sim, proc
        self.frame_rng = _rng(sim.name, "radar.frames")
        self.tick_rng = _rng(sim.name, "radar.ticks")
        self.noise_rng = _rng(sim.name, "radar.noise")
        self.seq = 0
        self.tick = 0
        self.busy = False
        sim.at(proc.spawn_t + 1_000 * US, lambda: sim.connect(proc, FUSION_SERVICE, self._connected))

    def _connected(self) -> None:
        self._schedule_tick(self.sim.now + int(self.tick_rng.uniform(1.0, 4.0) * MS), 0)

    def _schedule_tick(self, base: int, k: int) -> None:
        jitter = max(min(self.tick_rng.gauss(0, 250), 900), -900)
        t = base + k * 10 * MS + int(jitter * US)
        if t <= self.sim.end_ns:
            self.sim.at(max(t, self.sim.now), lambda: self._tick(base, k))

    def _tick(self, base: int, k: int) -> None:
        self._schedule_tick(base, k + 1)
        self.tick += 1
        self.sim.client_pulse(self.proc, 1, self.proc.prio, FUSION_SERVICE, SENSOR_TICK_CODE,
                              self.tick)
        if self.tick % TICKS_PER_FRAME == 0:
            gap = int(self.frame_rng.uniform(4, 15) * US)        # MsgSendPulse returns first
            self.sim.at(self.sim.now + gap, self._frame)

    def _frame(self) -> None:
        if self.busy:
            return                                   # still blocked on the last frame: skip
        self.seq += 1
        rng_m, closing = world(self.sim.now / self.sim.end_ns)
        rng_m = max(rng_m + self.noise_rng.gauss(0, 0.03), 0.0)
        closing = closing + self.noise_rng.gauss(0, 0.05)
        payload = struct.pack("<HHIff", T_RADAR_FRAME, 0, self.seq, rng_m, closing)
        self.busy = True

        def done(status: int, data: bytes) -> None:
            self.busy = False
        self.sim.client_send(self.proc, 1, self.proc.prio, FUSION_SERVICE, payload, done)


class Stub(Server):
    """trace-agent serving a service from its contract (``stub <service>`` in the scenario)."""

    def __init__(self, sim: "Simulation", service: str, svc: ServiceDef | None, comp: str) -> None:
        self.sim, self.svc = sim, svc
        self.service = service
        self.endpoint = Endpoint(comp, sim.agent_pid, STUB_TID, AGENT_PRIORITY)
        self.attached_at = 400 * US
        self.rng = _rng(sim.name, f"stub.{service}")

    def handle(self, payload: bytes, prio: int, reply: ReplyFn, corr: int) -> None:
        delay = int((30 + 60 * self.rng.random()) * US)

        def answer() -> None:
            if self.svc is None:
                reply(-ENOSYS, b"")
                return
            status, data, rid = self.svc.build_stub_reply(payload)
            if status < 0:
                reply(-ENOSYS, b"")
                return
            self.sim.side("stub_reply", service=self.service, msg_id=rid or "?", corr=corr,
                          payload_hex=data.hex())
            reply(0, data)
        self.sim.at(self.sim.now + delay, answer)


# ------------------------------------------------------------------------------- fault book


class FaultBook:
    def __init__(self, faults: list[Fault]) -> None:
        self.faults = faults
        self.remaining = [f.count if f.count > 0 else -1 for f in faults]   # -1 = unlimited

    def take(self, t_ns: int, service: str, msg_id: str | None, pulse: bool = False) -> Fault | None:
        for i, f in enumerate(self.faults):
            if self.remaining[i] == 0 or f.at_ms * MS > t_ns or f.service != service:
                continue
            if pulse:
                if f.message != msg_id:             # pulses are faulted only when named explicitly
                    continue
            elif f.message != "*" and f.message != msg_id:
                continue
            if self.remaining[i] > 0:
                self.remaining[i] -= 1
            return f
        return None


# ------------------------------------------------------------------------------- simulation


@dataclass
class ComponentRecord:
    comp: str
    pid: int
    spawn_t: int
    exit_t: int | None = None


@dataclass
class RunPlan:
    """A fully simulated run: events up to ``duration_ns`` plus what is needed to close it."""

    events: list[dict]
    duration_ns: int
    components: list[ComponentRecord]
    trace: bool
    trace_path: str
    run_id: str
    latency_msgs: list[str] = field(default_factory=list)

    def finalize(self, emitted: int, t_end_ns: int, reason: str, stats: dict) -> list[dict]:
        """Closing events after ``emitted`` events were sent, at ``t_end_ns``."""
        seq = self.events[emitted - 1]["seq"] if emitted else 0
        t_end = max(t_end_ns, self.events[emitted - 1]["t_ns"] if emitted else 0)
        out: list[dict] = []

        def ev(kind: str, **fields) -> None:
            nonlocal seq
            seq += 1
            out.append({"seq": seq, "t_ns": t_end, "kind": kind, "run_id": self.run_id,
                        "simulated": True, **fields})
        for c in self.components:
            if c.spawn_t <= t_end and (c.exit_t is None or c.exit_t > t_end):
                ev("component", comp=c.comp, pid=c.pid, state="exited", exit_status=0)
        if self.trace:
            ev("trace", state="stopped", path=self.trace_path, nbytes=len(TRACE_PLACEHOLDER))
        ev("run_end", reason=reason, stats=stats)
        return out


class Simulation:
    def __init__(self, contracts: Contracts, scenario: Scenario, run_id: str, target: dict) -> None:
        self.contracts = contracts
        self.scenario = scenario
        self.name = scenario.name
        self.run_id = run_id
        self.target = target
        self.end_ns = scenario.duration_ms * MS
        self.now = 0
        self._queue: list[tuple[int, int, Callable[[], None]]] = []
        self._order = 0
        self._seq = 0
        self._corr = 0
        self.events: list[dict] = []
        self.core0 = Core0()
        self.servers: dict[str, Server] = {}
        self.faults = FaultBook(scenario.faults)
        self.components: list[ComponentRecord] = []
        self._waiting_logged: set[tuple[str, str]] = set()
        pid_rng = _rng(self.name, "pids")
        self.agent_pid = pid_rng.randrange(40_961, 200_000)
        self._pid_rng = pid_rng
        self.agent = Proc("trace-replay", self.agent_pid, AGENT_PRIORITY, True, 0)
        self._replay_busy = False
        self._replay_queue: list = []
        self.checker = Checker(contracts, self._next_seq, self._emit_engine)
        self._next_tick = TICK_NS
        #: Optional recorder of everything fed to the checker, as ("obs", Observation) and
        #: ("tick", t_ns) items; the engine parity test replays it through libtrace-engine.
        self.recording: list[tuple[str, object]] | None = None
        self.trace_path = f"/tmp/trace/traces/{run_id}.kev"

    # ------------------------------------------------------------------------ event plumbing

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _emit_engine(self, ev: dict) -> None:
        full = {"seq": ev["seq"], "t_ns": ev["t_ns"], "kind": ev["kind"],
                "run_id": self.run_id, "simulated": True}
        full.update((k, v) for k, v in ev.items() if k not in full)
        self.events.append(full)

    def side(self, kind: str, **fields) -> None:
        """A non-engine event (component, fault, stub_reply, mark, trace, log) at ``now``."""
        self._advance(self.now)
        self.events.append({"seq": self._next_seq(), "t_ns": self.now, "kind": kind,
                            "run_id": self.run_id, "simulated": True, **fields})

    def log(self, level: str, text: str) -> None:
        self.side("log", level=level, text=text)

    def _tick(self, t_ns: int) -> None:
        if self.recording is not None:
            self.recording.append(("tick", t_ns))
        self.checker.tick(t_ns)

    def _advance(self, t_ns: int) -> None:
        """Run the agent's 1 ms checker ticks that fall before ``t_ns``.  Like the drain loop,
        observations recorded at or before a tick are processed before that tick runs."""
        while self._next_tick < t_ns and self._next_tick <= self.end_ns:
            self._tick(self._next_tick)
            self._next_tick += TICK_NS

    def sender_exited(self, pid: int) -> None:
        """trace-agent reaped ``pid``: its periodic pulses are no longer expected."""
        self._advance(self.now)
        if self.recording is not None:
            self.recording.append(("exit", pid))
        self.checker.sender_exited(pid)

    def observe(self, obs: Observation) -> None:
        self._advance(obs.t_ns)
        if self.recording is not None:
            self.recording.append(("obs", obs))
        self.checker.observe(obs)

    def at(self, t: int, fn: Callable[[], None]) -> None:
        self._order += 1
        heapq.heappush(self._queue, (int(t), self._order, fn))

    # ----------------------------------------------------------------------------- transport

    def _msg_id(self, service: str, payload: bytes) -> str | None:
        svc = self.contracts.service(service)
        if svc is None or len(payload) < 2:
            return None
        m = svc.request_by_type(struct.unpack_from("<H", payload, 0)[0])
        return m.id if m else None

    def connect(self, proc: Proc, service: str, on_ok: Callable[[], None]) -> None:
        """``name_open`` with retry every 50 ms until the service is attached."""
        if proc.exit_t is not None and proc.exit_t <= self.now:
            return
        srv = self.servers.get(service)
        if srv is not None and srv.attached_at <= self.now:
            on_ok()
            return
        key = (proc.comp, service)
        if key not in self._waiting_logged:
            self._waiting_logged.add(key)
            self.log("info", f"{proc.comp}: name_open({service}) failed (ENOENT); retrying every 50 ms")
        self.at(self.now + 50 * MS, lambda: self.connect(proc, service, on_ok))

    def client_send(self, proc: Proc, tid: int, prio: int, service: str, payload: bytes,
                    on_done: Callable[[int, bytes], None]) -> None:
        """A MsgSend from ``proc`` as seen by its shim, with scenario faults applied."""
        t0 = self.now
        msg_id = self._msg_id(service, payload)
        fault = self.faults.take(t0, service, msg_id) if proc.observed else None
        if fault is not None and fault.kind == "corrupt":
            corrupted = self._corrupt(service, payload, fault)
            if corrupted is None:
                fault = None                         # not applicable; logged by _corrupt
            else:
                payload = corrupted
        src = Endpoint(proc.comp, proc.pid, tid, prio)
        self._do_send(src, proc.observed, service, payload, fault, on_done, duplicate_pass=False)

    def _do_send(self, src: Endpoint, observed: bool, service: str, payload: bytes,
                 fault: Fault | None, on_done: Callable[[int, bytes], None],
                 duplicate_pass: bool) -> None:
        self._corr += 1
        corr = self._corr
        server = self.servers.get(service)
        # The client's shim knows only the server's pid (thread and priority are -1); the agent
        # fills in the component name from its process table.
        dst = (Endpoint(server.endpoint.comp, server.endpoint.pid, -1, -1) if server is not None
               else UNKNOWN_ENDPOINT)
        msg_id = self._msg_id(service, payload)
        if fault is not None and not duplicate_pass:
            fields = dict(fault_kind=fault.kind, service=service, msg_id=msg_id or "?",
                          value=_json_num(fault.value), corr=corr)
            if fault.field:
                fields["field"] = fault.field
            self.side("fault", **fields)
        if observed:
            self.observe(Observation(OBS_SEND, self.now, service, src, dst, corr=corr, data=payload))

        def complete(status: int, data: bytes) -> None:
            if observed:
                kind = OBS_ERROR if status < 0 else OBS_REPLY
                self.observe(Observation(kind, self.now, service, src, dst, corr=corr,
                                         status=status, data=data))
            if fault is not None and fault.kind == "duplicate" and not duplicate_pass:
                # The shim sends the same payload a second time; the caller sees the 2nd reply.
                self.at(self.now + 5 * US, lambda: self._do_send(
                    src, observed, service, payload, fault, on_done, duplicate_pass=True))
                return
            on_done(status, data)

        if fault is not None and fault.kind == "drop" and not duplicate_pass:
            svc = self.contracts.service(service)
            m = svc.messages.get(msg_id) if (svc and msg_id) else None
            timeout_us = m.within_us if (m and m.within_us) else DROP_TIMEOUT_US
            self.at(self.now + timeout_us * US, lambda: complete(-ETIMEDOUT, b""))
            return
        if server is None:
            self.at(self.now + 10 * US, lambda: complete(-3, b""))       # ESRCH: server gone
            return
        delay_ns = int((fault.value or 0) * US) if (fault and fault.kind == "delay_us"
                                                    and not duplicate_pass) else 0
        transfer = 6 * US                                                # kernel message copy

        def deliver() -> None:
            server.handle(payload, src.prio, complete, corr)
        self.at(self.now + delay_ns + transfer, deliver)

    def _corrupt(self, service: str, payload: bytes, fault: Fault) -> bytes | None:
        svc = self.contracts.service(service)
        msg_id = self._msg_id(service, payload)
        msg = svc.messages.get(msg_id) if (svc and msg_id) else None
        fd = msg.field_named(fault.field) if (msg and fault.field) else None
        if fd is None:
            self.log("warning", f"fault corrupt not applied: {msg_id or '?'} on {service} has no "
                                f"contract field '{fault.field}'")
            return None
        buf = bytearray(payload)
        fd.write(buf, fault.value or 0)
        return bytes(buf)

    def client_pulse(self, proc: Proc, tid: int, prio: int, service: str, code: int,
                     value: int) -> None:
        """MsgSendPulse from ``proc``; pulse faults apply only when the pulse id is named."""
        svc = self.contracts.service(service)
        pd = svc.pulse_by_code(code) if svc else None
        fault = (self.faults.take(self.now, service, pd.id, pulse=True)
                 if (proc.observed and pd is not None) else None)
        src = Endpoint(proc.comp, proc.pid, tid, prio)
        copies = 1
        delay_ns = 0
        if fault is not None:
            self.side("fault", fault_kind=fault.kind, service=service, msg_id=pd.id,
                      value=_json_num(fault.value))
            if fault.kind == "drop":
                return                               # the pulse never leaves the sender
            if fault.kind == "duplicate":
                copies = 2
            elif fault.kind == "delay_us":
                delay_ns = int((fault.value or 0) * US)
            elif fault.kind == "corrupt":
                if fault.field == "code":
                    code = int(fault.value or 0)
                elif fault.field in ("value", None):
                    value = int(fault.value or 0)

        def send(remaining: int) -> None:
            if proc.observed:
                self.observe(Observation(OBS_PULSE, self.now, service, src,
                                         pulse_code=code, pulse_value=value))
            server = self.servers.get(service)
            if server is not None:
                server.pulse(code, value)
            if remaining > 1:
                self.at(self.now + 5 * US, lambda: send(remaining - 1))
        if delay_ns:
            self.at(self.now + delay_ns, lambda: send(copies))
        else:
            send(copies)

    # ----------------------------------------------------------------------------- building

    def _spawn(self, index: int, launch) -> None:
        mname = model_name(launch.component, launch.path)
        opts, flags = parse_flags(launch.args)
        prio = _opt_int(opts, "p", launch.priority if launch.priority is not None
                        else DEFAULT_PRIORITY.get(mname, 10))
        pid = self._pid_rng.randrange(200_000, 4_000_000)
        proc = Proc(launch.component, pid, prio, launch.observe, self.now)
        rec = ComponentRecord(launch.component, pid, self.now)
        self.components.append(rec)
        # Same fields as trace-agent's component event (launch config lives in the scenario).
        self.side("component", comp=launch.component, pid=pid, state="spawned", priority=prio)

        service = {"brake_ctrl": BRAKE_SERVICE, "fusion": FUSION_SERVICE}.get(mname)
        if service is not None and service in self.servers:
            # The agent attached the stub first; the real server's name_attach fails.
            exit_t = self.now + 2_200 * US

            def fail() -> None:
                self.log("warning", f"{launch.component}: name_attach({service}) failed: EEXIST "
                                    f"(the service is stubbed by trace-agent)")
                rec.exit_t = self.now
                proc.exit_t = self.now
                self.side("component", comp=launch.component, pid=pid, state="exited",
                          exit_status=1)
                self.sender_exited(pid)
            self.at(exit_t, fail)
            return

        if mname == "brake_ctrl":
            srv = BrakeCtrl(self, proc, opts)
            self.servers[BRAKE_SERVICE] = srv
        elif mname == "fusion":
            self.servers[FUSION_SERVICE] = Fusion(self, proc, flags)
        elif mname == "radar":
            Radar(self, proc)
        elif mname == "cpu_hog":
            self._setup_hog(proc, opts)

    def _setup_hog(self, proc: Proc, opts: dict[str, str]) -> None:
        burst_ms = max(_opt_int(opts, "b", 8), 0)
        interval_ms = max(_opt_int(opts, "i", 500), 1)
        step_ms = max(_opt_int(opts, "s", 3), 0)
        rng = _rng(self.name, "cpu_hog")
        bursts = []
        k = 1
        while burst_ms > 0:
            # cpu_hog.c: burst k starts at start + k * (interval + step) on an absolute schedule
            # (the step walks the burst across the 10 ms sensor grid); the wake-up lands on the
            # next 1 ms clock tick.
            t = proc.spawn_t + k * (interval_ms + step_ms) * MS + int(rng.uniform(0.0, 1.0) * MS)
            if t >= self.end_ns:
                break
            bursts.append((t, t + int(burst_ms * MS * rng.uniform(0.995, 1.005))))
            k += 1
        catchup = [int(rng.uniform(*CATCHUP_MS) * MS) for _ in bursts]
        self.core0.set_bursts(bursts, proc.prio, catchup)

    def _replay(self, send) -> None:
        if self._replay_busy:
            self._replay_queue.append(send)
            return
        srv = self.servers.get(send.service)
        if srv is None or srv.attached_at > self.now:
            self.log("warning", f"replay: {send.service} is not attached; send scheduled at "
                                f"{send.at_us} us skipped")
            self._replay_next()
            return
        self._replay_busy = True

        def done(status: int, data: bytes) -> None:
            self._replay_busy = False
            self._replay_next()
        self.client_send(self.agent, REPLAY_TID, AGENT_PRIORITY, send.service, send.payload, done)

    def _replay_next(self) -> None:
        if self._replay_queue:
            nxt = self._replay_queue.pop(0)
            self.at(self.now, lambda: self._replay(nxt))

    def build(self) -> RunPlan:
        sc = self.scenario
        self.side("run_start", scenario=sc.name, target=self.target,
                  contracts=self.contracts.contract_ids)
        self.at(100 * US, lambda: self.log(
            "info", "Simulated target: behavioural model of the brake-by-wire demo "
                    "(2 CPUs, calibrated against QNX 8.0 on QEMU x86_64). Not a real QNX system."))
        if sc.trace:
            self.at(200 * US, lambda: self.side("trace", state="started", path=self.trace_path))
        for service in sc.stubs:
            def make_stub(service: str = service) -> None:
                svc = self.contracts.service(service)
                comp = svc.contract_id if svc is not None else service   # as trace-agent names it
                if svc is None:
                    self.log("warning", f"stub {service}: no contract loaded for this service; "
                                        f"requests will be answered with MsgError(ENOSYS)")
                self.servers[service] = Stub(self, service, svc, comp)
                self.side("component", comp=comp, pid=self.agent_pid, state="stubbed")
            self.at(400 * US, make_stub)
        spawn_rng = _rng(self.name, "spawn")
        t = 1_000 * US
        for i, launch in enumerate(sc.launches):
            t += int(spawn_rng.uniform(1.1, 1.7) * MS)
            self.at(t, lambda i=i, launch=launch: self._spawn(i, launch))
        for m in sc.marks:
            self.at(int(m.at_ms * MS), lambda m=m: self.side("mark", label=m.label))
        for s in sc.sends:
            self.at(s.at_us * US, lambda s=s: self._replay(s))

        while self._queue:
            t, _, fn = heapq.heappop(self._queue)
            if t > self.end_ns:
                break
            self.now = max(self.now, t)
            fn()
        self.now = self.end_ns
        self._advance(self.end_ns + 1)              # remaining grid ticks, up to end_ns
        if self._next_tick - TICK_NS != self.end_ns:
            # The teardown tick.  Like trace-agent, checker time stops when the run's duration
            # has elapsed: stopping the components is not a missing pulse or a late reply.
            self._tick(self.end_ns)
        return RunPlan(self.events, self.end_ns, self.components, sc.trace, self.trace_path,
                       self.run_id, latency_msgs(self.contracts))


def build_run(contracts: Contracts, scenario: Scenario, run_id: str, target: dict) -> RunPlan:
    """Simulate ``scenario`` completely and return its deterministic event plan."""
    return Simulation(contracts, scenario, run_id, target).build()


def _json_num(v):
    """A fault value as trace-agent writes it: integral numbers without a fraction, None as null."""
    if isinstance(v, float) and v.is_integer() and abs(v) < 9.0e15:
        return int(v)
    return v


def latency_msgs(contracts: Contracts) -> list[str]:
    """Request ids that expect a reply, in contract order: the keys trace-agent reports in
    ``run_end.stats.max_latency_ns`` (when at least one reply was seen)."""
    out: list[str] = []
    for svc in contracts.services:
        for m in svc.messages.values():
            if not m.is_reply and m.reply and m.id not in out:
                out.append(m.id)
    return out


def compute_stats(events: list[dict], latency_ids: list[str] | None = None) -> dict:
    """``run_end.stats`` from the events actually emitted (PROTOCOL.md section 5).

    Same keys, in the same order, as trace-agent's ``run_end`` (which reads them from
    ``trc_checker_get_stats`` / ``trc_checker_max_latency``).  ``records_lost`` counts
    shared-memory ring overflow, which the simulator never has."""
    stats = {"msgs": 0, "replies": 0, "pulses": 0, "violations": 0, "violations_error": 0,
             "violations_warning": 0}
    max_lat: dict[str, int] = {}
    corr_msg: dict[int, str] = {}
    for ev in events:
        kind = ev["kind"]
        if kind == "msg":
            stats["msgs"] += 1
            corr_msg[ev["corr"]] = ev["msg_id"]
        elif kind == "reply":
            stats["replies"] += 1
            mid = corr_msg.get(ev["corr"])
            latency = ev.get("latency_ns")
            if mid and mid != "?" and ev.get("status", 0) >= 0 and isinstance(latency, int):
                max_lat[mid] = max(max_lat.get(mid, -1), latency)
        elif kind == "pulse":
            stats["pulses"] += 1
        elif kind == "violation":
            stats["violations"] += 1
            stats["violations_warning" if ev.get("severity") == "warning" else "violations_error"] += 1
    order = latency_ids if latency_ids is not None else list(max_lat)
    stats["max_latency_ns"] = {mid: max_lat[mid] for mid in order if mid in max_lat}
    stats["records_lost"] = 0
    return stats
