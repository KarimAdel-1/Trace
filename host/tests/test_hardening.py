"""Adversarial tests: hostile YAML, misbehaving agents, hostile HTTP callers, CLI mistakes."""

from __future__ import annotations

import json
import socket
import threading
import time

import pytest

from conftest import make_events
from trace_qnx.contracts import compile_yaml
from trace_qnx.events import MalformedEvent, normalize_event
from trace_qnx.report import render_html
from trace_qnx.runner import RunError, execute_run
from trace_qnx.scenario import compile_scenario
from trace_qnx.verdict import evaluate

from test_server import call, server, sse, start_run, wait_finished  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def fast_sim(monkeypatch):
    monkeypatch.setenv("TRACE_SIM_SPEED", "50")


# ------------------------------------------------------------------------------- YAML


def test_alias_bomb_is_rejected_quickly():
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for i in range(1, 9):                                # 10^9 values once expanded
        lines.append(f"a{i}: &a{i} [" + ", ".join([f"*a{i - 1}"] * 10) + "]")
    lines.append("contract: x")
    text = "\n".join(lines)
    t0 = time.monotonic()
    result = compile_yaml(text)
    scen = compile_scenario(text.replace("contract: x", "scenario: x"))
    assert time.monotonic() - t0 < 10
    assert not result.ok and "too large" in result.diagnostics[0].message
    assert not scen.ok


def test_deeply_nested_yaml_is_a_diagnostic_not_a_crash():
    deep = "contract: " + "[" * 3000 + "]" * 3000
    result = compile_yaml(deep)
    assert not result.ok and "nested too deeply" in result.diagnostics[0].message
    assert not compile_scenario(deep.replace("contract", "scenario")).ok


def test_crlf_and_bom_contract_compiles_like_lf(example_ws):
    path = example_ws.root / "contracts" / "brake_ctrl.yaml"
    text = path.read_text(encoding="utf-8")
    lf, crlf = compile_yaml(text), compile_yaml("﻿" + text.replace("\n", "\r\n"))
    assert lf.ok and crlf.ok and lf.kct == crlf.kct


def test_yaml_tags_cannot_construct_python_objects():
    result = compile_yaml("contract: !!python/object/apply:os.system ['echo pwned']\n")
    assert not result.ok


# ---------------------------------------------------------------------------- events


def test_well_formed_events_are_unchanged():
    for ev in make_events():
        assert normalize_event(ev) is ev


def test_sim_events_are_well_formed(example_ws):
    run_id = execute_run(example_ws, "priority_inversion", "sim")
    for ev in example_ws.store.get_events(run_id):
        assert "malformed" not in ev, ev


def test_malformed_fields_are_neutralised_and_listed():
    ev = normalize_event({"seq": 3, "kind": "violation", "t_ns": "soon", "evidence": [1, "x", [2]],
                          "src": [1, 2], "dst": {"comp": 7, "pid": "p"}, "decoded": "nope",
                          "message": {"a": 1}, "size": 16.0})
    assert ev["t_ns"] is None and ev["evidence"] == [1] and ev["src"] is None
    assert ev["dst"] == {"comp": "7", "pid": None} and ev["decoded"] is None
    assert ev["message"] == "{'a': 1}" and ev["size"] == 16
    assert ev["malformed"] == sorted(["t_ns", "evidence", "src", "dst.comp", "dst.pid", "decoded", "message"])
    for bad in ({"kind": "msg"}, {"seq": "1"}, {"seq": True}, [1]):
        with pytest.raises(MalformedEvent):
            normalize_event(bad)


def test_report_and_verdict_survive_garbage_events():
    import random
    rnd = random.Random(7)
    values = [None, "x", "<script>alert(1)</script>", 5, -1, 1.5, [1, "a"], {"a": 1}, True, [[1]]]
    keys = ["kind", "t_ns", "service", "msg_id", "type", "size", "src", "dst", "payload_hex", "decoded",
            "corr", "latency_ns", "status", "rule", "severity", "evidence", "field", "expected",
            "observed", "message", "label", "state", "comp", "stats", "reason", "target", "contracts",
            "pulse_id", "code", "value", "interval_ns", "level", "text", "nbytes"]
    kinds = ["msg", "reply", "pulse", "violation", "run_start", "run_end", "component", "fault", "mark",
             "trace", "log", "stub_reply", "weird", None, 5]
    model = {"expect": [{"kind": "max_latency_us", "message": "x", "value": 5},
                        {"kind": "no_violation", "rule": "*", "message": "*"}]}
    run = {"run_id": "r1", "scenario": "s", "target": "sim", "started_at": "x", "simulated": True}
    for _ in range(800):
        evs = []
        for seq in range(1, 8):
            raw = {"seq": seq, "kind": rnd.choice(kinds)}
            for k in rnd.sample(keys, 8):
                raw[k] = rnd.choice(values)
            evs.append(normalize_event(raw))
        html = render_html(run, evs, evaluate(model, evs), [])
        assert "<script>alert" not in html


def test_report_escapes_target_controlled_strings():
    evs = make_events()
    evil = "<img src=x onerror=alert(1)>"
    evs.append({"seq": 999, "t_ns": 1, "kind": "violation", "rule": evil, "severity": evil, "service": evil,
                "msg_id": evil, "field": evil, "expected": evil, "observed": evil, "message": evil,
                "evidence": [1]})
    evs.append({"seq": 1000, "t_ns": 2, "kind": "mark", "label": evil})
    run = {"run_id": "r1", "scenario": evil, "target": evil, "started_at": evil, "simulated": False,
           "target_info": {"agent": evil, "hostname": evil}}
    html = render_html(run, evs, {"passed": False, "summary": evil, "error": evil,
                                  "expectations": [{"text": evil, "passed": False, "detail": evil,
                                                    "evidence": [1]}]}, [])
    assert evil not in html and "&lt;img src=x onerror=alert(1)&gt;" in html


# ------------------------------------------------------------------ misbehaving agents


class ScriptedAgent:
    """Acks HELLO/LOAD/SCENARIO/RUN like trace-agent, then sends ``lines`` (bytes) after RUN."""

    def __init__(self, lines: list[bytes], *, hang: bool = False, flood: bool = False) -> None:
        self.lines, self.hang, self.flood = lines, hang, flood
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(2)
        self.port = self.sock.getsockname()[1]
        self.done = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    @property
    def target(self) -> str:
        return f"127.0.0.1:{self.port}"

    def _serve(self) -> None:
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        buf = bytearray()

        def line() -> str | None:
            while b"\n" not in buf:
                data = conn.recv(65536)
                if not data:
                    return None
                buf.extend(data)
            i = buf.index(b"\n")
            text = buf[:i].decode()
            del buf[: i + 1]
            return text

        def send(obj) -> None:
            conn.sendall((json.dumps(obj) + "\n").encode())

        try:
            while True:
                cmd = line()
                if cmd is None:
                    return
                name, _, arg = cmd.partition(" ")
                if name in ("LOAD", "SCENARIO"):
                    while len(buf) < int(arg):
                        buf.extend(conn.recv(65536))
                    del buf[: int(arg)]
                if name == "HELLO":
                    send({"kind": "ack", "cmd": "HELLO", "ok": True,
                          "info": {"agent": "trace-agent", "os": "QNX"}})
                elif name == "RUN":
                    send({"kind": "ack", "cmd": "RUN", "ok": True})
                    for raw in self.lines:
                        conn.sendall(raw)
                    if self.flood:                      # never stops talking, never ends the run
                        seq = 100
                        while not self.done.is_set():
                            seq += 1
                            send({"seq": seq, "t_ns": seq, "kind": "log", "level": "info", "text": "x"})
                            time.sleep(0.001)
                        return
                    if self.hang:
                        self.done.wait(30)
                    return                              # disconnect
                else:
                    send({"kind": "ack", "cmd": name, "ok": True})
        except OSError:
            pass
        finally:
            conn.close()

    def close(self) -> None:
        self.done.set()
        self.sock.close()


def _j(obj) -> bytes:
    return (json.dumps(obj) + "\n").encode()


START = {"seq": 1, "t_ns": 0, "kind": "run_start", "run_id": "x", "scenario": "nominal", "contracts": []}
END = {"kind": "run_end", "reason": "duration", "stats": {}}


def test_event_without_seq_is_dropped_and_fails_the_verdict(example_ws):
    agent = ScriptedAgent([_j(START), _j({"kind": "violation", "rule": "size"}),
                           _j({"seq": 2, "t_ns": 5, "kind": "msg", "evidence": "oops", "src": 3}),
                           _j({**END, "seq": 3})])
    try:
        run_id = execute_run(example_ws, "nominal", agent.target)
    finally:
        agent.close()
    run = example_ws.store.get_run(run_id)
    assert run["finished_at"] and run["verdict"]["passed"] is False
    assert run["verdict"]["dropped_events"] == 1
    assert any("well-formed" in e["text"] and not e["passed"] for e in run["verdict"]["expectations"])
    stored = example_ws.store.get_events(run_id)
    assert [e["seq"] for e in stored] == [1, 2, 3] and stored[1]["malformed"] == ["evidence", "src"]


@pytest.mark.parametrize("tail", [b"this is not json\n", b'{"seq": 2, "kind": "msg", "run_id"', b""])
def test_garbage_or_disconnect_mid_run_marks_the_run_as_error(example_ws, tail):
    agent = ScriptedAgent([_j(START), tail])
    try:
        with pytest.raises(RunError):
            execute_run(example_ws, "nominal", agent.target)
    finally:
        agent.close()
    run = example_ws.store.list_runs()[0]
    full = example_ws.store.get_run(run["run_id"])
    assert full["finished_at"] and full["verdict"]["passed"] is False and full["verdict"]["error"]
    assert len(example_ws.store.get_events(run["run_id"])) == 1


def test_agent_that_never_ends_the_run_hits_the_deadline(example_ws, monkeypatch):
    import trace_qnx.runner as runner
    monkeypatch.setattr(runner, "STOP_GRACE_S", 0.2)
    monkeypatch.setattr(runner, "ABORT_GRACE_S", 0.5)
    agent = ScriptedAgent([_j(START)], flood=True)
    t0 = time.monotonic()
    try:
        with pytest.raises(RunError, match="run_end|timed out"):
            execute_run(example_ws, "nominal", agent.target)
    finally:
        agent.close()
    assert time.monotonic() - t0 < 15
    run = example_ws.store.get_run(example_ws.store.list_runs()[0]["run_id"])
    assert run["finished_at"] and run["verdict"]["passed"] is False


# ------------------------------------------------------------------------- HTTP server


def test_cross_origin_state_changes_are_refused(server):  # noqa: F811
    evil = {"Origin": "http://evil.example"}
    r = call(server, "POST", "/api/runs", {"scenario": "nominal", "target": "sim"}, headers=evil)
    assert r.status == 403 and "cross-origin" in r.json["error"]
    assert call(server, "POST", "/api/runs/x-1/stop", raw=b"", headers=evil).status == 403
    assert call(server, "PUT", "/api/contracts/x", {"yaml": "contract: x"}, headers=evil).status == 403
    assert server.runs.active_ids() == []
    # Reads stay possible (the browser blocks the response without CORS), same origin works.
    assert call(server, "GET", "/api/status", headers=evil).status == 200
    port = server.server_address[1]
    same = {"Origin": f"http://localhost:{port}", "Host": f"localhost:{port}"}
    assert call(server, "POST", "/api/contracts/compile", {"yaml": "contract: x"}, headers=same).status == 200
    dev = {"Origin": "http://localhost:5173"}
    assert call(server, "POST", "/api/contracts/compile", {"yaml": "contract: x"}, headers=dev).status == 200


@pytest.mark.parametrize("path", [
    "/api/contracts/..", "/api/contracts/..%2f..%2fsecret", "/api/contracts/%2e%2e",
    "/api/scenarios/..%2fcontracts%2fbrake_ctrl", "/api/scenarios/..%5c..%5csecret",
    "/api/runs/..%2f..%2ftrace.db", "/api/runs/..", "/api/runs/..%5ctrace/trace",
    "/api/runs/..%2f..%2f/report", "/api/runs/x%00y/trace",
])
def test_path_parameters_cannot_traverse(server, path):  # noqa: F811
    (server.test_ws.root / "secret.yaml").write_text("TOP-SECRET", encoding="utf-8")
    r = call(server, "GET", path)
    assert r.status in (400, 404) and b"TOP-SECRET" not in r.body and b"SQLite" not in r.body


def test_put_contract_and_regression_names_cannot_escape(server):  # noqa: F811
    for cid in ("..", "..%2f..%2fevil", "a.b", "A", "x" * 64):
        r = call(server, "PUT", f"/api/contracts/{cid}", {"yaml": "contract: x\n"})
        assert r.status in (400, 404), cid
    run_id = start_run(server, "clamp_bug")
    wait_finished(server, run_id)
    for name in ("../evil", "..\\evil", "a/b", "C:evil", "x" * 64, ""):
        r = call(server, "POST", f"/api/runs/{run_id}/regression", {"name": name})
        assert r.status in (400, 413), name
    assert not list(server.test_ws.root.parent.glob("evil*"))


def test_run_events_can_be_paged(server):  # noqa: F811
    run_id = start_run(server, "clamp_bug")
    full = wait_finished(server, run_id)
    total = len(full["events"])
    assert "next_since" not in full
    seen, since = [], 0
    while True:
        page = call(server, "GET", f"/api/runs/{run_id}?since={since}&limit=50").json
        seen += page["events"]
        if page["next_since"] is None:
            break
        since = page["next_since"]
    assert [e["seq"] for e in seen] == [e["seq"] for e in full["events"]] and len(seen) == total
    assert page["verdict"] == full["verdict"]
    assert call(server, "GET", f"/api/runs/{run_id}?limit=0").status == 400
    assert call(server, "GET", f"/api/runs/{run_id}?since=abc").status == 400


def test_stream_of_an_abandoned_run_ends(server):  # noqa: F811
    store = server.test_ws.store
    yaml_text = (server.test_ws.root / "scenarios" / "nominal.yaml").read_text(encoding="utf-8")
    store.create_run("abandoned-1", "nominal", "10.0.0.9:7878", False, yaml_text)
    store.add_event("abandoned-1", {"seq": 1, "t_ns": 0, "kind": "run_start"})
    store._db.execute("UPDATE runs SET started_at = '2020-01-01T00:00:00.000Z' WHERE run_id = 'abandoned-1'")
    store._db.commit()
    t0 = time.monotonic()
    head, frames = sse(server, "/api/runs/abandoned-1/stream", timeout=20)
    assert head.status == 200 and frames[-1][0] == "end" and time.monotonic() - t0 < 10
    listed = {r["run_id"]: r for r in call(server, "GET", "/api/runs").json}
    assert listed["abandoned-1"]["verdict"] == "interrupted"
    # A run started just now by another process (trace run) is shown as running, not interrupted.
    store.create_run("other-proc-1", "nominal", "10.0.0.9:7878", False, yaml_text)
    listed = {r["run_id"]: r for r in call(server, "GET", "/api/runs").json}
    assert listed["other-proc-1"]["verdict"] == "running"


def test_many_sse_clients_and_disconnects_do_not_leak_threads(server):  # noqa: F811
    import http.client
    run_id = start_run(server, "clamp_bug")
    wait_finished(server, run_id)
    before = threading.active_count()
    for _ in range(20):                                 # clients that hang up mid-stream
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        conn.request("GET", f"/api/runs/{run_id}/stream")
        r = conn.getresponse()
        r.fp.readline()
        conn.close()
    results = []
    threads = [threading.Thread(target=lambda: results.append(sse(server, f"/api/runs/{run_id}/stream")))
               for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(results) == 10 and all(frames[-1][0] == "end" for _, frames in results)
    deadline = time.monotonic() + 10
    while threading.active_count() > before + 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert threading.active_count() <= before + 2


def test_exposure_warning_only_off_loopback():
    from trace_qnx.server.app import exposure_warning
    assert exposure_warning("127.0.0.1", 8787) is None and exposure_warning("localhost", 1) is None
    assert "no authentication" in exposure_warning("0.0.0.0", 8787)


# ---------------------------------------------------------------------------------- CLI


def _cli(capsys, *argv):
    from trace_qnx.cli import main
    code = main(list(argv) + ["--no-color"])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_cli_run_argument_mistakes(capsys, example_ws):
    ws = str(example_ws.root)
    code, _, err = _cli(capsys, "run", "nominal", "-w", ws, "--run-id", "bad id!")
    assert code == 2 and "invalid --run-id" in err
    code, _, err = _cli(capsys, "run", "nominal", "-w", ws, "--target", "qnx:port")
    assert code == 2 and "port" in err
    code, _, err = _cli(capsys, "run", "nominl", "-w", ws)
    assert code == 2 and "did you mean 'nominal'" in err
    code, _, _ = _cli(capsys, "run", "clamp_bug", "-w", ws, "--run-id", "fixed-id-1")
    assert code == 1
    code, _, err = _cli(capsys, "run", "clamp_bug", "-w", ws, "--run-id", "fixed-id-1")
    assert code == 2 and "already recorded" in err
    assert example_ws.store.get_run("fixed-id-1")["verdict"]["passed"] is False   # untouched


def test_cli_empty_workspace_hint(capsys, tmp_path):
    code, _, err = _cli(capsys, "run", "nominal", "-w", str(tmp_path))
    assert code == 2 and "has no scenarios" in err and "-w" in err


def test_cli_unreachable_target_hints_port_forwarding(capsys, example_ws):
    with socket.socket() as s:                          # a port with nothing listening
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    code, out, err = _cli(capsys, "run", "nominal", "-w", str(example_ws.root), "--target", f"127.0.0.1:{port}")
    assert code == 2 and "hostfwd=tcp::" in out and "trace doctor" in out
    code, out, _ = _cli(capsys, "doctor", "-w", str(example_ws.root), "--target", f"127.0.0.1:{port}",
                        "--timeout", "1")
    assert code == 1 and "hostfwd" in out


def test_target_hint_for_qemu_guest_address():
    from trace_qnx.cli import _target_hint
    hints = _target_hint("10.0.2.15:7878", "cannot connect to agent: timed out")
    assert any("127.0.0.1:7878" in h and "hostfwd" in h for h in hints)


def test_one_run_at_a_time_per_real_target(server, fake_agent):  # noqa: F811
    agent = fake_agent(hold_open=True, event_delay=0.001)
    first = start_run(server, "nominal", target=f"127.0.0.1:{agent.port}")
    for alias in (f"127.0.0.1:{agent.port}", f"localhost:{agent.port}", f"LOCALHOST:{agent.port}"):
        r = call(server, "POST", "/api/runs", {"scenario": "nominal", "target": alias})
        assert r.status == 409 and r.json["run_id"] == first and "busy" in r.json["error"]
    other = start_run(server, "nominal")                 # the simulator is not blocked
    assert call(server, "POST", f"/api/runs/{first}/stop", raw=b"").json["ok"] is True
    wait_finished(server, first, timeout=30)
    wait_finished(server, other, timeout=60)
    again = start_run(server, "nominal", target=f"localhost:{agent.port}")
    call(server, "POST", f"/api/runs/{again}/stop", raw=b"")
    wait_finished(server, again, timeout=30)
