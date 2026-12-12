"""Verdict rules (PROTOCOL.md section 7), the evidence store and regression generation."""

from __future__ import annotations

import threading

from conftest import make_events
from trace_qnx.regress import make_regression
from trace_qnx.report import render_html
from trace_qnx.scenario import compile_scenario
from trace_qnx.store import Store
from trace_qnx.verdict import evaluate


def _model(expect_yaml: str) -> dict:
    text = f"""scenario: t
contracts: [radar_fusion, brake_ctrl]
duration_ms: 200
launch:
  - {{component: brake_ctrl, path: /tmp/trace/brake_ctrl}}
expect:
{expect_yaml}"""
    if not expect_yaml.strip():
        text = text.replace("expect:\n", "")
    result = compile_scenario(text)
    assert result.ok, [d.to_dict() for d in result.diagnostics]
    return result.model


def test_no_violation_fails_with_evidence():
    events = make_events()
    v = evaluate(_model("  - {no_violation: timing.reply_within, message: BRAKE_REQ}"), events)
    assert v["passed"] is False
    exp = v["expectations"][0]
    assert not exp["passed"]
    viol = next(e for e in events if e["kind"] == "violation" and e["rule"] == "timing.reply_within")
    assert viol["seq"] in exp["evidence"]


def test_wildcards_and_expected_violation():
    events = make_events()
    assert evaluate(_model('  - {no_violation: "*", message: "*"}'), events)["passed"] is False
    assert evaluate(_model("  - {violation: prio.min, message: BRAKE_REQ}"), events)["passed"] is True
    assert evaluate(_model("  - {violation: field.range, message: BRAKE_REQ}"), events)["passed"] is False


def test_max_latency_uses_reply_latency():
    events = make_events()
    v = evaluate(_model("  - {max_latency_us: 5000, message: BRAKE_REQ}"), events)
    assert v["passed"] is False
    slow = next(e for e in events if e["kind"] == "reply" and e.get("latency_ns", 0) > 5_000_000)
    assert slow["seq"] in v["expectations"][0]["evidence"]
    assert evaluate(_model("  - {max_latency_us: 8000, message: BRAKE_REQ}"), events)["passed"] is True


def test_without_expect_lines_error_violations_fail():
    assert evaluate(_model(""), make_events())["passed"] is False
    clean = [e for e in make_events(slow_seq=None) if e["kind"] != "violation"]
    assert evaluate(_model(""), clean)["passed"] is True


def test_store_round_trip_and_concurrency(tmp_path):
    store = Store(str(tmp_path / "trace.db"))
    events = make_events("r1")
    store.create_run("r1", "priority_inversion", "10.0.2.15:7878", False, "scenario: x\n")

    def writer(chunk):
        for ev in chunk:
            store.add_event("r1", ev)
    threads = [threading.Thread(target=writer, args=(events[i::4],)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    store.finish_run("r1", {"passed": False, "expectations": []})

    got = store.get_events("r1")
    assert [e["seq"] for e in got] == sorted(e["seq"] for e in events)
    assert got[0] == events[0]
    assert len(store.get_events("r1", since_seq=10)) == len(events) - 10
    row = store.list_runs()[0]
    assert row["run_id"] == "r1" and row["verdict_passed"] in (False, 0)
    assert row["violations"] == sum(1 for e in events if e["kind"] == "violation")
    assert store.get_run("r1")["scenario_yaml"] == "scenario: x\n"
    store.save_ai("r1", "explain", {"summary": "s"})
    assert store.get_ai("r1")[0]["kind"] == "explain"


def test_regression_reproduces_launch_and_asserts_observed_violations(example_ws):
    entry = example_ws.scenario("priority_inversion")
    yaml_text = example_ws.read_text(entry.path)
    run = {"run_id": "priority_inversion-20261209-000000-abcd", "scenario": "priority_inversion",
           "target": "sim", "simulated": True, "scenario_yaml": yaml_text}
    name, text = make_regression(run, make_events(run["run_id"]), yaml_text)
    result = compile_scenario(text)
    assert result.ok, [d.to_dict() for d in result.diagnostics]
    model = result.model
    assert name.startswith("regress_priority_inversion")
    assert [l["component"] for l in model["launch"]] == [l["component"] for l in entry.result.model["launch"]]
    rules = {(e["kind"], e["rule"]) for e in model["expect"]}
    assert ("no_violation", "timing.reply_within") in rules and ("no_violation", "prio.min") in rules
    path = example_ws.save_regression(name, text)
    assert example_ws.scenario(name) is not None and example_ws.scenario(name).is_regression
    assert path.replace("\\", "/").endswith(f"regressions/{name}.yaml")


def test_report_is_standalone_html():
    events = make_events(simulated=True)
    run = {"run_id": "test-run-0001", "scenario": "priority_inversion", "target": "sim", "simulated": True,
           "started_at": "2026-12-09T00:00:00Z", "finished_at": "2026-12-09T00:00:01Z"}
    html = render_html(run, events, {"passed": False, "expectations": [
        {"text": "no timing.reply_within", "passed": False, "detail": "1 match", "evidence": [5]}]})
    assert html.lstrip().lower().startswith("<!doctype html")
    assert "SIMULATED" in html
    assert "<script src=" not in html and "<link rel=\"stylesheet\" href=" not in html


def test_incomplete_or_errored_runs_never_pass():
    clean = [e for e in make_events(slow_seq=None) if e["kind"] != "violation"]
    model = _model("  - {max_latency_us: 8000, message: BRAKE_REQ}")
    assert evaluate(model, clean)["passed"] is True
    truncated = [e for e in clean if e["kind"] != "run_end"]
    v = evaluate(model, truncated)
    assert v["passed"] is False and v["expectations"][-1]["text"] == "run completed normally"
    errored = [dict(e, reason="error") if e["kind"] == "run_end" else e for e in clean]
    assert evaluate(model, errored)["passed"] is False


def test_warnings_alone_do_not_fail_a_run_without_expectations():
    events = [e for e in make_events(slow_seq=None) if e["kind"] != "violation"]
    warn = {"seq": 999, "t_ns": 1, "kind": "violation", "rule": "pulse.period", "severity": "warning",
            "service": "trace_demo/fusion", "msg_id": "SENSOR_TICK", "message": "late tick", "evidence": []}
    v = evaluate(_model(""), events[:-1] + [warn, events[-1]])
    assert v["passed"] is True and v["violations"] == 1


def test_max_latency_pairs_replies_by_corr_and_ignores_null_latency():
    events = make_events(slow_seq=None)
    unpaired = {"seq": 500, "t_ns": 5, "kind": "reply", "service": "trace_demo/brake_ctrl", "msg_id": "BRAKE_ACK",
                "corr": 424242, "latency_ns": 99_000_000}
    null_latency = {"seq": 501, "t_ns": 6, "kind": "reply", "service": "trace_demo/brake_ctrl",
                    "msg_id": "BRAKE_ACK", "corr": 102, "latency_ns": None}
    v = evaluate(_model("  - {max_latency_us: 5000, message: BRAKE_REQ}"),
                 events[:-1] + [unpaired, null_latency, events[-1]])
    assert v["passed"] is True, v
    radar_only = evaluate(_model("  - {max_latency_us: 100, message: RADAR_FRAME}"), events)
    assert radar_only["passed"] is False      # RADAR_ACK latencies are 300 us


def _clean():
    return [e for e in make_events(slow_seq=None) if e["kind"] != "violation"]


DEADLINES = ("  - {no_violation: timing.reply_within, message: BRAKE_REQ}\n"
             "  - {max_latency_us: 5000, message: BRAKE_REQ}")


def test_silence_is_not_a_pass():
    ends_only = [e for e in _clean() if e["kind"] in ("run_start", "run_end")]
    for expect in (DEADLINES, "", '  - {no_violation: "*", message: "*"}',
                   "  - {no_violation: prio.min, message: BRAKE_REQ}"):
        assert evaluate(_model(expect), _clean())["passed"] is True
        v = evaluate(_model(expect), ends_only)
        assert v["passed"] is False and all("nothing to check" in r["detail"] for r in v["expectations"])
    # Other traffic does not vouch for the message the expectation names.
    no_brake = [e for e in _clean() if e.get("service") != "trace_demo/brake_ctrl"]
    assert evaluate(_model("  - {no_violation: prio.min, message: BRAKE_REQ}"), no_brake)["passed"] is False


def test_unanswered_requests_fail_deadline_expectations():
    events = _clean()
    silent = {"seq": 900, "t_ns": 150_000_000, "kind": "violation", "rule": "timing.no_reply", "severity": "error",
              "service": "trace_demo/brake_ctrl", "msg_id": "BRAKE_REQ", "message": "No BRAKE_ACK", "evidence": []}
    events.insert(-1, silent)
    v = evaluate(_model(DEADLINES), events)
    assert [r["passed"] for r in v["expectations"]] == [False, False]
    assert all(900 in r["evidence"] for r in v["expectations"])
    # A scenario that provokes the missing reply on purpose is not failed for it.
    provoked = _model(DEADLINES + "\n  - {violation: timing.no_reply, message: BRAKE_REQ}")
    assert evaluate(provoked, events)["passed"] is True


def test_component_crash_or_error_exit_fails_the_run():
    def with_exit(t_ms, **how):
        events = _clean()
        events.insert(-1, {"seq": 901, "t_ns": t_ms * 1_000_000, "kind": "component", "comp": "brake_ctrl",
                           "pid": 4101, "state": "exited", **how})
        return evaluate(_model(DEADLINES), events)
    crashed = with_exit(150, exit_status=139, signal=11)
    assert crashed["passed"] is False and "signal 11" in crashed["expectations"][-1]["detail"]
    assert with_exit(150, exit_status=1)["passed"] is False
    assert with_exit(150, exit_status=0)["passed"] is True        # a one-shot client finished its work
    assert with_exit(200, exit_status=143, signal=15)["passed"] is True     # stopped at the end of the run


def test_lost_records_and_early_stop_fail_the_run():
    events = _clean()
    lossy = events[:-1] + [dict(events[-1], stats={"records_lost": 3})]
    v = evaluate(_model(DEADLINES), lossy)
    assert v["passed"] is False and "lost 3 records" in v["expectations"][-1]["detail"]
    stopped = events[:-1] + [dict(events[-1], reason="stopped")]
    assert evaluate(_model(DEADLINES), stopped)["passed"] is False


def test_store_reopen_and_summary_fields(tmp_path):
    db = tmp_path / "nested" / "trace.db"
    store = Store(str(db))
    store.create_run("r2", "nominal", "sim", True, "y", meta={"deadlines_us": {"BRAKE_REQ": 5000}})
    for ev in make_events("r2", simulated=True):
        store.add_event("r2", ev)
        store.add_event("r2", ev)                       # idempotent per seq
    store.finish_run("r2", {"passed": True, "expectations": []})
    store.close()
    again = Store(str(db))
    run = again.get_run("r2")
    assert run["simulated"] is True and run["verdict_passed"] is True and run["finished_at"]
    assert run["event_count"] == len(make_events("r2")) and run["meta"]["deadlines_us"]["BRAKE_REQ"] == 5000
    assert run["target_info"]["os"] == "QNX"
    assert set(again.list_runs()[0]) == {"run_id", "scenario", "target", "started_at", "finished_at",
                                         "verdict_passed", "violations", "simulated"}
    assert again.get_run("missing") is None and again.get_events("missing") == []
    assert again.find_runs("r") == ["r2"] and again.find_runs("r_") == []
