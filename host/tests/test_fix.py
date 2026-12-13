"""trace fix: the rules a proposal must keep, what the model is told, how the loop ends, and the CLI
and HTTP API. The model is a fake; the runs are real runs against the simulator."""

from __future__ import annotations

import json
import time

import pytest

from test_ai import FakeClient
from test_cli import run_cli
from test_server import call, server  # noqa: F401  (fixture)
from trace_qnx import fix, runner, tune
from trace_qnx.ai import propose


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setenv("TRACE_SIM_SPEED", "200")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("TRACE_TARGET", raising=False)


def proposal(changes, *, late=(), action="test_priorities"):
    return {"action": action, "diagnosis": "the hog preempts the brake", "reason": "32 is between 30 and 35",
            "advice": "move the work" if action == "no_priority_fix" else "",
            "changes": [{"component": c, "priority": p} for c, p in changes],
            "predictions": [{"message": m, "deadline_met": m not in late} for m in ("BRAKE_REQ", "RADAR_FRAME")]}


def run_fix(ws, *answers, scenario="priority_inversion", **options):
    doc, model = fix.prepare(ws, scenario, "sim", **{"repeat": 2, **options})
    client = FakeClient(*answers)
    return fix.execute(ws, doc, model, client=client), client


def sent(client, n):
    return json.loads(client.calls[n]["input"])


# ------------------------------------------------------------------------------ the rules

KNOBS = {"fusion": ("-p", 10), "radar": ("priority", None)}


@pytest.mark.parametrize("changes, problem", [
    ([("cpu_hog", 5)], "not an adjustable component"),
    ([("fusion", 64)], "outside 1 to 63"), ([("fusion", 0)], "outside 1 to 63"), ([("fusion", True)], "outside"),
    ([("fusion", 31), ("fusion", 32)], "listed twice"),
    ([], "changes nothing"), ([("fusion", 10)], "changes nothing"),
    ([("fusion", 40)], "already been run"), ([("fusion", 40), ("fusion", 40)], "listed twice"),
])
def test_proposals_that_break_a_rule_are_refused(changes, problem):
    got, why = fix.check_proposal(proposal(changes), KNOBS, [{"fusion": 40}])
    assert got == {} and problem in why


def test_a_valid_proposal_leaves_out_what_does_not_change():
    assert fix.check_proposal(proposal([("fusion", 10), ("radar", 41)]), KNOBS, []) == ({"radar": 41}, None)


def test_the_load_cannot_be_changed(example_ws):
    model = example_ws.scenario("priority_inversion").result.model
    assert set(fix.adjustable(model)) == {"brake_ctrl", "fusion", "radar"}      # cpu_hog is not observed


def test_an_experiment_changes_priorities_and_nothing_else(example_ws):
    doc, _ = run_fix(example_ws, proposal([("fusion", 32)]))
    before = example_ws.scenario("priority_inversion").result.model
    run = example_ws.store.get_run(doc["experiments"][0]["trials"][0]["run_id"])
    from trace_qnx.scenario import compile_scenario
    after = compile_scenario(run["scenario_yaml"]).model
    assert after["contracts"] == before["contracts"] and after["duration_ms"] == before["duration_ms"]
    for old, new in zip(before["launch"], after["launch"]):
        if old["component"] == "fusion":
            assert tune.knob_value(new, "-p") == 32
        else:
            assert (new["path"], new["args"], new.get("priority")) == (old["path"], old["args"], old.get("priority"))


# ------------------------------------------------------------------------------ what the model sees

def test_the_model_never_sees_names_or_comments_that_give_the_answer_away(example_ws):
    _, client = run_fix(example_ws, proposal([("fusion", 32)]))
    text = client.calls[0]["input"] + client.calls[0]["instructions"]
    for hint in ("priority_inversion", "priority_fixed", "overcorrected", "CPU hog", "Expected outcome"):
        assert hint not in text
    facts = sent(client, 0)
    assert facts["simulated"] is True and facts["experiments"] == []
    assert {c["name"]: c["adjustable"] for c in facts["components"]}["cpu_hog"] is False
    assert any(t["message"] == "BRAKE_REQ" and t["sender_priorities"] == [10] for t in facts["traffic"])
    assert facts["original"]["every_contract_met"] is False


# ------------------------------------------------------------------------------ the loop

def test_a_wrong_idea_is_measured_and_fed_back(example_ws):
    doc, client = run_fix(example_ws, proposal([("fusion", 40)]), proposal([("fusion", 32)]))
    assert (doc["state"], doc["outcome"], doc["answer"]["changes"]) == ("done", "fixed", {"fusion": 32})
    first, second = doc["experiments"]
    assert first["status"] == "broken" and len(first["trials"]) == 1      # one failure is enough
    assert second["status"] == "held" and len(second["trials"]) == 2      # success has to repeat
    assert {p["message"]: (p["predicted"], p["measured"]) for p in first["predictions"]}["RADAR_FRAME"] == (True, False)
    told = sent(client, 1)["experiments"][0]
    assert told["changes"] == {"fusion": 40} and not told["result"]["every_contract_met"]
    assert any(v["message"] == "RADAR_FRAME" for v in told["result"]["broken_rules"])
    assert fix.load(example_ws, doc["id"]) == doc


def test_refused_proposals_are_explained_to_the_model_and_limited(example_ws):
    doc, client = run_fix(example_ws, proposal([("cpu_hog", 1)]), proposal([("fusion", 32)]))
    assert doc["outcome"] == "fixed" and len(doc["experiments"]) == 1
    assert "not an adjustable component" in sent(client, 1)["rejected"][0]["problem"]
    doc, _ = run_fix(example_ws, *[proposal([("cpu_hog", 1)])] * 3)
    assert doc["state"] == "failed" and "keep breaking the rules" in doc["error"]


def test_the_model_may_conclude_that_no_priority_helps(example_ws):
    doc, _ = run_fix(example_ws, proposal([], action="no_priority_fix"))
    assert doc["outcome"] == "no_priority_fix" and doc["experiments"] == []
    assert doc["answer"]["advice"] == "move the work" and "changes" not in doc["answer"]


def test_the_model_saying_it_works_does_not_make_it_work(example_ws):
    doc, _ = run_fix(example_ws, proposal([("fusion", 40)]), experiments=1)
    assert doc["state"] == "done" and doc["outcome"] == "not_found" and doc["answer"] == {}
    with pytest.raises(fix.FixError, match="nothing to keep"):
        fix.fixed_scenario(example_ws, doc)


def test_a_healthy_system_needs_no_model(example_ws):
    doc, client = run_fix(example_ws, scenario="priority_fixed")
    assert doc["outcome"] == "nothing_to_fix" and client.calls == [] and len(doc["baseline"]) == 2


def test_an_unreachable_target_fails_with_the_reason(example_ws):
    doc, model = fix.prepare(example_ws, "priority_inversion", "127.0.0.1:1")
    fix.execute(example_ws, doc, model, client=FakeClient())
    assert doc["state"] == "failed" and doc["error"] and doc["finished_at"]


def test_the_fix_is_kept_as_a_scenario_that_passes(example_ws):
    doc, _ = run_fix(example_ws, proposal([("fusion", 32)]))
    name, path = fix.fixed_scenario(example_ws, doc)
    assert "SIMULATOR" in open(path, encoding="utf-8").read()
    run_id = runner.execute_run(example_ws, name, "sim")
    assert example_ws.store.get_run(run_id)["verdict_passed"] is True


@pytest.mark.parametrize("kw, msg", [({"scenario": "nope"}, "unknown scenario"), ({"repeat": 0}, "repeat must be"),
                                     ({"experiments": 0}, "experiments must be")])
def test_prepare_rejects_bad_requests(example_ws, kw, msg):
    args = {"scenario": "priority_inversion", **kw}
    with pytest.raises(fix.FixError, match=msg):
        fix.prepare(example_ws, args.pop("scenario"), "sim", **args)


def test_fix_ids_cannot_escape_the_directory(example_ws):
    assert fix.load(example_ws, "../trace") is None and fix.load(example_ws, "fix-..%2fx") is None


# ------------------------------------------------------------------------------ CLI and HTTP

def test_cli_without_a_key_stops_before_any_run(example_ws, capsys):
    code, out, err = run_cli(capsys, "fix", "priority_inversion", "-t", "sim", "-w", str(example_ws.root))
    assert code == 2 and "OPENAI_API_KEY" in out + err
    assert example_ws.store.list_runs() == []


def test_cli_shows_the_wrong_idea_and_the_fix(example_ws, capsys, monkeypatch):
    from trace_qnx.ai import _client
    monkeypatch.setattr(_client, "is_enabled", lambda: True)
    monkeypatch.setattr(propose, "make_client",
                        lambda: FakeClient(proposal([("fusion", 40)]), proposal([("fusion", 32)])))
    code, out, _ = run_cli(capsys, "fix", "priority_inversion", "-t", "sim", "--repeat", "1", "--save",
                           "-w", str(example_ws.root))
    assert code == 0
    assert out.index("Experiment 1") < out.index("Experiment 2") < out.index("FIXED")
    assert "run fusion at priority 32" in out and "trace run fixed_priority_inversion_fusion_32" in out


def test_http(server, monkeypatch):  # noqa: F811
    start = {"scenario": "priority_inversion", "target": "sim"}
    assert call(server, "POST", "/api/fixes", start).status == 503
    from trace_qnx import ai
    monkeypatch.setattr(ai, "is_enabled", lambda: True)
    monkeypatch.setattr(propose, "make_client", lambda: FakeClient(proposal([("fusion", 32)])))
    assert call(server, "POST", "/api/fixes", {"scenario": "nope"}).status == 400
    assert call(server, "POST", "/api/fixes", {**start, "repeat": "x"}).status == 400
    r = call(server, "POST", "/api/fixes", start)
    assert r.status == 201
    path, end = f"/api/fixes/{r.json['fix_id']}", time.monotonic() + 60
    while (doc := call(server, "GET", path).json)["state"] == "running":
        assert time.monotonic() < end
        time.sleep(0.1)
    assert doc["outcome"] == "fixed"
    assert call(server, "GET", "/api/fixes").json[0]["experiments"] == 1
    assert call(server, "POST", path + "/save", {}).status == 201
    assert call(server, "POST", path + "/stop", {}).json["ok"] is False
    assert call(server, "GET", "/api/fixes/fix-nope").status == 404
