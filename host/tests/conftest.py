"""Shared fixtures: import path, example workspace, synthetic evidence and a fake trace-agent."""

from __future__ import annotations

import json
import os
import shutil
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

HOST_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = HOST_DIR.parent
EXAMPLES_DIR = PROJECT_DIR / "examples" / "brake-by-wire"
PROTOCOL_MD = PROJECT_DIR / "docs" / "PROTOCOL.md"

if str(HOST_DIR) not in sys.path:
    sys.path.insert(0, str(HOST_DIR))

# A developer's .env or exported key must never turn a test into a real, billed API call.
os.environ["TRACE_ENV_FILE"] = ""
os.environ.pop("OPENAI_API_KEY", None)


# ---------------------------------------------------------------------------- workspace

@pytest.fixture
def example_ws(tmp_path):
    """A private copy of examples/brake-by-wire as a workspace."""
    root = tmp_path / "ws"
    shutil.copytree(EXAMPLES_DIR, root, ignore=shutil.ignore_patterns(".trace", "regressions"))
    from trace_qnx.workspace import Workspace
    return Workspace(root)


# ---------------------------------------------------------------------------- synthetic evidence

def brake_req_payload(seq: int, decel: float, deadline_us: int = 5000) -> str:
    return struct.pack("<HHIfI", 0x2001, 0, seq, decel, deadline_us).hex()


def brake_ack_payload(seq: int, status: int = 0) -> str:
    return struct.pack("<HHI", 0x2081, status, seq).hex()


def radar_payload(seq: int, range_m: float, closing: float) -> str:
    return struct.pack("<HHIff", 0x1001, 0, seq, range_m, closing).hex()


def _server(dst: dict) -> dict:
    """Reply src: the server endpoint, thread and priority unknown to the client-side shim."""
    return {"comp": dst["comp"], "pid": dst["pid"], "tid": -1, "prio": -1}


def _client(src: dict) -> dict:
    return {"comp": src["comp"], "pid": src["pid"]}


def make_events(run_id: str = "test-run-0001", *, slow_seq: int | None = 3, n: int = 6,
                simulated: bool = False, end_reason: str = "duration") -> list[dict]:
    """A realistic little run: radar -> fusion -> brake_ctrl traffic, one late BRAKE_ACK."""
    events: list[dict] = []
    seq = 0

    def add(kind: str, t_ns: int, **fields) -> dict:
        nonlocal seq
        seq += 1
        ev = {"seq": seq, "t_ns": t_ns, "kind": kind, "run_id": run_id, "simulated": simulated, **fields}
        events.append(ev)
        return ev

    target = {"agent": "trace-agent", "version": "0.1.0", "os": "QNX", "release": "8.0.0",
              "arch": "x86_64", "hostname": "qnx-test"}
    add("run_start", 0, scenario="priority_inversion", target=target, contracts=["radar_fusion", "brake_ctrl"])
    add("component", 1_000_000, comp="brake_ctrl", pid=4101, state="spawned", priority=20)
    add("component", 1_500_000, comp="fusion", pid=4102, state="spawned", priority=10)
    add("component", 2_000_000, comp="radar", pid=4103, state="spawned", priority=10)
    add("mark", 3_000_000, label="load phase begins")
    corr = 100
    for i in range(1, n + 1):
        t = i * 20_000_000
        corr += 1
        radar = add("msg", t, service="trace_demo/fusion", msg_id="RADAR_FRAME", type=0x1001, size=16,
                    src={"comp": "radar", "pid": 4103, "tid": 1, "prio": 10}, dst={"comp": "fusion", "pid": 4102},
                    payload_hex=radar_payload(i, 40.0 - i, 12.5), decoded={"seq": i, "range_m": 40.0 - i,
                                                                           "closing_mps": 12.5}, corr=corr)
        # replies travel server -> client: src is the replying server, dst the client (as the engine)
        add("reply", t + 300_000, service="trace_demo/fusion", msg_id="RADAR_ACK", type=0x1081, size=8, corr=corr,
            latency_ns=300_000, status=0, payload_hex=struct.pack("<HHI", 0x1081, 0, i).hex(),
            decoded={"status": 0, "seq": i}, src=_server(radar["dst"]), dst=_client(radar["src"]))
        corr += 1
        latency = 7_200_000 if i == slow_seq else 1_100_000 + i * 10_000
        req = add("msg", t + 1_000_000, service="trace_demo/brake_ctrl", msg_id="BRAKE_REQ", type=0x2001, size=16,
                  src={"comp": "fusion", "pid": 4102, "tid": 2, "prio": 10},
                  dst={"comp": "brake_ctrl", "pid": 4101}, payload_hex=brake_req_payload(i, 3.5),
                  decoded={"seq": i, "decel_mps2": 3.5, "deadline_us": 5000}, corr=corr)
        if i == 1:
            add("violation", t + 1_000_100, rule="prio.min", severity="error", service="trace_demo/brake_ctrl",
                msg_id="BRAKE_REQ", expected=">= 15", observed="10",
                message="BRAKE_REQ sent at priority 10, contract requires at least 15", evidence=[req["seq"]])
        rep = add("reply", t + 1_000_000 + latency, service="trace_demo/brake_ctrl", msg_id="BRAKE_ACK", type=0x2081,
                  size=8, corr=corr, latency_ns=latency, status=0, payload_hex=brake_ack_payload(i),
                  decoded={"status": 0, "seq": i}, src=_server(req["dst"]), dst=_client(req["src"]))
        if i == slow_seq:
            add("violation", rep["t_ns"], rule="timing.reply_within", severity="error",
                service="trace_demo/brake_ctrl", msg_id="BRAKE_REQ", expected="<= 5000 us",
                observed=f"{latency // 1000} us",
                message=f"BRAKE_ACK arrived {latency / 1e6:.1f} ms after BRAKE_REQ; deadline is 5 ms",
                evidence=[req["seq"], rep["seq"]])
    add("pulse", 130_000_000, service="trace_demo/fusion", pulse_id="SENSOR_TICK", code=1, value=13,
        src={"comp": "radar", "pid": 4103, "tid": 1, "prio": 10}, interval_ns=10_100_000)
    n_viol = sum(1 for e in events if e["kind"] == "violation")
    add("run_end", 200_000_000, reason=end_reason,
        stats={"msgs": 2 * n, "replies": 2 * n, "pulses": 1, "violations": n_viol,
               "max_latency_ns": {"BRAKE_REQ": max(e["latency_ns"] for e in events if e.get("msg_id") == "BRAKE_ACK")}})
    return events


@pytest.fixture
def events():
    return make_events()


# ---------------------------------------------------------------------------- fake agent

class FakeAgent:
    """A scripted trace-agent on 127.0.0.1 speaking PROTOCOL.md section 4.

    It deliberately writes in small, odd-sized chunks so the client's line reassembly is
    exercised, emits ``run_start`` *before* the RUN ack, and sends the FETCH_TRACE ack *after*
    the trace bytes.
    """

    def __init__(self, events: list[dict] | None = None, *, chunk: int = 7, event_delay: float = 0.0,
                 trace: bytes = b"KEV\x00fake-trace", reject: dict[str, str] | None = None,
                 hold_open: bool = False, trace_ack_first: bool = False) -> None:
        self.events = events if events is not None else make_events()
        self.trace_ack_first = trace_ack_first   # real trace-agent order: ack, trace_blob, bytes
        self.chunk = chunk
        self.event_delay = event_delay
        self.trace = trace
        self.reject = reject or {}
        self.hold_open = hold_open         # wait for STOP instead of finishing the event script
        self.received: dict[str, object] = {}
        self.commands: list[str] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(4)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def target(self) -> str:
        return f"127.0.0.1:{self.port}"

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _write(self, conn: socket.socket, data: bytes, lock: threading.Lock) -> None:
        with lock:
            for i in range(0, len(data), self.chunk):
                conn.sendall(data[i:i + self.chunk])

    def _obj(self, conn, obj: dict, lock) -> None:
        self._write(conn, (json.dumps(obj) + "\n").encode(), lock)

    def _ack(self, conn, lock, cmd: str, **extra) -> None:
        if cmd in self.reject:
            self._obj(conn, {"kind": "ack", "cmd": cmd, "ok": False, "error": self.reject[cmd]}, lock)
        else:
            self._obj(conn, {"kind": "ack", "cmd": cmd, "ok": True, **extra}, lock)

    def _session(self, conn: socket.socket) -> None:
        buf = bytearray()
        lock = threading.Lock()
        stop_flag = threading.Event()
        streamer: threading.Thread | None = None
        run_id = "?"

        def read_line() -> bytes | None:
            while b"\n" not in buf:
                data = conn.recv(4096)
                if not data:
                    return None
                buf.extend(data)
            idx = buf.index(b"\n")
            line = bytes(buf[:idx])
            del buf[: idx + 1]
            return line

        def read_body(n: int) -> bytes:
            while len(buf) < n:
                buf.extend(conn.recv(4096))
            body = bytes(buf[:n])
            del buf[:n]
            return body

        def stream(evs: list[dict]) -> None:
            last_seq = 0
            for ev in evs[1:]:
                if stop_flag.is_set():
                    break
                if ev["kind"] == "run_end":
                    if self.hold_open:
                        stop_flag.wait(30)
                        break
                    self._obj(conn, ev, lock)
                    return
                if self.event_delay:
                    time.sleep(self.event_delay)
                self._obj(conn, ev, lock)
                last_seq = ev["seq"]
            end = dict(evs[-1])
            end.update(seq=last_seq + 1, reason="stopped")
            self._obj(conn, end, lock)

        try:
            while True:
                line = read_line()
                if line is None:
                    return
                text = line.decode().strip()
                cmd, _, arg = text.partition(" ")
                self.commands.append(cmd)
                if cmd == "HELLO":
                    self._ack(conn, lock, "HELLO", info={"agent": "trace-agent", "version": "0.1.0", "os": "QNX",
                                                         "release": "8.0.0", "arch": "x86_64",
                                                         "hostname": "fake"})
                elif cmd in ("LOAD", "SCENARIO"):
                    self.received[cmd] = read_body(int(arg)).decode()
                    self._ack(conn, lock, cmd, detail="ok")
                elif cmd == "RUN":
                    run_id = arg
                    evs = [dict(e, run_id=run_id) for e in self.events]
                    # run_start goes out before the ack, as a real agent may do.
                    self._obj(conn, evs[0], lock)
                    self._ack(conn, lock, "RUN")
                    if "RUN" not in self.reject:
                        streamer = threading.Thread(target=stream, args=(evs,), daemon=True)
                        streamer.start()
                elif cmd == "STOP":
                    stop_flag.set()
                    self._ack(conn, lock, "STOP")
                elif cmd == "STATUS":
                    self._ack(conn, lock, "STATUS", detail={"state": "idle"})
                elif cmd == "FETCH_TRACE":
                    if streamer is not None:
                        streamer.join(5)
                    if self.trace_ack_first:
                        self._ack(conn, lock, "FETCH_TRACE")
                    self._obj(conn, {"kind": "trace_blob", "run_id": arg, "nbytes": len(self.trace)}, lock)
                    self._write(conn, self.trace, lock)
                    if not self.trace_ack_first:
                        self._ack(conn, lock, "FETCH_TRACE")
                elif cmd == "BYE":
                    self._ack(conn, lock, "BYE")
                    return
                else:
                    self._obj(conn, {"kind": "ack", "cmd": cmd, "ok": False, "error": "unknown command"}, lock)
        except OSError:
            return
        finally:
            stop_flag.set()
            try:
                conn.close()
            except OSError:
                pass


@pytest.fixture
def fake_agent():
    agents: list[FakeAgent] = []

    def factory(*args, **kwargs) -> FakeAgent:
        agent = FakeAgent(*args, **kwargs)
        agents.append(agent)
        return agent

    yield factory
    for a in agents:
        a.close()
