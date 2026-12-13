"""HTTP server (PROTOCOL.md section 6): every endpoint against a temporary workspace, SSE
streaming, run control, CORS and host checks, static files and graceful shutdown."""

from __future__ import annotations

import http.client
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import HOST_DIR
from trace_qnx.server import static
from trace_qnx.server.app import make_server


@pytest.fixture(autouse=True)
def fast_sim(monkeypatch):
    monkeypatch.setenv("TRACE_SIM_SPEED", "50")


@pytest.fixture
def server(example_ws):
    httpd = make_server(str(example_ws.root), port=0)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    httpd.test_ws = example_ws  # type: ignore[attr-defined]
    yield httpd
    httpd.shutting_down.set()
    httpd.runs.shutdown(timeout=10)
    httpd.shutdown()
    httpd.server_close()


class Resp:
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status, self.headers, self.body = status, headers, body

    @property
    def json(self):
        return json.loads(self.body)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")


def call(httpd, method: str, path: str, body=None, headers: dict | None = None,
         raw: bytes | None = None, timeout: float = 60) -> Resp:
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=timeout)
    hdrs = dict(headers or {})
    data = raw
    if body is not None:
        data = json.dumps(body).encode()
        hdrs.setdefault("Content-Type", "application/json")
    try:
        conn.request(method, path, body=data, headers=hdrs)
        r = conn.getresponse()
        return Resp(r.status, {k.lower(): v for k, v in r.getheaders()}, r.read())
    finally:
        conn.close()


def sse(httpd, path: str, headers: dict | None = None, timeout: float = 60) -> tuple[Resp, list]:
    """Read a whole SSE stream: returns the response head and [(event, id, data)]."""
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=timeout)
    try:
        conn.request("GET", path, headers=headers or {})
        r = conn.getresponse()
        head = Resp(r.status, {k.lower(): v for k, v in r.getheaders()}, b"")
        if r.status != 200:
            head.body = r.read()
            return head, []
        frames, event, ident, data = [], "message", None, []
        while True:
            raw = r.fp.readline()
            if not raw:
                break
            line = raw.decode("utf-8").rstrip("\n")
            if line == "":
                if data:
                    frames.append((event, ident, json.loads("\n".join(data))))
                    if event == "end":
                        break
                event, ident, data = "message", None, []
            elif line.startswith(":"):
                frames.append(("comment", None, line))
            elif line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("id:"):
                ident = line[3:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip())
        return head, frames
    finally:
        conn.close()


def wait_finished(httpd, run_id: str, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = call(httpd, "GET", f"/api/runs/{run_id}")
        if r.status == 200 and r.json["run"].get("finished_at") and not r.json["run"]["active"]:
            return r.json
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish")


def start_run(httpd, scenario: str, target: str = "sim") -> str:
    r = call(httpd, "POST", "/api/runs", {"scenario": scenario, "target": target})
    assert r.status == 201, r.body
    return r.json["run_id"]


# ------------------------------------------------------------------------------ status


def test_status_and_targets(server, monkeypatch, example_ws):
    monkeypatch.setenv("TRACE_TARGETS", "10.0.2.15:7878, bad target!,qnx-pi.local")
    (example_ws.root / ".trace").mkdir(exist_ok=True)
    (example_ws.root / ".trace" / "targets.json").write_text(
        json.dumps([{"id": "192.168.1.50:7878", "label": "RPi 5"}]), encoding="utf-8")
    st = call(server, "GET", "/api/status")
    assert st.status == 200 and st.headers["content-type"].startswith("application/json")
    body = st.json
    assert {"version", "ai_enabled", "ai_model", "workspace", "targets"} <= set(body)
    assert Path(body["workspace"]) == Path(example_ws.root)
    targets = call(server, "GET", "/api/targets").json
    sim_target = {k: v for k, v in targets[0].items() if k != "info"}
    assert sim_target == {"id": "sim", "label": "Simulator", "simulated": True}
    assert targets[0]["info"]["agent"] == "trace-sim" and targets[0]["info"]["simulated"] is True
    ids = [t["id"] for t in targets]
    assert ids == ["sim", "10.0.2.15:7878", "qnx-pi.local", "192.168.1.50:7878"]
    assert targets[-1]["label"] == "RPi 5" and targets[1]["simulated"] is False


# ---------------------------------------------------------------------------- contracts


def test_contract_endpoints(server, example_ws):
    listing = call(server, "GET", "/api/contracts").json
    assert {c["id"] for c in listing} == {"brake_ctrl", "radar_fusion"}
    brake = next(c for c in listing if c["id"] == "brake_ctrl")
    assert brake["service"] == "trace_demo/brake_ctrl" and brake["messages"] == 2 and brake["diagnostics"] == []

    detail = call(server, "GET", "/api/contracts/brake_ctrl").json
    assert detail["kct"].startswith("kct 1\n")
    assert "\nservice trace_demo/brake_ctrl brake_ctrl\n" in detail["kct"]
    assert "BRAKE_REQ" in detail["yaml"] and detail["model"]["id"] == "brake_ctrl"
    assert call(server, "GET", "/api/contracts/nope").status == 404

    ok = call(server, "POST", "/api/contracts/compile", {"yaml": detail["yaml"]}).json
    assert ok["ok"] is True and ok["kct"] == detail["kct"]
    bad = call(server, "POST", "/api/contracts/compile", {"yaml": "contract: x\nmessages: 3\n"}).json
    assert bad["ok"] is False and all({"level", "line", "message"} <= set(d) for d in bad["diagnostics"])

    # PUT updates an existing contract in place ...
    edited = detail["yaml"].replace("reply_within_us: 5000", "reply_within_us: 6000", 1)
    r = call(server, "PUT", "/api/contracts/brake_ctrl", {"yaml": edited})
    assert r.status == 200 and r.json["ok"] is True and r.json["saved"] is True
    assert (example_ws.root / "contracts" / "brake_ctrl.yaml").read_text(encoding="utf-8") == edited
    assert "within_us 6000" in call(server, "GET", "/api/contracts/brake_ctrl").json["kct"]
    # ... creates a new one under <ws>/contracts ...
    new_yaml = ("contract: lamp\nversion: 1\nservice: demo/lamp\nmessages:\n"
                "  - {id: LAMP_ON, type: 0x3000, size: 2}\n")
    r = call(server, "PUT", "/api/contracts/lamp", {"yaml": new_yaml})
    assert r.status == 201 and (example_ws.root / "contracts" / "lamp.yaml").is_file()
    assert "lamp" in {c["id"] for c in call(server, "GET", "/api/contracts").json}
    # ... and refuses an id that disagrees with the YAML or is malformed.
    assert call(server, "PUT", "/api/contracts/other", {"yaml": new_yaml}).status == 400
    assert call(server, "PUT", "/api/contracts/Bad-Id", {"yaml": new_yaml}).status == 400


def test_scenario_endpoints(server):
    listing = call(server, "GET", "/api/scenarios").json
    names = {s["name"] for s in listing}
    assert {"nominal", "priority_inversion", "priority_fixed", "clamp_bug"} <= names
    assert all({"name", "path", "description", "is_regression"} <= set(s) for s in listing)
    detail = call(server, "GET", "/api/scenarios/priority_inversion").json
    assert detail["kst"].startswith("kst 1\nname priority_inversion") and "cpu_hog" in detail["yaml"]
    assert call(server, "GET", "/api/scenarios/nope").status == 404


# --------------------------------------------------------------------------------- runs


def test_run_lifecycle_stream_regression_report(server):
    run_id = start_run(server, "priority_inversion")
    head, frames = sse(server, f"/api/runs/{run_id}/stream")
    assert head.status == 200 and head.headers["content-type"].startswith("text/event-stream")
    events = [d for kind, _, d in frames if kind == "message"]
    ids = [int(i) for kind, i, _ in frames if kind == "message"]
    assert events[0]["kind"] == "run_start" and events[-1]["kind"] == "run_end"
    assert ids == [e["seq"] for e in events] == list(range(1, len(events) + 1))
    end = frames[-1]
    assert end[0] == "end" and end[2]["run_id"] == run_id and end[2]["last_seq"] == ids[-1]
    assert end[2]["verdict"]["passed"] is False

    run = wait_finished(server, run_id)
    assert run["run"]["simulated"] in (True, 1) and run["run"]["trace_available"] is True
    assert len(run["events"]) == len(events) and run["verdict"]["passed"] is False
    exp = run["verdict"]["expectations"]
    assert exp and all({"text", "passed", "detail", "evidence"} <= set(x) for x in exp)

    listing = call(server, "GET", "/api/runs").json
    row = next(r for r in listing if r["run_id"] == run_id)
    assert row["verdict"] == "failed" and row["violations"] > 0 and row["scenario"] == "priority_inversion"
    assert {"run_id", "scenario", "target", "started_at", "verdict", "violations", "simulated"} <= set(row)

    # Resume after a given event: Last-Event-ID and ?since= both work.
    _, tail = sse(server, f"/api/runs/{run_id}/stream", headers={"Last-Event-ID": str(ids[-3])})
    assert [int(i) for k, i, _ in tail if k == "message"] == ids[-2:]
    _, tail = sse(server, f"/api/runs/{run_id}/stream?since={ids[-1]}")
    assert [k for k, _, _ in tail] == ["end"]

    reg = call(server, "POST", f"/api/runs/{run_id}/regression", {"name": "regress_prio"})
    assert reg.status == 201 and reg.json["name"] == "regress_prio" and "expect:" in reg.json["yaml"]
    assert Path(server.test_ws.root, reg.json["path"]).is_file()
    sc = next(s for s in call(server, "GET", "/api/scenarios").json if s["name"] == "regress_prio")
    assert sc["is_regression"] is True
    assert call(server, "POST", f"/api/runs/{run_id}/regression", {"name": "bad name"}).status == 400
    auto = call(server, "POST", f"/api/runs/{run_id}/regression", raw=b"")
    assert auto.status == 201 and auto.json["name"]

    report = call(server, "GET", f"/api/runs/{run_id}/report")
    assert report.status == 200 and report.headers["content-type"].startswith("text/html")
    assert "timing.reply_within" in report.text and "SIMULATED" in report.text.upper()
    dl = call(server, "GET", f"/api/runs/{run_id}/report?download=1")
    assert dl.headers["content-disposition"] == f'attachment; filename="trace-report-{run_id}.html"'

    trace = call(server, "GET", f"/api/runs/{run_id}/trace")
    assert trace.status == 200 and trace.headers["content-type"] == "application/octet-stream"
    assert trace.body.startswith(b"TRACE-SIM-NOT-A-KEV") and trace.headers["x-trace-simulated"] == "true"


def test_run_without_trace_and_regression_rerun(server):
    run_id = start_run(server, "clamp_bug")
    run = wait_finished(server, run_id)
    assert run["run"]["trace_available"] is False
    assert call(server, "GET", f"/api/runs/{run_id}/trace").status == 404
    assert any(e["rule"] == "field.range" for e in run["events"] if e["kind"] == "violation")


def test_stop_ends_a_live_run(server, monkeypatch):
    monkeypatch.setenv("TRACE_SIM_SPEED", "1")
    run_id = start_run(server, "nominal")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        r = call(server, "GET", f"/api/runs/{run_id}")
        if r.status == 200 and len(r.json["events"]) > 5:
            break
        time.sleep(0.05)
    live = call(server, "GET", f"/api/runs/{run_id}").json
    assert live["run"]["active"] is True and live["verdict"]["provisional"] is True
    assert call(server, "POST", f"/api/runs/{run_id}/regression", raw=b"").status == 409
    assert call(server, "GET", "/api/runs").json[0]["verdict"] == "running"
    stop = call(server, "POST", f"/api/runs/{run_id}/stop", raw=b"")
    assert stop.status == 200 and stop.json["ok"] is True
    run = wait_finished(server, run_id, timeout=20)
    assert run["events"][-1]["kind"] == "run_end" and run["events"][-1]["reason"] == "stopped"
    again = call(server, "POST", f"/api/runs/{run_id}/stop", raw=b"")
    assert again.status == 200 and again.json["ok"] is False


def test_stream_follows_a_live_run_with_heartbeats(server, monkeypatch):
    import trace_qnx.server.app as app_mod
    monkeypatch.setattr(app_mod, "SSE_HEARTBEAT_S", 0.1)
    monkeypatch.setenv("TRACE_SIM_SPEED", "4")
    run_id = start_run(server, "protocol_skip_init")       # 3 s scenario, ~0.75 s at 4x
    _, frames = sse(server, f"/api/runs/{run_id}/stream")
    kinds = [k for k, _, _ in frames]
    assert kinds[-1] == "end" and "message" in kinds
    msgs = [d for k, _, d in frames if k == "message"]
    assert msgs[-1]["kind"] == "run_end"
    assert [m["seq"] for m in msgs] == list(range(1, len(msgs) + 1))


def test_run_is_over_when_its_stream_ends(server, monkeypatch):
    """The target is released a moment after the verdict is stored; the end event waits for that."""
    from trace_qnx.sim import SimulatorServer
    stop = SimulatorServer.stop

    def slow_stop(self) -> None:
        time.sleep(0.6)
        stop(self)

    monkeypatch.setattr(SimulatorServer, "stop", slow_stop)
    run_id = start_run(server, "protocol_skip_init")
    _, frames = sse(server, f"/api/runs/{run_id}/stream")
    assert frames[-1][0] == "end" and frames[-1][2]["verdict"]["passed"] is False
    run = call(server, "GET", f"/api/runs/{run_id}").json["run"]
    assert run["active"] is False and run["verdict_state"] == "failed"
    assert call(server, "POST", f"/api/runs/{run_id}/regression", {"name": "at_once"}).status == 201


def test_failed_run_is_recorded_and_streams_to_its_end(server):
    run_id = start_run(server, "nominal", target="127.0.0.1:1")     # nothing listens there
    head, frames = sse(server, f"/api/runs/{run_id}/stream")
    assert head.status == 200 and frames[-1][0] == "end"
    run = wait_finished(server, run_id)
    assert run["verdict"]["passed"] is False
    assert call(server, "GET", "/api/runs").json[0]["verdict"] == "failed"


def test_run_errors(server):
    assert call(server, "POST", "/api/runs", {"scenario": "nope", "target": "sim"}).status == 404
    assert call(server, "POST", "/api/runs", {"target": "sim"}).status == 400
    assert call(server, "POST", "/api/runs", {"scenario": "nominal", "target": "qnx:port"}).status == 400
    assert call(server, "GET", "/api/runs/does-not-exist").status == 404
    assert call(server, "GET", "/api/runs/bad%20id").status == 400
    r = call(server, "GET", "/api/runs/does-not-exist/stream")
    assert r.status == 404 and "error" in r.json
    assert call(server, "POST", "/api/runs/nope/stop", raw=b"").status == 404


# ---------------------------------------------------------------------------- AI assist


def test_ai_endpoints_answer_503_when_disabled(server, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    r = call(server, "POST", "/api/ai/explain", {"run_id": "x", "violation_seq": 1})
    assert r.status == 503 and "OPENAI_API_KEY" in r.json["error"] and r.json["code"] == "disabled"
    r = call(server, "POST", "/api/ai/draft-contract", {"requirements": "a lamp"})
    assert r.status == 503
    assert call(server, "GET", "/api/status").json["ai_enabled"] is False


def test_ai_explain_is_validated_and_stored(server, monkeypatch):
    import trace_qnx.ai as ai
    run_id = start_run(server, "clamp_bug")
    run = wait_finished(server, run_id)
    viol = next(e for e in run["events"] if e["kind"] == "violation")
    seen = {}

    def fake_explain(run, events, seq, workspace=None):
        seen["args"] = (run["run_id"], len(events), seq)
        seen["workspace"] = workspace
        return {"model": "test-model", "summary": "decel unclamped", "disclaimer": "AI",
                "hypotheses": [{"text": "clamp skipped", "confidence": "high", "evidence": [seq]}],
                "next_steps": ["clamp it"]}
    monkeypatch.setattr(ai, "is_enabled", lambda: True)
    monkeypatch.setattr(ai, "explain_violation", fake_explain)
    monkeypatch.setattr(ai, "draft_contract", lambda req, header=None: {
        "model": "test-model", "yaml": "contract: x\n", "notes": [req, header], "diagnostics": []})

    r = call(server, "POST", "/api/ai/explain", {"run_id": run_id, "violation_seq": viol["seq"]})
    assert r.status == 200 and r.json["summary"] == "decel unclamped"
    assert seen["args"] == (run_id, len(run["events"]), viol["seq"])
    stored = server.test_ws.store.get_ai(run_id)
    assert stored[-1]["kind"] == "explain" and stored[-1]["payload"]["violation_seq"] == viol["seq"]
    # The stored explanation is part of the report.
    assert "decel unclamped" in call(server, "GET", f"/api/runs/{run_id}/report").text

    assert call(server, "POST", "/api/ai/explain", {"run_id": run_id, "violation_seq": 1}).status == 400
    assert call(server, "POST", "/api/ai/explain", {"run_id": run_id, "violation_seq": "3"}).status == 400
    d = call(server, "POST", "/api/ai/draft-contract", {"requirements": "lamp", "header": "struct x;"})
    assert d.status == 200 and d.json["notes"] == ["lamp", "struct x;"]
    assert call(server, "POST", "/api/ai/draft-contract", {"requirements": "  "}).status == 400


# ----------------------------------------------------------------------- HTTP plumbing


def test_json_errors_for_bad_requests(server):
    r = call(server, "GET", "/api/nope")
    assert r.status == 404 and r.json["error"].startswith("no such endpoint")
    r = call(server, "DELETE", "/api/status")
    assert r.status == 405 and r.json["allowed"] == ["GET"]
    r = call(server, "POST", "/api/contracts/compile", raw=b'{"yaml": "x"}', headers={"Content-Type": "text/plain"})
    assert r.status == 415
    r = call(server, "POST", "/api/contracts/compile", raw=b"{nope", headers={"Content-Type": "application/json"})
    assert r.status == 400 and "invalid JSON" in r.json["error"]
    r = call(server, "POST", "/api/contracts/compile", raw=b"[1]", headers={"Content-Type": "application/json"})
    assert r.status == 400
    r = call(server, "POST", "/api/contracts/compile", raw=b"x" * 10,
             headers={"Content-Type": "application/json", "Content-Length": str(64 * 1024 * 1024)})
    assert r.status == 413
    assert call(server, "POST", "/somewhere", raw=b"").status == 405


def test_cors_only_for_the_studio_dev_server(server):
    ok = call(server, "GET", "/api/status", headers={"Origin": "http://localhost:5173"})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:5173"
    other = call(server, "GET", "/api/status", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in other.headers
    pre = call(server, "OPTIONS", "/api/runs", headers={
        "Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "POST"})
    assert pre.status == 204 and "POST" in pre.headers["access-control-allow-methods"]
    assert "Content-Type" in pre.headers["access-control-allow-headers"]


def test_dns_rebinding_hosts_are_refused(server):
    r = call(server, "GET", "/api/status", headers={"Host": "attacker.example:8787"})
    assert r.status == 403 and "localhost" in r.json["error"]
    assert call(server, "GET", "/api/status", headers={"Host": "localhost:8787"}).status == 200


# ------------------------------------------------------------------------------- static


@pytest.fixture
def static_root(tmp_path, monkeypatch):
    root = tmp_path / "static"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><title>Trace Studio</title>", encoding="utf-8")
    (root / "assets" / "app-1234.js").write_text("console.log(1)", encoding="utf-8")
    (root / "assets" / "app-1234.css").write_text("body{}", encoding="utf-8")
    (root / ".secret").write_text("DOTFILE-CONTENT", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("OUTSIDE-CONTENT", encoding="utf-8")
    original = static.resolve
    monkeypatch.setattr(static, "resolve", lambda path, root_=root: original(path, root_))
    monkeypatch.setattr(static, "STATIC_DIR", root)
    return root


def test_static_files_spa_fallback_and_mime_types(server, static_root):
    index = call(server, "GET", "/")
    assert index.status == 200 and "Trace Studio" in index.text
    assert index.headers["content-type"] == "text/html; charset=utf-8"
    js = call(server, "GET", "/assets/app-1234.js")
    assert js.headers["content-type"] == "text/javascript; charset=utf-8"
    assert js.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert call(server, "GET", "/assets/app-1234.css").headers["content-type"] == "text/css; charset=utf-8"
    spa = call(server, "GET", "/runs/priority_inversion-1/timeline")
    assert spa.status == 200 and "Trace Studio" in spa.text
    assert call(server, "GET", "/assets/missing.js").status == 404
    head = call(server, "HEAD", "/")
    assert head.status == 200 and head.body == b"" and int(head.headers["content-length"]) > 0


@pytest.mark.parametrize("path", ["/../outside.txt", "/%2e%2e/outside.txt", "/assets/..%2f..%2foutside.txt",
                                  "/.secret", "/..%5coutside.txt", "/C:/Windows/win.ini"])
def test_static_paths_cannot_escape_the_root(server, static_root, path):
    r = call(server, "GET", path)
    assert b"OUTSIDE-CONTENT" not in r.body and b"DOTFILE-CONTENT" not in r.body
    assert r.status in (200, 404)                       # SPA fallback or not found, never the file
    if r.status == 200:
        assert "Trace Studio" in r.text


def test_resolve_rejects_traversal_directly(tmp_path):
    root = tmp_path / "s"
    root.mkdir()
    (root / "index.html").write_text("x", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")
    assert static.resolve("/index.html", root) == (root / "index.html").resolve()
    assert static.resolve("/", root) == (root / "index.html").resolve()
    for bad in ("/../secret.txt", "/%2e%2e/secret.txt", "/a/../../secret.txt", "/..\\secret.txt",
                "/\x00index.html", "/.git/config"):
        assert static.resolve(bad, root) is None, bad


def test_not_built_page_when_studio_is_missing(server, tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    original = static.resolve
    monkeypatch.setattr(static, "resolve", lambda path, root_=empty: original(path, root_))
    r = call(server, "GET", "/")
    assert r.status == 200 and "Studio is not built" in r.text and "npm run build" in r.text
    assert "Studio is not built" in call(server, "GET", "/runs/x").text


# ------------------------------------------------------------------------------- serve()


def test_serve_starts_and_stops_gracefully(example_ws):
    env = dict(os.environ, PYTHONPATH=str(HOST_DIR), PYTHONUNBUFFERED="1", TRACE_SIM_SPEED="50")
    code = ("import sys; from trace_qnx.server.app import serve; "
            "serve(sys.argv[1], host='127.0.0.1', port=0)")
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen([sys.executable, "-c", code, str(example_ws.root)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kwargs)
    try:
        first = proc.stdout.readline()
        m = re.search(r"http://localhost:(\d+)/", first)
        assert m, first
        conn = http.client.HTTPConnection("127.0.0.1", int(m.group(1)), timeout=10)
        conn.request("GET", "/api/status")
        assert conn.getresponse().status == 200
        conn.close()
        proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
        out, _ = proc.communicate(timeout=20)
        assert proc.returncode == 0, out
        assert "Trace server stopped." in out
    finally:
        if proc.poll() is None:
            proc.kill()
