"""Verdict rules (PROTOCOL.md section 7), the evidence store and regression generation."""

from __future__ import annotations

import threading

from conftest import make_events
from keel.regress import make_regression
from keel.report import render_html
from keel.scenario import compile_scenario
from keel.store import Store
from keel.verdict import evaluate


def _model(expect_yaml: str) -> dict:
    text = f"""scenario: t
contracts: [radar_fusion, brake_ctrl]
duration_ms: 200
launch:
  - {{component: brake_ctrl, path: /tmp/keel/brake_ctrl}}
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
    store = Store(str(tmp_path / "keel.db"))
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
            "service": "keel_demo/fusion", "msg_id": "SENSOR_TICK", "message": "late tick", "evidence": []}
    v = evaluate(_model(""), events[:-1] + [warn, events[-1]])
    assert v["passed"] is True and v["violations"] == 1


def test_max_latency_pairs_replies_by_corr_and_ignores_null_latency():
    events = make_events(slow_seq=None)
    unpaired = {"seq": 500, "t_ns": 5, "kind": "reply", "service": "keel_demo/brake_ctrl", "msg_id": "BRAKE_ACK",
                "corr": 424242, "latency_ns": 99_000_000}
    null_latency = {"seq": 501, "t_ns": 6, "kind": "reply", "service": "keel_demo/brake_ctrl",
                    "msg_id": "BRAKE_ACK", "corr": 102, "latency_ns": None}
    v = evaluate(_model("  - {max_latency_us: 5000, message: BRAKE_REQ}"),
                 events[:-1] + [unpaired, null_latency, events[-1]])
    assert v["passed"] is True, v
    radar_only = evaluate(_model("  - {max_latency_us: 100, message: RADAR_FRAME}"), events)
    assert radar_only["passed"] is False      # RADAR_ACK latencies are 300 us


def test_max_latency_without_samples_passes_with_explanation():
    events = [e for e in make_events() if e["kind"] not in ("reply", "violation")]
    v = evaluate(_model("  - {max_latency_us: 5000, message: BRAKE_REQ}"), events)
    assert v["passed"] is True and "no replies observed" in v["expectations"][0]["detail"]


def test_store_reopen_and_summary_fields(tmp_path):
    db = tmp_path / "nested" / "keel.db"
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
