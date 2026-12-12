"""End to end: client against a scripted agent, runner against the simulator, HTTP API."""

from __future__ import annotations

import json
import threading
import urllib.request

import pytest

from trace_qnx.client import AgentClient, AgentError
from trace_qnx.runner import RunError, execute_run


@pytest.fixture(autouse=True)
def fast_sim(monkeypatch):
    monkeypatch.setenv("TRACE_SIM_SPEED", "100")


# ----------------------------------------------------------------------------- client


@pytest.mark.parametrize("ack_first", [False, True])
def test_client_full_session(fake_agent, ack_first):
    agent = fake_agent(trace_ack_first=ack_first)
    client = AgentClient("127.0.0.1", agent.port, timeout=5)
    try:
        info = client.hello()
        assert info["agent"] == "trace-agent" and info["os"] == "QNX"
        client.load("kct 1\n")
        client.scenario("kst 1\nname x\nend\n")
        client.run("run-1")
        evs = list(client.events())
        assert evs[0]["kind"] == "run_start" and evs[-1]["kind"] == "run_end"
        assert [e["seq"] for e in evs] == sorted(e["seq"] for e in evs)
        assert client.fetch_trace("run-1") == agent.trace
        client.status()                                 # the session stays usable after the blob
    finally:
        client.close()
    assert agent.received["LOAD"] == "kct 1\n"
    assert agent.commands[:4] == ["HELLO", "LOAD", "SCENARIO", "RUN"]


def test_client_surfaces_rejected_load(fake_agent):
    agent = fake_agent(reject={"LOAD": "line 7: unknown field type 'u24'"})
    client = AgentClient("127.0.0.1", agent.port, timeout=5)
    try:
        client.hello()
        with pytest.raises(AgentError, match="u24"):
            client.load("kct 1\n")
    finally:
        client.close()


def test_runner_stores_events_trace_and_verdict_from_a_real_agent_protocol(example_ws, fake_agent):
    agent = fake_agent(trace_ack_first=True)
    run_id = execute_run(example_ws, "priority_inversion", agent.target)
    run = example_ws.store.get_run(run_id)
    assert run["simulated"] in (False, 0) and run["finished_at"]
    assert run["verdict"]["passed"] is False
    assert len(example_ws.store.get_events(run_id)) == len(agent.events)
    assert "kct 1" in agent.received["LOAD"] and "kst 1" in agent.received["SCENARIO"]


def test_runner_reports_unreachable_target(example_ws):
    with pytest.raises(RunError):
        execute_run(example_ws, "nominal", "127.0.0.1:1")
    run = example_ws.store.list_runs()[0]
    assert run["verdict_passed"] in (False, 0)


# ----------------------------------------------------------------------------- simulator


def _rules(ws, run_id):
    return {e["rule"] for e in ws.store.get_events(run_id) if e["kind"] == "violation"}


def test_sim_scenarios_tell_the_demo_story(example_ws):
    expected = {
        "nominal": (True, set()),
        "priority_inversion": (False, {"timing.reply_within", "prio.min"}),
        "priority_overcorrected": (False, {"timing.reply_within"}),
        "priority_fixed": (True, set()),
        "clamp_bug": (False, {"field.range"}),
        "protocol_skip_init": (False, {"protocol.order"}),
        "stubbed_brake": (True, None),
        "fault_injection": (True, {"timing.reply_within"}),
    }
    for name, (passed, rules) in expected.items():
        run_id = execute_run(example_ws, name, "sim")
        run = example_ws.store.get_run(run_id)
        assert run["verdict"]["passed"] is passed, (name, run["verdict"])
        assert run["simulated"] in (True, 1)
        if rules is not None:
            assert rules <= _rules(example_ws, run_id), (name, _rules(example_ws, run_id))
        evs = example_ws.store.get_events(run_id)
        assert all(e["simulated"] is True for e in evs)
        assert [e["seq"] for e in evs] == list(range(1, len(evs) + 1))
        assert evs[0]["kind"] == "run_start" and evs[-1]["kind"] == "run_end"


def test_regression_of_a_failing_run_fails_again(example_ws):
    from trace_qnx.regress import make_regression
    run_id = execute_run(example_ws, "priority_inversion", "sim")
    run = example_ws.store.get_run(run_id)
    name, text = make_regression(run, example_ws.store.get_events(run_id), run["scenario_yaml"])
    example_ws.save_regression(name, text)
    again = execute_run(example_ws, name, "sim")
    assert example_ws.store.get_run(again)["verdict"]["passed"] is False


def test_stop_event_ends_a_sim_run_early(example_ws, monkeypatch):
    monkeypatch.setenv("TRACE_SIM_SPEED", "1")
    stop = threading.Event()
    seen = []

    def on_event(ev):
        seen.append(ev)
        if len(seen) == 20:
            stop.set()
    run_id = execute_run(example_ws, "nominal", "sim", on_event=on_event, stop_event=stop)
    end = example_ws.store.get_events(run_id)[-1]
    assert end["kind"] == "run_end" and end["reason"] == "stopped"


# ----------------------------------------------------------------------------- HTTP API


@pytest.fixture
def server(example_ws):
    from trace_qnx.server.app import make_server
    httpd = make_server(str(example_ws.root), port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def _req(base, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            return resp.status, (json.loads(raw) if "json" in ctype else raw)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


def test_http_api_end_to_end(server):
    status, st = _req(server, "GET", "/api/status")
    assert status == 200 and st["targets"][0]["id"] == "sim" and "ai_enabled" in st
    status, contracts = _req(server, "GET", "/api/contracts")
    assert {c["id"] for c in contracts} == {"brake_ctrl", "radar_fusion"}
    status, detail = _req(server, "GET", "/api/contracts/brake_ctrl")
    assert detail["kct"].startswith("kct 1") and "BRAKE_REQ" in detail["yaml"]
    status, compiled = _req(server, "POST", "/api/contracts/compile", {"yaml": "contract: [oops"})
    assert status == 200 and compiled["ok"] is False and compiled["diagnostics"]
    status, scenarios = _req(server, "GET", "/api/scenarios")
    assert "priority_inversion" in {s["name"] for s in scenarios}

    status, started = _req(server, "POST", "/api/runs", {"scenario": "protocol_skip_init", "target": "sim"})
    assert status in (200, 201)
    run_id = started["run_id"]

    events, ended = [], False
    with urllib.request.urlopen(f"{server}/api/runs/{run_id}/stream", timeout=60) as resp:
        name = None
        for raw in resp:
            line = raw.decode().rstrip("\n")
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                if name == "end":
                    ended = True
                    break
                events.append(json.loads(line[5:]))
    assert ended and events[0]["kind"] == "run_start" and events[-1]["kind"] == "run_end"

    status, run = _req(server, "GET", f"/api/runs/{run_id}")
    assert run["verdict"]["passed"] is False and len(run["events"]) == len(events)
    status, reg = _req(server, "POST", f"/api/runs/{run_id}/regression", {"name": "regress_http"})
    assert status in (200, 201) and reg["name"] == "regress_http" and "expect:" in reg["yaml"]
    status, html = _req(server, "GET", f"/api/runs/{run_id}/report")
    assert status == 200 and b"protocol.order" in html
    status, err = _req(server, "GET", "/api/runs/does-not-exist")
    assert status == 404 and "error" in err
    status, err = _req(server, "POST", "/api/runs", {"scenario": "nope", "target": "sim"})
    assert status == 404
