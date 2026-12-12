"""trace tune: what to try, how runs are classified, how the safe band is read off the map, and the
whole sweep against the simulator, the CLI and the HTTP API."""

from __future__ import annotations

import threading
import time

import pytest

from test_cli import run_cli
from test_server import call, server  # noqa: F401  (fixture)
from trace_qnx import runner, tune
from trace_qnx.scenario import compile_scenario


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("TRACE_SIM_SPEED", "200")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("TRACE_TARGET", raising=False)


def model_of(ws, name="priority_inversion"):
    return ws.scenario(name).result.model


# ------------------------------------------------------------------------------ what to try

def test_resolve_vary_prefers_the_components_own_priority_argument(example_ws):
    model = model_of(example_ws)
    assert tune.resolve_vary(model, "fusion") == ("fusion", "-p")
    assert tune.resolve_vary(model, "fusion:priority") == ("fusion", "priority")
    with pytest.raises(tune.TuneError, match="does not launch 'nope'"):
        tune.resolve_vary(model, "nope")
    with pytest.raises(tune.TuneError, match="no argument '--x <number>'"):
        tune.resolve_vary(model, "fusion:--x")
    assert tune.resolve_vary(model, None) == ("fusion", "-p")       # cpu_hog has -p too, but is only load
    two = {**model, "launch": [{**e, "observe": True} for e in model["launch"]]}
    with pytest.raises(tune.TuneError, match="say which component"):
        tune.resolve_vary(two, None)


def test_known_priorities_come_from_the_other_components(example_ws):
    known = tune.known_priorities(model_of(example_ws), "fusion")
    assert {k["priority"]: k["components"] for k in known}[30] == ["cpu_hog"]
    assert all("fusion" not in k["components"] for k in known)


def test_first_points_are_the_known_priorities_and_their_neighbours():
    assert tune.first_points([30, 35], 5, 40) == [5, 29, 30, 31, 34, 35, 36, 40]
    assert tune.first_points([1, 2], 1, 3) == [1, 2, 3]


def test_trial_changes_one_priority_and_nothing_else(example_ws):
    model = model_of(example_ws)
    res = compile_scenario(tune.trial_yaml(model, "fusion", "-p", 33), contracts=example_ws.contract_models())
    assert res.ok, [d.format() for d in res.diagnostics]
    before = {e["component"]: e for e in model["launch"]}
    for e in res.model["launch"]:
        old = before[e["component"]]
        if e["component"] == "fusion":
            assert tune.knob_value(e, "-p") == 33
            assert len(e["args"]) == len(old["args"])
        else:
            assert (e["path"], e["args"], e.get("priority")) == (old["path"], old["args"], old.get("priority"))
    assert res.model["duration_ms"] == model["duration_ms"]
    assert tune.knob_value(before["fusion"], "-p") != 33      # the original model is untouched


# ------------------------------------------------------------------------------ reading results

def trial(*rules, late=0, n=100, error=None):
    t = {"run_id": "r", "violations": [{"message": "M", "rule": r, "count": late or 1} for r in rules],
         "latency": {"M": {"n": n, "late": late, "deadline_us": 1, "p50_us": 1, "p99_us": 1, "worst_us": 1}}}
    return {**t, "error": error} if error else t


def point(value, status, *trials):
    return {"value": value, "status": status, "trials": list(trials)}


def test_classify():
    ok, bad = trial(), trial("timing.reply_within", late=1)
    assert tune.classify([ok, ok]) == "safe"
    assert tune.classify([ok, bad]) == "mixed"
    assert tune.classify([bad, bad]) == "broken"
    assert tune.classify([trial(error="agent lost")]) == "invalid"
    assert tune.classify([ok, trial(error="agent lost")]) == "safe"


def test_a_few_late_replies_are_measured_again_but_a_broken_rule_is_not():
    assert tune._may_be_noise(trial("timing.reply_within", late=2))
    assert not tune._may_be_noise(trial("timing.reply_within", late=50))
    assert not tune._may_be_noise(trial("prio.min"))


def test_band_is_the_widest_safe_range_and_stops_at_any_other_result():
    s, m, b = "safe", "mixed", "broken"
    pts = [point(5, s), point(10, b), point(20, s), point(25, s), point(26, m), point(30, s), point(31, s)]
    assert tune.find_band(pts) == {"lo": 20, "hi": 25, "recommended": 22}
    assert tune.find_band([point(1, b), point(2, m)]) is None


def test_conclusion_names_what_breaks_and_whose_priority_it_is():
    late = trial("timing.reply_within", late=3)
    pts = [point(29, "broken", late), point(30, "broken", late), point(31, "safe", trial()),
           point(34, "safe", trial()), point(35, "broken", late), point(36, "safe", trial())]
    known = [{"priority": 30, "components": ["cpu_hog"]}]
    c = tune.conclude(pts, known, [{"message": "M", "min_sender_priority": 15}])
    assert c["band"] == {"lo": 31, "hi": 34, "recommended": 32}
    assert c["below"]["value"] == 30 and c["below"]["shared_with"] == ["cpu_hog"] and c["below"]["beyond"]
    assert c["above"]["value"] == 35 and c["above"]["shared_with"] == []
    assert not c["above"]["beyond"]                       # 36 was safe, so "35 and above" would be false
    assert c["contract_gap"] == [{"message": "M", "min_sender_priority": 15}]


@pytest.mark.parametrize("kw, msg", [
    ({"scenario": "nope"}, "unknown scenario"), ({"repeat": 0}, "repeat must be"),
    ({"lo": 30, "hi": 20}, "range must satisfy"), ({"hi": 300}, "range must satisfy"),
])
def test_prepare_rejects_bad_requests(example_ws, kw, msg):
    args = {"scenario": "priority_inversion", **kw}
    with pytest.raises(tune.TuneError, match=msg):
        tune.prepare(example_ws, args.pop("scenario"), "sim", "fusion", **args)


def test_tune_ids_cannot_escape_the_directory(example_ws):
    assert tune.load(example_ws, "../trace") is None
    assert tune.load(example_ws, "tune-..%2fx") is None


# ------------------------------------------------------------------------------ the sweep

def test_sweep_finds_the_band_between_the_hog_and_the_radar(example_ws):
    doc, model = tune.prepare(example_ws, "priority_inversion", "sim", "fusion", repeat=2)
    updates = []
    done = tune.execute(example_ws, doc, model, on_update=lambda t: updates.append(t["runs_done"]))
    assert done["state"] == "done" and done["simulated"]
    assert (done["band"]["lo"], done["band"]["hi"]) == (31, 34)
    assert done["below"]["shared_with"] == ["cpu_hog"]
    assert done["above"]["shared_with"] == ["radar"]
    assert done["above"]["breaks"][0]["message"] == "RADAR_FRAME"
    picked = next(p for p in done["points"] if p["value"] == done["band"]["recommended"])
    assert picked["status"] == "safe" and len(picked["trials"]) == 2     # measured, not inferred
    assert updates == sorted(updates) and updates[-1] == done["runs_done"]
    assert tune.load(example_ws, done["id"]) == done
    for p in done["points"]:
        for t in p["trials"]:
            assert example_ws.store.get_run(t["run_id"]) is not None

    name, path = tune.tuned_scenario(example_ws, done)
    entry = example_ws.scenario(name)
    assert entry.result.ok and entry.is_regression
    assert "SIMULATOR" in example_ws.read_text(path)
    run_id = runner.execute_run(example_ws, name, "sim")
    assert example_ws.store.get_run(run_id)["verdict_passed"]


def test_no_safe_priority_is_reported_as_such(example_ws):
    doc, model = tune.prepare(example_ws, "priority_inversion", "sim", "fusion", lo=5, hi=20, repeat=1)
    done = tune.execute(example_ws, doc, model)
    assert done["state"] == "done" and done["band"] is None
    with pytest.raises(tune.TuneError, match="nothing to keep"):
        tune.tuned_scenario(example_ws, done)


def test_stop_keeps_the_partial_map(example_ws):
    doc, model = tune.prepare(example_ws, "priority_inversion", "sim", "fusion", repeat=1)
    stop = threading.Event()
    done = tune.execute(example_ws, doc, model, stop=stop,
                        on_update=lambda t: stop.set() if t["runs_done"] >= 2 else None)
    assert done["state"] == "stopped" and done["runs_done"] == 2 and len(done["points"]) == 2


def test_unreachable_target_fails_at_once_with_the_reason(example_ws):
    doc, model = tune.prepare(example_ws, "priority_inversion", "127.0.0.1:1", "fusion")
    done = tune.execute(example_ws, doc, model)
    assert done["state"] == "failed" and done["error"] and done["runs_done"] == 1


# ------------------------------------------------------------------------------ CLI

def test_cli_tune_prints_the_answer_and_saves_it(example_ws, capsys):
    code, out, err = run_cli(capsys, "tune", "priority_inversion", "--vary", "fusion", "-t", "sim",
                             "--repeat", "1", "--save", "-w", str(example_ws.root))
    assert code == 0, err
    assert "31" in out and "34" in out and "cpu_hog" in out
    assert "SIMULAT" in (out + err).upper()
    assert example_ws.scenario("tuned_priority_inversion_fusion_32") is not None


def test_cli_tune_without_a_safe_priority_exits_1(example_ws, capsys):
    code, _, _ = run_cli(capsys, "tune", "priority_inversion", "--vary", "fusion", "-t", "sim",
                         "--from", "5", "--to", "20", "--repeat", "1", "-w", str(example_ws.root))
    assert code == 1


# ------------------------------------------------------------------------------ HTTP API

def wait_tune(httpd, tune_id, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        doc = call(httpd, "GET", f"/api/tunes/{tune_id}").json
        if doc["state"] != "running":
            return doc
        time.sleep(0.05)
    raise AssertionError("tune did not finish")


def test_api_lifecycle(server):  # noqa: F811
    r = call(server, "POST", "/api/tunes", {"scenario": "priority_inversion", "vary": "fusion", "target": "sim", "repeat": 1})
    assert r.status == 201, r.text
    tid = r.json["tune_id"]
    doc = wait_tune(server, tid)
    assert doc["state"] == "done" and doc["band"]["recommended"] == 32
    row = call(server, "GET", "/api/tunes").json[0]
    assert row["id"] == tid and row["band"] == doc["band"] and "points" not in row
    saved = call(server, "POST", f"/api/tunes/{tid}/save", {})
    assert saved.status == 201 and saved.json["path"].startswith("regressions/")
    assert call(server, "POST", f"/api/tunes/{tid}/stop", {}).json["ok"] is False


def test_api_stop(server, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRACE_SIM_SPEED", "1")
    tid = call(server, "POST", "/api/tunes", {"scenario": "priority_inversion", "vary": "fusion"}).json["tune_id"]
    assert call(server, "POST", f"/api/tunes/{tid}/stop", {}).json["ok"] is True
    assert wait_tune(server, tid)["state"] == "stopped"


@pytest.mark.parametrize("body, status", [
    ({}, 400), ({"scenario": "nope", "vary": "fusion"}, 400), ({"scenario": "priority_inversion", "vary": "x"}, 400),
    ({"scenario": "priority_inversion", "vary": "fusion", "repeat": "3"}, 400),
    ({"scenario": "priority_inversion", "vary": "fusion", "repeat": True}, 400),
    ({"scenario": "priority_inversion", "vary": "fusion", "target": "host:port"}, 400),
])
def test_api_rejects_bad_requests(server, body, status):  # noqa: F811
    assert call(server, "POST", "/api/tunes", body).status == status


def test_api_unknown_tune(server):  # noqa: F811
    assert call(server, "GET", "/api/tunes/tune-none").status == 404
    assert call(server, "GET", "/api/tunes/..%2f..%2ftrace").status == 404


def test_a_target_is_not_shared_between_a_tune_and_a_run(server):  # noqa: F811
    from trace_qnx.server.runs import ActiveRun
    runs = server.runs
    key = runs._target_key("localhost:9")
    runs._tunes["tune-x"] = ActiveRun(run_id="tune-x", scenario="s", target="localhost:9", key=key)
    try:
        r = call(server, "POST", "/api/runs", {"scenario": "nominal", "target": "127.0.0.1:9"})
        assert r.status == 409 and r.json["tune_id"] == "tune-x"
    finally:
        runs._tunes.pop("tune-x")
