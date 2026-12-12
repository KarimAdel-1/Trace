"""TCP server speaking the trace-agent control protocol (PROTOCOL.md section 4) over a simulated target.

The simulator is a drop-in stand-in for ``trace-agent``: the host connects to it exactly as it
would to a QNX target, sends KCT/KST text, starts a run and receives JSON-lines evidence events.
Everything it emits is labelled ``"simulated": true`` and HELLO reports ``os: "QNX (simulated)"``.

Runs are simulated completely up front (deterministically, see :mod:`trace_qnx.sim.model`) and then
*paced* in real time so live views behave like a real target.  Set ``TRACE_SIM_SPEED`` to a value
greater than 1 to accelerate (``TRACE_SIM_SPEED=50`` plays a 5 s scenario in 0.1 s).
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field

from .kct import Contracts, KctError, parse_kct
from .kst import Scenario, parse_kst
from .model import TRACE_PLACEHOLDER, RunPlan, build_run, compute_stats

log = logging.getLogger("trace_qnx.sim")

PROTOCOL_VERSION = "trace/1"
SIM_VERSION = "0.1.0"
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
MAX_LINE = 4096
MAX_BODY = 8 * 1024 * 1024
TARGET_INFO = {
    "agent": "trace-sim",
    "version": SIM_VERSION,
    "os": "QNX (simulated)",
    "release": "8.0.0",
    "arch": "x86_64",
    "hostname": "trace-sim",
    "simulated": True,
}


def sim_speed() -> float:
    """Pacing factor from ``TRACE_SIM_SPEED``; only values > 1 accelerate."""
    try:
        speed = float(os.environ.get("TRACE_SIM_SPEED", "1"))
    except ValueError:
        return 1.0
    return speed if speed > 1.0 else 1.0


class _ProtocolError(Exception):
    pass


@dataclass
class _ActiveRun:
    run_id: str
    owner: "_Connection"
    scenario: str
    stop: threading.Event = field(default_factory=threading.Event)
    started: float = field(default_factory=time.monotonic)
    speed: float = 1.0
    thread: threading.Thread | None = None


class SimulatorServer:
    """Simulated trace-agent.  ``start()`` returns the bound port; ``stop()`` shuts everything down."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port
        self._sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._closing = threading.Event()
        self._lock = threading.Lock()
        self._run: _ActiveRun | None = None
        self._connections: set[_Connection] = set()
        self._traces: dict[str, bytes] = {}

    # ------------------------------------------------------------------------------ lifecycle

    def start(self) -> int:
        if self._sock is not None:
            return self.port
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":                       # on Windows SO_REUSEADDR allows port stealing
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.port))
        sock.listen(8)
        self._sock = sock
        self.port = sock.getsockname()[1]
        self._closing.clear()
        self._accept_thread = threading.Thread(target=self._accept_loop, name="trace-sim-accept",
                                               daemon=True)
        self._accept_thread.start()
        log.info("trace simulator listening on %s:%d", self.host, self.port)
        return self.port

    def stop(self) -> None:
        self._closing.set()
        with self._lock:
            run = self._run
        if run is not None:
            run.stop.set()
            if run.thread is not None and run.thread is not threading.current_thread():
                run.thread.join(timeout=5)
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        for conn in list(self._connections):
            conn.close()
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2)
            self._accept_thread = None

    def __enter__(self) -> "SimulatorServer":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def serve_forever(self) -> None:
        """Start (if needed) and block until interrupted with Ctrl+C."""
        self.start()
        try:
            while not self._closing.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while not self._closing.is_set():
            try:
                client, addr = self._sock.accept()
            except OSError:
                break
            client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn = _Connection(self, client, addr)
            self._connections.add(conn)
            threading.Thread(target=conn.serve, name=f"trace-sim-conn-{addr[1]}", daemon=True).start()

    # ---------------------------------------------------------------------------- run control

    def _begin_run(self, conn: "_Connection", run_id: str, contracts: Contracts,
                   scenario: Scenario) -> None:
        with self._lock:
            if self._run is not None:
                raise _ProtocolError(f"run '{self._run.run_id}' is already in progress")
            run = _ActiveRun(run_id=run_id, owner=conn, scenario=scenario.name, speed=sim_speed())
            self._run = run
        try:
            plan = build_run(contracts, scenario, run_id, dict(TARGET_INFO))
        except Exception as exc:                     # a model bug must not kill the connection
            log.exception("simulation failed")
            with self._lock:
                self._run = None
            raise _ProtocolError(f"simulation failed: {exc}") from exc
        conn.send({"kind": "ack", "cmd": "RUN", "ok": True,
                   "detail": f"run {run_id} started ({scenario.duration_ms} ms, simulated)"})
        run.started = time.monotonic()
        run.thread = threading.Thread(target=self._play, args=(run, plan), name=f"trace-sim-run-{run_id}",
                                      daemon=True)
        run.thread.start()

    def _play(self, run: _ActiveRun, plan: RunPlan) -> None:
        """Emit the plan's events paced to wall-clock time, then close the run."""
        conn = run.owner
        emitted = 0
        stopped = False
        try:
            for ev in plan.events:
                due = ev["t_ns"] / 1e9 / run.speed
                while True:
                    if run.stop.is_set():
                        stopped = True
                        break
                    remaining = due - (time.monotonic() - run.started)
                    if remaining <= 0:
                        break
                    run.stop.wait(min(remaining, 0.05))
                if stopped:
                    break
                if not conn.send(ev):
                    stopped = True
                    break
                emitted += 1
            if not stopped:
                end_due = plan.duration_ns / 1e9 / run.speed
                while not run.stop.is_set():
                    remaining = end_due - (time.monotonic() - run.started)
                    if remaining <= 0:
                        break
                    run.stop.wait(min(remaining, 0.05))
                stopped = run.stop.is_set() and (time.monotonic() - run.started) < end_due
            if stopped:
                t_end = min(int((time.monotonic() - run.started) * run.speed * 1e9), plan.duration_ns)
                reason = "stopped"
            else:
                t_end, reason = plan.duration_ns, "duration"
            stats = compute_stats(plan.events[:emitted], plan.latency_msgs)
            for ev in plan.finalize(emitted, t_end, reason, stats):
                conn.send(ev)
            if plan.trace:
                with self._lock:
                    self._traces[run.run_id] = TRACE_PLACEHOLDER
        finally:
            with self._lock:
                if self._run is run:
                    self._run = None

    def _stop_run(self) -> str:
        with self._lock:
            run = self._run
        if run is None:
            raise _ProtocolError("no run in progress")
        run.stop.set()
        return f"stopping run {run.run_id}"

    def _status(self, conn: "_Connection") -> dict:
        with self._lock:
            run = self._run
        status = {
            "state": "running" if run else "idle",
            "simulated": True,
            "contracts": conn.contracts.contract_ids if conn.contracts else [],
            "scenario": conn.scenario.name if conn.scenario else None,
        }
        if run is not None:
            status["run_id"] = run.run_id
            status["elapsed_ms"] = int((time.monotonic() - run.started) * run.speed * 1000)
        return status

    def _trace(self, run_id: str) -> bytes | None:
        with self._lock:
            return self._traces.get(run_id)

    def _forget(self, conn: "_Connection") -> None:
        self._connections.discard(conn)
        with self._lock:
            run = self._run
        if run is not None and run.owner is conn:
            run.stop.set()                           # the host went away: end its run


class _Connection:
    """One host connection: reads command lines, writes JSON lines (thread-safe)."""

    def __init__(self, server: SimulatorServer, sock: socket.socket, addr) -> None:
        self.server = server
        self.sock = sock
        self.addr = addr
        self.rfile = sock.makefile("rb")
        self._wlock = threading.Lock()
        self._closed = False
        self.contracts: Contracts | None = None
        self.scenario: Scenario | None = None

    def send(self, obj: dict) -> bool:
        data = (json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        with self._wlock:
            if self._closed:
                return False
            try:
                self.sock.sendall(data)
                return True
            except OSError:
                self._closed = True
                return False

    def send_raw(self, data: bytes) -> bool:
        with self._wlock:
            if self._closed:
                return False
            try:
                self.sock.sendall(data)
                return True
            except OSError:
                self._closed = True
                return False

    def close(self) -> None:
        with self._wlock:
            self._closed = True
        for closer in (self.rfile.close, lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                closer()
            except OSError:
                pass

    def _ack(self, cmd: str, ok: bool, detail: str | None = None, **extra) -> None:
        msg: dict = {"kind": "ack", "cmd": cmd, "ok": ok}
        if ok:
            if detail is not None:
                msg["detail"] = detail
        else:
            msg["error"] = detail or "failed"
        msg.update(extra)
        self.send(msg)

    def _read_body(self, nbytes_tok: str) -> str:
        try:
            n = int(nbytes_tok)
        except ValueError:
            raise _ProtocolError(f"invalid byte count '{nbytes_tok}'") from None
        if not 0 <= n <= MAX_BODY:
            raise _ProtocolError(f"byte count {n} outside 0..{MAX_BODY}")
        body = b""
        while len(body) < n:
            chunk = self.rfile.read(n - len(body))
            if not chunk:
                raise ConnectionError("connection closed while reading body")
            body += chunk
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _ProtocolError(f"body is not valid UTF-8 ({exc.reason} at byte {exc.start})") from None

    def serve(self) -> None:
        try:
            while True:
                raw = self.rfile.readline(MAX_LINE + 1)
                if not raw:
                    break
                if len(raw) > MAX_LINE and not raw.endswith(b"\n"):
                    self._ack("?", False, f"command line longer than {MAX_LINE} bytes")
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                if not self._dispatch(line):
                    break
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            self.server._forget(self)
            self.close()

    def _dispatch(self, line: str) -> bool:
        """Handle one command; returns False when the connection should close."""
        parts = line.split()
        cmd, args = parts[0], parts[1:]
        try:
            if cmd == "HELLO":
                if args != [PROTOCOL_VERSION]:
                    raise _ProtocolError(f"unsupported protocol '{' '.join(args)}' "
                                         f"(this agent speaks {PROTOCOL_VERSION})")
                self._ack("HELLO", True, "trace-sim ready", info=dict(TARGET_INFO))
            elif cmd == "LOAD":
                self._expect_args(cmd, args, 1)
                text = self._read_body(args[0])
                try:
                    contracts = parse_kct(text)
                except KctError as exc:
                    raise _ProtocolError(str(exc)) from None
                self.contracts = contracts
                n = len(contracts.services)
                self._ack("LOAD", True, f"{n} service{'s' if n != 1 else ''}")
            elif cmd == "SCENARIO":
                self._expect_args(cmd, args, 1)
                text = self._read_body(args[0])
                try:
                    scenario = parse_kst(text)
                except KctError as exc:
                    raise _ProtocolError(str(exc)) from None
                self.scenario = scenario
                self._ack("SCENARIO", True, f"scenario {scenario.name}: {len(scenario.launches)} "
                                            f"launches, {scenario.duration_ms} ms")
            elif cmd == "RUN":
                self._expect_args(cmd, args, 1)
                run_id = args[0]
                if not RUN_ID_RE.match(run_id):
                    raise _ProtocolError("run_id must match [A-Za-z0-9_-]{1,40}")
                if self.scenario is None:
                    raise _ProtocolError("no scenario loaded (send SCENARIO first)")
                self.server._begin_run(self, run_id, self.contracts or Contracts(), self.scenario)
            elif cmd == "STOP":
                self._ack("STOP", True, self.server._stop_run())
            elif cmd == "STATUS":
                status = self.server._status(self)
                detail = status["state"] + (f" {status['run_id']}" if "run_id" in status else "")
                self._ack("STATUS", True, detail, status=status)
            elif cmd == "FETCH_TRACE":
                self._expect_args(cmd, args, 1)
                blob = self.server._trace(args[0])
                if blob is None:
                    raise _ProtocolError(f"no trace captured for run '{args[0]}'")
                self._ack("FETCH_TRACE", True, f"{len(blob)} bytes (simulated placeholder, not a .kev)")
                self.send({"kind": "trace_blob", "run_id": args[0], "nbytes": len(blob),
                           "simulated": True})
                self.send_raw(blob)
            elif cmd == "BYE":
                self._ack("BYE", True, "bye")
                return False
            else:
                raise _ProtocolError(f"unknown command '{cmd}'")
        except _ProtocolError as exc:
            self._ack(cmd, False, str(exc))
        return True

    @staticmethod
    def _expect_args(cmd: str, args: list[str], n: int) -> None:
        if len(args) != n:
            raise _ProtocolError(f"{cmd} expects {n} argument{'s' if n != 1 else ''}")
