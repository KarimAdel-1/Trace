"""Simulator: agent protocol conformance (PROTOCOL.md section 4), event stream invariants
(section 5), the demo stories, faults, stubs, replay, determinism and the KCT/KST parsers.

The protocol tests talk to :class:`trace_qnx.sim.SimulatorServer` over a raw socket, so they check the
wire format itself rather than what ``trace_qnx.client`` makes of it.
"""

from __future__ import annotations

import json
import re
import socket
import struct
import time
from collections import Counter

import pytest

from conftest import EXAMPLES_DIR
from trace_qnx.sim import SimulatorServer
from trace_qnx.sim.checker import fmt_dur, format_value
from trace_qnx.sim.kct import KctError, parse_kct
from trace_qnx.sim.kst import KstError, parse_kst
from trace_qnx.sim.model import TRACE_PLACEHOLDER, parse_flags, world

# The KCT example from PROTOCOL.md section 2, plus the fusion service.
KCT = """kct 1
service trace_demo/brake_ctrl brake_ctrl
msg BRAKE_INIT type 0x2000 size 4 4 reply BRAKE_ACK within_us 5000
field BRAKE_INIT version u16 2 eq 1
msg BRAKE_REQ type 0x2001 size 16 16 reply BRAKE_ACK within_us 5000 min_prio 15
field BRAKE_REQ seq u32 4 monotonic
field BRAKE_REQ decel_mps2 f32 8 range 0 9.81
field BRAKE_REQ deadline_us u32 12
rmsg BRAKE_ACK type 0x2081 size 8 8
field BRAKE_ACK status u16 2 oneof 0,1
field BRAKE_ACK seq u32 4
stub BRAKE_ACK status 0
stub BRAKE_ACK seq $req.seq
state initial idle
trans idle BRAKE_INIT armed
trans armed BRAKE_REQ armed
end
service trace_demo/fusion radar_fusion
msg RADAR_FRAME type 0x1001 size 16 16 reply RADAR_ACK within_us 2000
field RADAR_FRAME seq u32 4 monotonic
field RADAR_FRAME range_m f32 8 range 0 300
field RADAR_FRAME closing_mps f32 12 range -100 100
rmsg RADAR_ACK type 0x1081 size 8 8
field RADAR_ACK status u16 2 oneof 0,1
field RADAR_ACK seq u32 4
stub RADAR_ACK status 0
stub RADAR_ACK seq $req.seq
pulse SENSOR_TICK code 1 period_us 10000 jitter_us 2000
end
"""

LAUNCH = """launch brake_ctrl 20 1 /tmp/trace/brake_ctrl
launch fusion - 1 /tmp/trace/fusion {fusion_args}
launch radar - 1 /tmp/trace/radar
{extra}"""


def kst(name: str = "proto", duration_ms: int = 400, body: str | None = None, trace: bool = False,
        fusion_args: str = "", extra: str = "") -> str:
    if body is None:
        body = LAUNCH.format(fusion_args=fusion_args, extra=extra)
    return (f"kst 1\nname {name}\nduration_ms {duration_ms}\ntrace {'on' if trace else 'off'}\n"
            f"{body}\nend\n")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("TRACE_SIM_SPEED", "50")


@pytest.fixture
def sim():
    server = SimulatorServer()
    server.start()
    yield server
    server.stop()


class Wire:
    """A raw agent-protocol client: sends command lines, reads JSON lines and raw bytes."""

    def __init__(self, port: int) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=20)
        self.buf = b""

    def close(self) -> None:
        self.sock.close()

    def send(self, line: str, body: str | None = None) -> None:
        data = line.encode() + b"\n"
        if body is not None:
            data += body.encode()
        self.sock.sendall(data)

    def _fill(self) -> None:
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ConnectionError("simulator closed the connection")
        self.buf += chunk

    def line(self) -> dict:
        while b"\n" not in self.buf:
            self._fill()
        raw, self.buf = self.buf.split(b"\n", 1)
        assert b"\r" not in raw
        return json.loads(raw.decode("utf-8"))

    def raw(self, n: int) -> bytes:
        while len(self.buf) < n:
            self._fill()
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def ack(self, cmd: str) -> dict:
        msg = self.line()
        assert msg["kind"] == "ack" and msg["cmd"] == cmd, msg
        return msg

    def command(self, cmd: str, *args: str, body: str | None = None) -> dict:
        line = " ".join([cmd, *args])
        if body is not None:
            line = f"{cmd} {len(body.encode())}"
        self.send(line, body)
        return self.ack(cmd)

    def events(self) -> list[dict]:
        out = []
        while True:
            ev = self.line()
            out.append(ev)
            if ev.get("kind") == "run_end":
                return out


@pytest.fixture
def wire(sim):
    w = Wire(sim.port)
    yield w
    w.close()


def _run(wire: Wire, kst_text: str, run_id: str = "run-1", kct_text: str = KCT) -> list[dict]:
    assert wire.command("HELLO", "trace/1")["ok"]
    assert wire.command("LOAD", body=kct_text)["ok"]
    assert wire.command("SCENARIO", body=kst_text)["ok"]
    assert wire.command("RUN", run_id)["ok"]
    return wire.events()


# ------------------------------------------------------------------------------ protocol


def test_hello_reports_a_simulated_qnx_target(wire):
    ack = wire.command("HELLO", "trace/1")
    assert ack["ok"] is True
    info = ack["info"]
    assert list(info)[:6] == ["agent", "version", "os", "release", "arch", "hostname"]
    assert info["os"] == "QNX (simulated)" and info["arch"] == "x86_64" and info["release"] == "8.0.0"


def test_every_command_gets_exactly_one_ack(wire):
    assert wire.command("HELLO", "trace/2")["ok"] is False          # unsupported protocol
    assert wire.command("LOAD", body=KCT) == {"kind": "ack", "cmd": "LOAD", "ok": True,
                                              "detail": "2 services"}
    bad = wire.command("LOAD", body="kct 1\nservice a b\nmsg X type 0x10 size 2 2\nfield X v u24 0\nend\n")
    assert bad["ok"] is False and bad["error"] == ("line 4: unknown field type 'u24' (expected u8, "
                                                   "u16, u32, u64, i8, i16, i32, i64, f32 or f64)")
    assert wire.command("SCENARIO", body="kst 1\nname x\nend\n")["ok"] is False   # no duration
    assert wire.command("RUN", "not valid!")["ok"] is False
    assert wire.command("STOP")["ok"] is False                     # nothing running
    status = wire.command("STATUS")
    assert status["ok"] is True and status["status"]["state"] == "idle"
    assert wire.command("FETCH_TRACE", "nope")["ok"] is False
    assert wire.command("FROB")["ok"] is False
    assert wire.command("BYE")["ok"] is True
    with pytest.raises((ConnectionError, OSError)):
        wire.line()


def test_last_good_load_survives_a_rejected_one(wire):
    wire.command("LOAD", body=KCT)
    assert wire.command("LOAD", body="kct 2\n")["ok"] is False
    evs = _run(wire, kst())
    assert evs[0]["contracts"] == ["brake_ctrl", "radar_fusion"]


def test_run_stream_invariants(wire):
    evs = _run(wire, kst(duration_ms=600))
    assert evs[0]["kind"] == "run_start" and evs[-1]["kind"] == "run_end"
    assert evs[0]["target"]["os"] == "QNX (simulated)" and evs[0]["scenario"] == "proto"
    assert [e["seq"] for e in evs] == list(range(1, len(evs) + 1))
    assert all(list(e)[:5] == ["seq", "t_ns", "kind", "run_id", "simulated"] for e in evs)
    assert all(e["simulated"] is True and e["run_id"] == "run-1" for e in evs)
    times = [e["t_ns"] for e in evs]
    assert times == sorted(times) and times[-1] <= 600_000_000 + 1

    end = evs[-1]
    assert end["reason"] == "duration"
    stats = end["stats"]
    kinds = Counter(e["kind"] for e in evs)
    assert list(stats) == ["msgs", "replies", "pulses", "violations", "violations_error",
                           "violations_warning", "max_latency_ns", "records_lost"]
    assert (stats["msgs"], stats["replies"], stats["pulses"], stats["violations"]) == (
        kinds["msg"], kinds["reply"], kinds["pulse"], kinds["violation"])
    assert stats["records_lost"] == 0
    replies = [e for e in evs if e["kind"] == "reply" and e["msg_id"] == "BRAKE_ACK"]
    assert stats["max_latency_ns"]["BRAKE_REQ"] == max(
        e["latency_ns"] for e in replies if e["corr"] in
        {m["corr"] for m in evs if m["kind"] == "msg" and m["msg_id"] == "BRAKE_REQ"})
    # Every component that was spawned is reported exited when the run ends.
    spawned = {e["comp"] for e in evs if e["kind"] == "component" and e["state"] == "spawned"}
    exited = {e["comp"] for e in evs if e["kind"] == "component" and e["state"] == "exited"}
    assert spawned == exited == {"brake_ctrl", "fusion", "radar"}


def test_wire_lines_are_compact_utf8_json(sim):
    sock = socket.create_connection(("127.0.0.1", sim.port), timeout=20)
    try:
        payload = KCT.encode()
        sock.sendall(b"HELLO trace/1\n" + f"LOAD {len(payload)}\n".encode() + payload)
        data = b""
        while data.count(b"\n") < 2:
            data += sock.recv(4096)
        lines = data.split(b"\n")[:2]
        assert all(json.loads(line)["kind"] == "ack" for line in lines)
    finally:
        sock.close()


def test_events_reach_the_host_paced_in_real_time(monkeypatch, wire):
    monkeypatch.setenv("TRACE_SIM_SPEED", "1")
    t0 = time.monotonic()
    evs = _run(wire, kst(duration_ms=300))
    assert time.monotonic() - t0 >= 0.28
    assert evs[-1]["reason"] == "duration"


def test_stop_ends_the_run_early_and_status_reports_it(monkeypatch, sim):
    monkeypatch.setenv("TRACE_SIM_SPEED", "1")
    w = Wire(sim.port)
    try:
        w.command("HELLO", "trace/1")
        w.command("LOAD", body=KCT)
        w.command("SCENARIO", body=kst(duration_ms=20_000))
        w.command("RUN", "long-run")
        assert w.line()["kind"] == "run_start"
        time.sleep(0.2)
        other = Wire(sim.port)                      # a second connection sees the active run
        try:
            st = other.command("STATUS")["status"]
            assert st["state"] == "running" and st["run_id"] == "long-run"
            other.command("LOAD", body=KCT)
            other.command("SCENARIO", body=kst())
            assert other.command("RUN", "second")["ok"] is False       # one run at a time
        finally:
            other.close()
        w.send("STOP")
        rest, acks = [], []
        while True:
            msg = w.line()
            (acks if msg["kind"] == "ack" else rest).append(msg)
            if msg["kind"] == "run_end":
                break
        assert acks and acks[0]["cmd"] == "STOP" and acks[0]["ok"] is True
        assert rest[-1]["reason"] == "stopped" and rest[-1]["t_ns"] < 5_000_000_000
    finally:
        w.close()


def test_trace_events_and_placeholder_blob(wire):
    evs = _run(wire, kst(trace=True))
    traces = [e for e in evs if e["kind"] == "trace"]
    assert [t["state"] for t in traces] == ["started", "stopped"]
    assert traces[0]["path"] == traces[1]["path"] and traces[0]["path"].endswith("run-1.kev")
    assert traces[1]["nbytes"] == len(TRACE_PLACEHOLDER)
    # Real trace-agent order: ack, trace_blob header line, then exactly nbytes raw bytes.
    wire.send("FETCH_TRACE run-1")
    assert wire.ack("FETCH_TRACE")["ok"] is True
    head = wire.line()
    assert head["kind"] == "trace_blob" and head["run_id"] == "run-1"
    blob = wire.raw(head["nbytes"])
    assert blob == TRACE_PLACEHOLDER and blob.startswith(b"TRACE-SIM-NOT-A-KEV")
    assert wire.command("STATUS")["ok"] is True       # the session is still in sync


def test_unknown_components_are_spawned_and_generate_nothing(wire):
    body = "launch logger 12 1 /opt/acme/logger -v\nlaunch helper - 0 /opt/acme/helper"
    evs = _run(wire, kst(body=body))
    comps = [e for e in evs if e["kind"] == "component"]
    assert [(c["comp"], c["state"]) for c in comps] == [
        ("logger", "spawned"), ("helper", "spawned"), ("logger", "exited"), ("helper", "exited")]
    assert comps[0]["priority"] == 12
    assert not any(e["kind"] in ("msg", "reply", "pulse", "violation") for e in evs)


def test_marks_are_emitted_at_their_time(wire):
    evs = _run(wire, kst(extra="mark 100 load phase begins\nmark 250 second"))
    marks = [e for e in evs if e["kind"] == "mark"]
    assert [(m["label"], m["t_ns"]) for m in marks] == [("load phase begins", 100_000_000),
                                                       ("second", 250_000_000)]


# ------------------------------------------------------------------------- demo stories


def _violations(evs: list[dict]) -> Counter:
    return Counter(e["rule"] for e in evs if e["kind"] == "violation")


def _story(wire: Wire, name: str) -> list[dict]:
    from trace_qnx.workspace import Workspace
    ws = Workspace(EXAMPLES_DIR)
    entry = ws.scenario(name)
    assert entry is not None and entry.result.ok
    return _run(wire, entry.result.kst, run_id=name.replace("_", "-"),
                kct_text=ws.bundle_kct(entry.result.model["contracts"]))


def test_nominal_and_fixed_scenarios_are_clean(sim):
    for name in ("nominal", "priority_fixed", "stubbed_brake"):
        w = Wire(sim.port)
        try:
            evs = _story(w, name)
        finally:
            w.close()
        assert _violations(evs) == Counter(), name
        lat = [e["latency_ns"] for e in evs if e["kind"] == "reply" and e["msg_id"] == "BRAKE_ACK"]
        assert lat and max(lat) < 5_000_000, name


def test_priority_inversion_misses_deadlines_during_hog_bursts(wire):
    evs = _story(wire, "priority_inversion")
    rules = _violations(evs)
    assert rules["prio.min"] > 0 and rules["timing.reply_within"] > 0
    assert set(rules) == {"prio.min", "timing.reply_within"}
    late = [e for e in evs if e["kind"] == "violation" and e["rule"] == "timing.reply_within"]
    assert all(re.fullmatch(r"BRAKE_ACK arrived \d+\.\d\d ms after BRAKE_REQ; contract allows 5\.00 ms",
                            v["message"]) for v in late)
    by_seq = {e["seq"]: e for e in evs}
    for v in late:
        req, rep = (by_seq[s] for s in v["evidence"])
        assert req["kind"] == "msg" and rep["kind"] == "reply" and req["corr"] == rep["corr"] == v["corr"]
        assert rep["latency_ns"] > 5_000_000
    prio = next(e for e in evs if e["kind"] == "violation" and e["rule"] == "prio.min")
    assert prio["message"] == "fusion sent BRAKE_REQ at priority 10; contract requires at least 15"
    # The late replies are clustered in hog bursts (8 ms every ~500 ms), not spread evenly, and
    # their number is in the range seen on the QNX target (4-9 per 5 s run, worst 10-12 ms).
    assert len({v["t_ns"] // 400_000_000 for v in late}) <= len(late)
    assert 3 <= len(late) <= 12
    assert 9_000_000 < max(by_seq[v["evidence"][1]]["latency_ns"] for v in late) < 13_500_000


def test_priority_overcorrected_starves_the_radar_path(wire):
    """fusion -p 40: brake work inherits 40, above radar's 35, and delays fusion's frame handler."""
    evs = _story(wire, "priority_overcorrected")
    late = [e for e in evs if e["kind"] == "violation"]
    assert late and {(v["rule"], v["msg_id"]) for v in late} == {("timing.reply_within", "RADAR_FRAME")}
    assert all(re.fullmatch(r"RADAR_ACK arrived \d+\.\d\d ms after RADAR_FRAME; contract allows 2\.00 ms",
                            v["message"]) for v in late)
    frames = [e for e in evs if e["kind"] == "msg" and e["msg_id"] == "RADAR_FRAME"]
    assert 0.05 * len(frames) <= len(late) <= 0.2 * len(frames)      # target: ~22-34 of ~246
    lat = [e["latency_ns"] for e in evs if e["kind"] == "reply" and e["msg_id"] == "BRAKE_ACK"]
    assert lat and max(lat) < 5_000_000


def test_scenario_verdicts_match_the_target():
    from trace_qnx.workspace import Workspace
    from trace_qnx.sim.kct import parse_kct
    from trace_qnx.sim.kst import parse_kst
    from trace_qnx.sim.model import Simulation
    ws = Workspace(EXAMPLES_DIR)
    expected = {"priority_inversion": {("prio.min", "BRAKE_REQ"), ("timing.reply_within", "BRAKE_REQ")},
                "priority_overcorrected": {("timing.reply_within", "RADAR_FRAME")},
                "priority_fixed": set(), "nominal": set(),
                "regress_priority_inversion_a3c9": {("prio.min", "BRAKE_REQ"),
                                                    ("timing.reply_within", "BRAKE_REQ")}}
    for name, rules in expected.items():
        entry = ws.scenario(name)
        kct = ws.bundle_kct(entry.result.model["contracts"])
        evs = Simulation(parse_kct(kct), parse_kst(entry.result.kst), "v", {}).build().events
        got = {(e["rule"], e["msg_id"]) for e in evs if e["kind"] == "violation"}
        assert got == rules, name


@pytest.mark.parametrize("prio", ["16", "31", "34", "35", "40"])
def test_fusion_priority_above_the_hog_meets_the_deadline(wire, prio):
    from trace_qnx.workspace import Workspace
    ws = Workspace(EXAMPLES_DIR)
    entry = ws.scenario("priority_inversion")
    text = entry.result.kst.replace("/tmp/trace/fusion -p 10", f"/tmp/trace/fusion -p {prio}")
    assert text != entry.result.kst
    evs = _run(wire, text, kct_text=ws.bundle_kct(entry.result.model["contracts"]))
    rules = _violations(evs)
    assert "prio.min" not in rules
    late = {e["msg_id"] for e in evs if e["kind"] == "violation" and e["rule"] == "timing.reply_within"}
    if int(prio) >= 35:                           # brake work now outranks fusion's radar handler
        assert late == {"RADAR_FRAME"}
    elif int(prio) >= 31:                         # above the hog, below radar: the fix
        assert late == set()
    else:                                         # above min_prio but still below the hog
        assert late == {"BRAKE_REQ"}


def test_clamp_bug_sends_unclamped_decel_close_to_the_obstacle(wire):
    evs = _story(wire, "clamp_bug")
    assert set(_violations(evs)) == {"field.range"}
    by_seq = {e["seq"]: e for e in evs}
    for v in (e for e in evs if e["kind"] == "violation"):
        msg = by_seq[v["evidence"][0]]
        assert v["field"] == "decel_mps2" and msg["decoded"]["decel_mps2"] > 9.81
        assert 9.81 < msg["decoded"]["decel_mps2"] < 13.5
        assert v["t_ns"] > 0.75 * 5_000_000_000            # only once range < 4 m
    reqs = [e["decoded"]["decel_mps2"] for e in evs if e["kind"] == "msg" and e["msg_id"] == "BRAKE_REQ"]
    assert reqs[0] < 2.5 and max(reqs) > 11.5             # braking demand rises over the run


def test_skip_init_violates_the_brake_protocol_once(wire):
    evs = _story(wire, "protocol_skip_init")
    assert _violations(evs) == Counter({"protocol.order": 1})
    v = next(e for e in evs if e["kind"] == "violation")
    assert v["message"].startswith("BRAKE_REQ arrived in state 'idle'")
    assert any(e["kind"] == "log" and "BRAKE_INIT late" in e["text"] for e in evs)


def test_stubbed_service_is_answered_from_the_contract(wire):
    evs = _story(wire, "stubbed_brake")
    stubbed = [e for e in evs if e["kind"] == "component" and e["state"] == "stubbed"]
    assert [s["comp"] for s in stubbed] == ["brake_ctrl"]
    stub_replies = [e for e in evs if e["kind"] == "stub_reply"]
    assert stub_replies and all(e["service"] == "trace_demo/brake_ctrl" for e in stub_replies)
    reqs = {e["corr"]: e for e in evs if e["kind"] == "msg" and e["msg_id"] == "BRAKE_REQ"}
    checked = 0
    for sr in stub_replies:
        if sr["corr"] in reqs:
            status, seq = struct.unpack_from("<HI", bytes.fromhex(sr["payload_hex"]), 2)
            assert status == 0 and seq == reqs[sr["corr"]]["decoded"]["seq"]   # $req.seq
            checked += 1
    assert checked > 100
    assert not any(e["kind"] == "component" and e["comp"] == "brake_ctrl" and e["state"] == "spawned"
                   for e in evs)


def test_fault_injection_delay_is_caught(wire):
    evs = _story(wire, "fault_injection")
    faults = [e for e in evs if e["kind"] == "fault"]
    assert len(faults) == 1
    f = faults[0]
    assert (f["fault_kind"], f["msg_id"], f["value"]) == ("delay_us", "BRAKE_REQ", 7000)
    assert f["t_ns"] >= 2_000_000_000
    late = [e for e in evs if e["kind"] == "violation"]
    assert [v["rule"] for v in late] == ["timing.reply_within"] and late[0]["corr"] == f["corr"]
    rep = next(e for e in evs if e["kind"] == "reply" and e["corr"] == f["corr"])
    assert 9_000_000 < rep["latency_ns"] < 11_500_000           # 7 ms delay + 2.2 ms brake work


# ------------------------------------------------------------------------------- faults


def _fault_run(wire: Wire, fault_line: str, duration_ms: int = 600) -> list[dict]:
    return _run(wire, kst(duration_ms=duration_ms, extra=fault_line))


def test_drop_fault_fails_the_send_with_etimedout(wire):
    evs = _fault_run(wire, "fault 200 drop trace_demo/brake_ctrl BRAKE_REQ - 1")
    fault = next(e for e in evs if e["kind"] == "fault")
    rep = next(e for e in evs if e["kind"] == "reply" and e["corr"] == fault["corr"])
    assert rep["status"] == -260 and rep["latency_ns"] == 5_000_000
    v = next(e for e in evs if e["kind"] == "violation" and e["rule"] == "transport.error")
    assert v["observed"] == "ETIMEDOUT (errno 260)" and v["corr"] == fault["corr"]


def test_corrupt_fault_overwrites_the_field(wire):
    evs = _fault_run(wire, "fault 200 corrupt trace_demo/brake_ctrl BRAKE_REQ 42.5 2 decel_mps2")
    faults = [e for e in evs if e["kind"] == "fault"]
    assert len(faults) == 2 and all(f["field"] == "decel_mps2" and f["value"] == 42.5 for f in faults)
    bad = [e for e in evs if e["kind"] == "violation" and e["rule"] == "field.range"]
    assert len(bad) == 2 and bad[0]["observed"] == "42.5"


def test_duplicate_fault_sends_twice_and_breaks_monotonic_seq(wire):
    evs = _fault_run(wire, "fault 200 duplicate trace_demo/brake_ctrl BRAKE_REQ - 1")
    fault = next(e for e in evs if e["kind"] == "fault")
    first = next(e for e in evs if e["kind"] == "msg" and e["corr"] == fault["corr"])
    copies = [e for e in evs if e["kind"] == "msg" and e["payload_hex"] == first["payload_hex"]]
    assert len(copies) == 2
    assert _violations(evs)["field.monotonic"] == 1


def test_count_zero_faults_every_matching_message(wire):
    evs = _fault_run(wire, "fault 300 delay_us trace_demo/fusion * 100 0", duration_ms=500)
    faults = [e for e in evs if e["kind"] == "fault"]
    frames = [e for e in evs if e["kind"] == "msg" and e["msg_id"] == "RADAR_FRAME"
              and e["t_ns"] >= 300_000_000]
    assert len(faults) == len(frames) >= 8


def test_unobserved_components_are_not_faulted_or_recorded(wire):
    body = ("launch brake_ctrl 20 1 /tmp/trace/brake_ctrl\nlaunch fusion - 1 /tmp/trace/fusion\n"
            "launch radar - 0 /tmp/trace/radar\nfault 0 delay_us trace_demo/fusion * 100 0")
    evs = _run(wire, kst(body=body))
    assert not any(e["kind"] in ("fault", "pulse") for e in evs)
    assert not any(e["kind"] == "msg" and e["msg_id"] == "RADAR_FRAME" for e in evs)
    assert any(e["kind"] == "msg" and e["msg_id"] == "BRAKE_REQ" for e in evs)


# ------------------------------------------------------------------------------- replay


def test_sends_are_replayed_by_the_agent(wire):
    payload = struct.pack("<HHIfI", 0x2001, 0, 7, 3.25, 5000).hex()
    body = (f"launch brake_ctrl 20 1 /tmp/trace/brake_ctrl\nsend 100000 trace_demo/brake_ctrl "
            f"{struct.pack('<HH', 0x2000, 1).hex()}\nsend 150000 trace_demo/brake_ctrl {payload}\n"
            f"send 1000 trace_demo/brake_ctrl {payload}")
    evs = _run(wire, kst(body=body))
    sent = [e for e in evs if e["kind"] == "msg"]
    assert [e["msg_id"] for e in sent] == ["BRAKE_INIT", "BRAKE_REQ"]
    assert all(e["src"]["comp"] == "trace-replay" for e in sent)
    assert sent[1]["decoded"] == {"seq": 7, "decel_mps2": 3.25, "deadline_us": 5000}
    assert sent[0]["t_ns"] == 100_000_000 and sent[1]["t_ns"] == 150_000_000
    assert any(e["kind"] == "log" and "not attached" in e["text"] for e in evs)   # the 1 ms send
    replies = [e for e in evs if e["kind"] == "reply"]
    assert [r["decoded"]["status"] for r in replies] == [0, 0]


# --------------------------------------------------------------------------- determinism


def _strip(evs: list[dict]) -> list[dict]:
    return [{k: v for k, v in e.items() if k != "run_id"} for e in evs]


def test_runs_are_deterministic_per_scenario_name(sim):
    def once(run_id: str, name: str = "same") -> list[dict]:
        w = Wire(sim.port)
        try:
            return _run(w, kst(name=name, fusion_args="-p 10",
                               extra="launch cpu_hog 30 0 /tmp/trace/cpu_hog -p 30 -b 8 -i 100"),
                        run_id=run_id)
        finally:
            w.close()
    a, b, c = once("r1"), once("r2"), once("r3", name="other")
    assert _strip(a) == _strip(b)
    assert _strip(a) != _strip(c)


# ------------------------------------------------------------------------------- parsers


def test_kct_parser_matches_the_engine_value_model():
    contracts = parse_kct(KCT)
    svc = contracts.service("trace_demo/brake_ctrl")
    req = svc.messages["BRAKE_REQ"]
    assert (req.type, req.size_min, req.reply, req.within_us, req.min_prio) == (0x2001, 16, "BRAKE_ACK", 5000, 15)
    rng = req.field_named("decel_mps2").range
    assert rng == (0, 9.81) and isinstance(rng[0], int) and isinstance(rng[1], float)
    assert svc.transitions == [("idle", "BRAKE_INIT", "armed"), ("armed", "BRAKE_REQ", "armed")]
    status, data, rid = svc.build_stub_reply(struct.pack("<HHIfI", 0x2001, 0, 99, 1.0, 0))
    assert (status, rid, data) == (1, "BRAKE_ACK", struct.pack("<HHI", 0x2081, 0, 99))


@pytest.mark.parametrize("text, error", [          # the engine's own texts (test_sim_kct_parity)
    ("", "line 1: empty input; expected 'kct 1' header"),
    ("kct 1\nservice a b\n", "line 2: service 'a' (opened on line 2) is missing 'end'"),
    ("kct 1\nservice a b\nmsg X type 0x10000 size 2 2\nend\n",
     "line 3: msg X: type 0x10000 does not fit in 16 bits"),
    ("kct 1\nservice a b\nmsg X type 0x10 size 2 2\nfield X v u32 0\nend\n",
     "line 4: field X.v (u32 at offset 0) extends past the maximum size of X (2 bytes)"),
    ("kct 1\nservice a b\nmsg X type 0x10 size 2 2 reply Y\nend\n",
     "line 3: msg X: reply 'Y' is not declared in service a"),
    ("kct 1\r\nservice a b\r\nmsg X type 0x10 size 2 2\r\nrmsg Y type 0x10 size 2 2\r\nend\r\n",
     "line 4: rmsg Y: type 0x0010 is already used by X (line 3)"),
])
def test_kct_parser_rejects_bad_text(text, error):
    with pytest.raises(KctError) as exc:
        parse_kct(text)
    assert str(exc.value) == error


def test_kst_parser_reads_every_directive():
    sc = parse_kst("kst 1\nname demo\nduration_ms 1500\ntrace on\n"
                   "launch fusion - 0 /tmp/trace/fusion -p 10 --clamp-bug\nstub trace_demo/brake_ctrl\n"
                   "fault 2000 corrupt trace_demo/brake_ctrl BRAKE_REQ 12.5 0 decel_mps2\n"
                   "mark 10 hello world\nsend 500 trace_demo/brake_ctrl 0120\n"
                   "expect max_latency_us BRAKE_REQ 5000\nend\n")
    assert (sc.name, sc.duration_ms, sc.trace) == ("demo", 1500, True)
    assert sc.launches[0].args == ["-p", "10", "--clamp-bug"] and sc.launches[0].observe is False
    f = sc.faults[0]
    assert (f.kind, f.message, f.value, f.count, f.field) == ("corrupt", "BRAKE_REQ", 12.5, 0, "decel_mps2")
    assert sc.marks[0].label == "hello world" and sc.sends[0].payload == b"\x01\x20"
    assert sc.expects[0].kind == "max_latency_us"
    with pytest.raises(KstError, match="line 2: unknown fault kind"):
        parse_kst("kst 1\nfault 1 explode s * - 1\nend\n")


# --------------------------------------------------------------------------------- model


def test_demo_flags_and_world_profile():
    assert parse_flags(["-p", "10", "--clamp-bug", "-b8"]) == ({"p": "10", "b": "8"}, {"clamp-bug"})
    r0, v0 = world(0.0)
    r1, v1 = world(1.0)
    assert r0 == pytest.approx(40.0) and r1 == pytest.approx(2.8) and v1 < v0
    demand = [world(u)[1] ** 2 / (2 * (world(u)[0] - 1.0)) for u in (0.0, 0.5, 1.0)]
    assert demand == sorted(demand) and demand[0] == pytest.approx(1.2) and demand[-1] == pytest.approx(12.4)


def test_engine_number_formatting():
    assert fmt_dur(7_210_000) == "7.21 ms" and fmt_dur(9_500) == "9.50 us"
    f32 = struct.unpack("<f", struct.pack("<f", 10.272356))[0]
    assert format_value(f32, "f32") == "10.272356"
    assert format_value(9.81, "f32") == "9.81" and format_value(1e300, "f64") == "1e+300"
    assert format_value(float("nan"), "f32") == "NaN" and format_value(2 ** 64 - 1, "u64") == str(2 ** 64 - 1)

