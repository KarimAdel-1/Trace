"""Kernel trace reader and the analysis that names the thread behind a late reply. The traces here
are built event by event in the documented .kev layout, so no QNX target is needed."""

from __future__ import annotations

import struct

import pytest

from test_server import call, server  # noqa: F401  (fixture)
from trace_qnx import kev, why

CLIENT, SERVER, HOG, AGENT = (20, 2), (21, 1), (22, 1), (9, 7)
RUN, READY, RECEIVE, REPLY = 1, 2, 5, 6
BASE = (5 << 32) + 1_000_000            # trace clock at run time 0


class Kev:
    """Writes wide-mode events the way tracelogger does."""

    def __init__(self, cpus: int = 1, cps: int = 1_000_000_000) -> None:
        self.ev: list[bytes] = []
        self.cpus, self.cps = cpus, cps
        self.time(BASE)

    def _put(self, t: int, head: int, words: list[int], cpu: int = 0) -> None:
        words = words + [0] * (len(words) % 2)
        pairs = [words[i:i + 2] for i in range(0, len(words), 2)]
        for i, (a, b) in enumerate(pairs):
            shape = 0 if len(pairs) == 1 else 1 if i == 0 else 3 if i == len(pairs) - 1 else 2
            self.ev.append(struct.pack("<4I", shape << 30 | cpu << 24 | head, t & 0xFFFFFFFF, a, b))

    def time(self, t: int, cpu: int = 0) -> None:
        self._put(t, 1 << 10 | 1, [t >> 32, t & 0xFFFFFFFF], cpu)

    def state(self, us: float, who: tuple[int, int], state: int, prio: int, cpu: int = 0) -> None:
        self._put(BASE + int(us * 1000), 4 << 10 | state, [who[0], who[1], prio, 2], cpu)

    def send(self, us: float, to: int, cpu: int = 0) -> None:
        self._put(BASE + int(us * 1000), 7 << 10 | 0, [0x10001, to], cpu)

    def _text(self, text: str) -> list[int]:
        raw = text.encode() + b"\0" * (4 - len(text.encode()) % 4)
        return list(struct.unpack(f"<{len(raw) // 4}I", raw))

    def process(self, pid: int, path: str) -> None:
        self._put(BASE, 4 << 10 | 3 << 6, [0, pid] + self._text(path))

    def thread(self, who: tuple[int, int], name: str) -> None:
        self._put(BASE, 4 << 10 | 5 << 6, [*who] + self._text(name))

    def user(self, us: float, text: str) -> None:
        self._put(BASE + int(us * 1000), 6 << 10 | 903, self._text(text))

    def bytes(self, encoding: str = "16 byte events") -> bytes:
        head = (f"TRACE_HEADER_BEGIN::TRACE_LITTLE_ENDIAN::TRUETRACE_ENCODING::{encoding}"
                f"TRACE_CYCLES_PER_SEC::{self.cps}TRACE_CPU_NUM::{self.cpus}TRACE_SYSPAGE_LEN::8TRACE_HEADER_END::")
        return head.encode() + b"S" * 8 + b"".join(self.ev)


def events(latency_us: float, *, sent_us: float = 1000, prio: int = 10) -> list[dict]:
    ns = lambda us: int(us * 1000)  # noqa: E731
    out = [{"seq": i + 1, "t_ns": 0, "kind": "component", "comp": c, "pid": p, "state": "spawned"}
           for i, (c, p) in enumerate((("fusion", 20), ("brake_ctrl", 21), ("cpu_hog", 22)))]
    svc = "trace_demo/brake_ctrl"
    out += [
        {"seq": 4, "t_ns": ns(sent_us), "kind": "msg", "service": svc, "msg_id": "BRAKE_REQ", "corr": 7,
         "src": {"comp": "fusion", "pid": 20, "tid": 2, "prio": prio}, "dst": {"comp": "brake_ctrl", "pid": 21}},
        {"seq": 5, "t_ns": ns(sent_us + latency_us), "kind": "reply", "service": svc, "msg_id": "BRAKE_ACK", "corr": 7,
         "latency_ns": ns(latency_us)},
        {"seq": 6, "t_ns": ns(sent_us + latency_us), "kind": "violation", "rule": "timing.reply_within", "severity": "error",
         "service": svc, "msg_id": "BRAKE_REQ", "expected": "<= 5.00 ms", "observed": "late", "message": "late",
         "evidence": [4, 5]},
    ]
    return out


def trace(hog: tuple[int, int] = HOG, hog_prio: int = 30, lose_us: float = 8000) -> Kev:
    """fusion sends at 1000 µs, brake_ctrl needs 2000 µs, and ``hog`` takes the CPU in between."""
    k = Kev()
    for pid, path in ((1, "/proc/boot/procnto-smp-instr"), (7, "proc/boot/io-sock"), (9, "proc/boot/trace-agent"),
                      (20, "tmp/trace/fusion"), (21, "tmp/trace/brake_ctrl"), (22, "tmp/trace/cpu_hog")):
        k.process(pid, path)
    k.thread((7, 4), "pf purge")
    k.state(0, CLIENT, RUN, 10)
    k.state(0, SERVER, RECEIVE, 20)
    k.state(1000, CLIENT, REPLY, 10)
    k.state(1000, SERVER, RUN, 10)                    # inherited from the client
    k.state(1500, SERVER, READY, 10)
    k.state(1500, hog, RUN, hog_prio)
    k.state(1500 + lose_us, hog, 12, hog_prio)
    k.state(1500 + lose_us, SERVER, RUN, 10)
    end = 3000 + lose_us
    k.state(end, SERVER, RECEIVE, 20)
    k.state(end, CLIENT, READY, 10)
    k.state(end, CLIENT, RUN, 10)
    k.user(end + 40, "trace violation seq=6 timing.reply_within BRAKE_REQ: late")
    k.state(end + 2000, CLIENT, 12, 10)
    return k


# ------------------------------------------------------------------------------ the reader

def test_reader_decodes_states_names_and_markers():
    t = kev.parse(trace().bytes())
    assert t.processes[22] == "tmp/trace/cpu_hog" and t.process(22) == "cpu_hog" and t.process(99) == "pid 99"
    assert t.threads[(7, 4)] == "pf purge"
    assert t.states[0] == (BASE, 0, *CLIENT, RUN, 10)
    assert t.user[0][1:] == (903, "trace violation seq=6 timing.reply_within BRAKE_REQ: late")
    assert not t.dropped


def test_reader_follows_the_clock_over_its_32_bit_wrap():
    k = Kev()
    near = (6 << 32) - 1000
    k.time(near)
    k._put(near + 500, 4 << 10 | RUN, [1, 1, 10, 2])
    k._put(near + 1500, 4 << 10 | READY, [1, 1, 10, 2])     # the low half has wrapped
    a, b = kev.parse(k.bytes()).states
    assert b[0] - a[0] == 1000


def test_reader_scales_by_the_clock_rate_and_merges_cpus():
    k = Kev(cpus=2, cps=2_000_000_000)
    k.time(BASE, cpu=1)
    k.state(10, (1, 1), RUN, 10)
    k.state(5, (2, 1), RUN, 10, cpu=1)
    t = kev.parse(k.bytes())
    assert [s[2] for s in t.states] == [2, 1] and t.states[1][0] - t.states[0][0] == 2500


@pytest.mark.parametrize("data", [b"", b"not a trace", Kev().bytes("8 byte events"), b"TRACE_HEADER_BEGIN::TRACE_HEADER_END::"])
def test_reader_refuses_other_files(data):
    with pytest.raises(kev.KevError):
        kev.parse(data)


def test_reader_survives_a_cut_file():
    data = trace().bytes()
    assert kev.parse(data[:-7]).states


# ------------------------------------------------------------------------------ the analysis

def test_names_the_thread_that_took_the_cpu():
    r = why.analyze(kev.parse(trace().bytes()), events(10_000), 6)
    assert r["verdict"] == "preempted"
    c = r["culprits"][0]
    assert (c["process"], c["priority"], c["us"], c["kept_waiting"], c["kept_waiting_priority"]) == \
        ("cpu_hog", 30, 8000.0, "brake_ctrl", 10)
    assert r["kernel_us"] == 10_000 and r["server_ran_us"] == 2000 and r["ready_us"] == 8000
    assert r["deadline_us"] == 5000
    assert "inherits the priority of fusion" in r["sentence"]
    assert r["needs_priority"] == {"component": "fusion", "above": 30, "process": "cpu_hog"}
    assert [t["process"] for t in r["lanes"]["threads"]] == ["fusion", "brake_ctrl", "cpu_hog"]


def test_names_a_system_thread_the_scenario_never_launched():
    r = why.analyze(kev.parse(trace((7, 4), 21).bytes()), events(10_000), 6)
    assert r["sentence"].startswith("io-sock's pf purge thread had the CPU at priority 21 for 8.00 ms")
    assert r["culprits"][0]["system"]


def test_traces_own_load_is_reported_as_its_own():
    r = why.analyze(kev.parse(trace(AGENT, 50).bytes()), events(10_000), 6)
    assert r["own_us"] == 8000 and "That is Trace itself" in r["sentence"]
    assert r["needs_priority"] is None


def test_slow_work_is_not_blamed_on_scheduling():
    k = Kev()
    k.state(0, CLIENT, RUN, 10)
    k.state(0, SERVER, RECEIVE, 20)
    k.state(1000, CLIENT, REPLY, 10)
    k.state(1000, SERVER, RUN, 10)
    k.state(9000, SERVER, RECEIVE, 20)
    k.state(9000, CLIENT, RUN, 10)
    k.user(9010, "trace violation seq=6 x")
    r = why.analyze(kev.parse(k.bytes()), events(8000), 6)
    assert r["verdict"] == "slow" and r["culprits"] == []
    assert "a priority change will not help" in r["sentence"]


def test_a_server_that_sleeps_is_neither_slow_nor_preempted():
    k = Kev()
    k.state(0, CLIENT, RUN, 10)
    k.state(0, SERVER, RECEIVE, 20)
    k.state(1000, CLIENT, REPLY, 10)
    k.state(1000, SERVER, RUN, 10)
    k.state(1500, SERVER, 12, 10)                     # nanosleep
    k.state(8500, SERVER, RUN, 10)
    k.state(9000, SERVER, RECEIVE, 20)
    k.state(9000, CLIENT, RUN, 10)
    k.user(9010, "trace violation seq=6 x")
    r = why.analyze(kev.parse(k.bytes()), events(8000), 6)
    assert r["verdict"] == "blocked"
    assert r["waits"] == [{"state": "nanosleep", "process": None, "us": 7000.0, "count": 1, "what": "in a sleep"}]
    assert "brake_ctrl waited 7.00 ms in a sleep." in r["sentence"]


def test_names_the_server_that_a_blocked_server_waited_for():
    k = Kev()
    k.process(7, "proc/boot/io-sock")
    k.state(0, CLIENT, RUN, 10)
    k.state(0, SERVER, RECEIVE, 20)
    k.send(999, 21)
    k.state(1000, CLIENT, REPLY, 10)
    k.state(1000, SERVER, RUN, 10)
    k.state(1100, (21, 2), 12, 10)                    # another thread of the server, asleep throughout
    k.send(1499, 7)
    k.state(1500, SERVER, REPLY, 10)
    k.state(1500, HOG, RUN, 5)                        # lower priority, so it took nothing
    k.state(8500, SERVER, RUN, 10)
    k.state(9000, SERVER, RECEIVE, 20)
    k.state(9000, CLIENT, RUN, 10)
    k.user(9010, "trace violation seq=6 x")
    t = kev.parse(k.bytes())
    assert set(t.sent_to) == {CLIENT, SERVER}
    r = why.analyze(t, events(8000), 6)
    assert r["verdict"] == "blocked"
    assert [(w["process"], w["us"]) for w in r["waits"]] == [("io-sock", 7000.0)]
    assert "brake_ctrl waited 7.00 ms for a reply from io-sock." in r["sentence"]
    lane = next(x for x in r["lanes"]["threads"] if x["role"] == "server")
    assert [s["what"] for s in lane["segments"] if s["state"] == "blocked"] == ["for a reply from io-sock"]


def test_an_interrupted_send_is_not_paired_with_a_later_block():
    k = Kev()
    k.state(0, SERVER, RUN, 10)
    k.send(10, 7)
    k.state(11, HOG, RUN, 30)
    k.state(12, HOG, REPLY, 30)
    assert kev.parse(k.bytes()).sent_to == {}


@pytest.mark.parametrize("change, message", [
    (lambda ev: ev.append({"seq": 7, "t_ns": 0, "kind": "fault", "fault_kind": "delay_us", "corr": 7,
                           "service": "trace_demo/brake_ctrl"}), "on purpose"),
    (lambda ev: ev[5].update(rule="prio.min"), "prio.min"),
    (lambda ev: ev[5].update(evidence=[]), "does not cite"),
    (lambda ev: ev[4].update(latency_ns=99_000_000), "not in the kernel trace"),
    (lambda ev: ev[3]["src"].update(tid=44), "not in the kernel trace"),
    (lambda ev: ev[5].update(seq=66), "not a violation"),
])
def test_says_why_it_cannot_answer(change, message):
    ev = events(10_000)
    change(ev)
    with pytest.raises(why.WhyError, match=message):
        why.analyze(kev.parse(trace().bytes()), ev, 6)


# ------------------------------------------------------------------------------ in a workspace

@pytest.fixture
def traced_run(example_ws):
    rid = "priority_inversion-x-0001"
    ws = example_ws
    ws.store.create_run(rid, "priority_inversion", "127.0.0.1:7878", False, "scenario: x\n")
    for e in events(10_000):
        ws.store.add_event(rid, e)
    ws.store.finish_run(rid, {"passed": False, "expectations": []})
    import os
    os.makedirs(os.path.dirname(ws.trace_path(rid)), exist_ok=True)
    with open(ws.trace_path(rid), "wb") as fh:
        fh.write(trace().bytes())
    return rid


def test_cli_api_and_report(traced_run, server, capsys):  # noqa: F811
    from test_cli import run_cli
    ws = server.test_ws
    code, out, err = run_cli(capsys, "why", traced_run, "-w", str(ws.root))
    assert code == 0, err
    assert "cpu_hog had the CPU at priority 30" in out and "above priority 30" in out
    r = call(server, "GET", f"/api/runs/{traced_run}/why/6")
    assert r.status == 200 and r.json["culprits"][0]["process"] == "cpu_hog"
    assert call(server, "GET", f"/api/runs/{traced_run}/why").json[0]["count"] == 1
    assert call(server, "GET", f"/api/runs/{traced_run}/why/5").status == 404
    page = call(server, "GET", f"/api/runs/{traced_run}/report").text
    assert "Why it was late" in page and "cpu_hog had the CPU" in page


def test_without_a_kernel_trace_the_answer_is_a_reason(example_ws, monkeypatch):
    from trace_qnx import runner
    monkeypatch.setenv("TRACE_SIM_SPEED", "200")
    rid = runner.execute_run(example_ws, "priority_inversion", "sim")
    run, ev = example_ws.store.get_run(rid), example_ws.store.get_events(rid)
    with pytest.raises(why.WhyError, match="simulated"):
        why.explain(example_ws, run, ev, why.late_replies(ev)[0]["seq"])
    assert why.examples(example_ws, run, ev) == []


def test_ai_gets_the_measured_schedule(traced_run, example_ws):
    from trace_qnx.ai.explain import _kernel_schedule
    run, ev = example_ws.store.get_run(traced_run), example_ws.store.get_events(traced_run)
    s = _kernel_schedule(run, ev, 6, example_ws)
    assert s["culprits"][0]["process"] == "cpu_hog" and "lanes" not in s
    assert _kernel_schedule(run, ev, 5, example_ws) is None
