"""Scenario compiler: validation, cross-checks against contracts, and KST v1 rendering."""

from __future__ import annotations

import pytest

from trace_qnx.scenario import compile_scenario

GOOD = """\
scenario: demo_run
description: exercise every section
contracts: [radar_fusion, brake_ctrl]
duration_ms: 3000
trace: true
launch:
  - {component: brake_ctrl, path: /tmp/trace/brake_ctrl, args: [], priority: 20}
  - {component: fusion, path: /tmp/trace/fusion, args: ["-p", "40", "--mode=fast"]}
  - {component: cpu_hog, path: /tmp/trace/cpu_hog, args: ["-p", "30"], observe: false}
stubs: []
faults:
  - {at_ms: 1000, kind: delay_us, service: trace_demo/brake_ctrl, message: BRAKE_REQ, value: 7000}
  - {at_ms: 1500, kind: corrupt, service: trace_demo/brake_ctrl, message: BRAKE_REQ, field: decel_mps2, value: 12.5, count: 2}
  - {at_ms: 2000, kind: drop, service: trace_demo/fusion, message: "*", count: 0}
  - {at_ms: 2500, kind: duplicate, service: trace_demo/brake_ctrl, message: BRAKE_REQ}
marks:
  - {at_ms: 500, label: "load   phase begins"}
sends:
  - {at_us: 250000, service: trace_demo/fusion, payload_hex: "01100000 07000000 0000c040 00004841"}
expect:
  - {no_violation: timing.reply_within, message: BRAKE_REQ}
  - {no_violation: "*", message: "*"}
  - {violation: field.range, message: BRAKE_REQ}
  - {max_latency_us: 5000, message: BRAKE_REQ}
"""


@pytest.fixture
def contracts(example_ws):
    return example_ws.contract_models()


def compile_(text, contracts=None):
    return compile_scenario(text, contracts=contracts)


def errors(text, contracts=None):
    return [d for d in compile_(text, contracts).diagnostics if d.level == "error"]


def find(text, level, needle, contracts=None):
    hits = [d for d in compile_(text, contracts).diagnostics if d.level == level and needle.lower() in d.message.lower()]
    assert hits, [d.to_dict() for d in compile_(text, contracts).diagnostics]
    return hits[0]


def mutate(old, new):
    assert old in GOOD, old
    return GOOD.replace(old, new, 1)


def test_good_scenario_model(contracts):
    r = compile_(GOOD, contracts)
    assert r.ok, [d.to_dict() for d in r.diagnostics]
    m = r.model
    assert m["name"] == "demo_run" and m["duration_ms"] == 3000 and m["trace"] is True
    assert m["contracts"] == ["radar_fusion", "brake_ctrl"]
    assert m["launch"][0] == {"component": "brake_ctrl", "path": "/tmp/trace/brake_ctrl", "args": [],
                              "priority": 20, "observe": True}
    assert m["launch"][2]["observe"] is False and m["launch"][1]["priority"] is None
    assert m["faults"][0] == {"at_ms": 1000, "kind": "delay_us", "service": "trace_demo/brake_ctrl",
                              "message": "BRAKE_REQ", "value": 7000, "count": 1, "field": None}
    assert m["faults"][2]["count"] == 0 and m["faults"][2]["value"] is None
    assert m["marks"] == [{"at_ms": 500, "label": "load phase begins"}]
    assert m["sends"][0] == {"at_us": 250000, "service": "trace_demo/fusion",
                             "payload_hex": "01100000070000000000c04000004841"}   # spaces removed
    assert m["expect"][3] == {"kind": "max_latency_us", "rule": None, "message": "BRAKE_REQ", "value": 5000}


def test_kst_rendering_is_exact(contracts):
    kst = compile_(GOOD, contracts).kst
    assert kst.splitlines() == [
        "kst 1",
        "name demo_run",
        "duration_ms 3000",
        "trace on",
        "launch brake_ctrl 20 1 /tmp/trace/brake_ctrl",
        "launch fusion - 1 /tmp/trace/fusion -p 40 --mode=fast",
        "launch cpu_hog - 0 /tmp/trace/cpu_hog -p 30",
        "fault 1000 delay_us trace_demo/brake_ctrl BRAKE_REQ 7000 1",
        "fault 1500 corrupt trace_demo/brake_ctrl BRAKE_REQ 12.5 2 decel_mps2",
        "fault 2000 drop trace_demo/fusion * - 0",
        "fault 2500 duplicate trace_demo/brake_ctrl BRAKE_REQ - 1",
        "mark 500 load phase begins",
        "send 250000 trace_demo/fusion 01100000070000000000c04000004841",
        "expect no_violation timing.reply_within BRAKE_REQ",
        "expect no_violation * *",
        "expect violation field.range BRAKE_REQ",
        "expect max_latency_us BRAKE_REQ 5000",
        "end",
    ]


def test_stub_line_and_defaults(contracts):
    text = """scenario: s
contracts: [brake_ctrl]
launch: []
stubs: [trace_demo/brake_ctrl]
"""
    r = compile_(text, contracts)
    assert r.ok, [d.to_dict() for d in r.diagnostics]
    assert "stub trace_demo/brake_ctrl" in r.kst.splitlines()
    assert r.model["duration_ms"] == 5000 and "trace off" in r.kst


@pytest.mark.parametrize("old, new, needle", [
    ("contracts: [radar_fusion, brake_ctrl]", "contracts: [radar_fusion, brake]", "unknown contract 'brake'"),
    ("kind: drop", "kind: explode", "unknown fault kind 'explode'"),
    ("priority: 20}", "priority: 0}", ">= 1"),
    ("priority: 20}", "priority: 256}", "<= 255"),
    ("priority: 20}", "priority: high}", "must be an integer"),
    ("field: decel_mps2, ", "", "corrupt field is required"),
    ("field: decel_mps2,", "field: decel,", "has no field 'decel'"),
    ("message: BRAKE_REQ, value: 7000", "message: BRAKE_REQUEST, value: 7000", "'BRAKE_REQUEST' is not defined"),
    ("service: trace_demo/fusion, message: \"*\"", "service: trace_demo/nowhere, message: \"*\"",
     "not provided by any contract"),
    ("value: 7000}", "}", "delay_us value (microseconds) is required"),
    ("{no_violation: timing.reply_within,", "{no_violation: timing.late,", "unknown rule 'timing.late'"),
    ("{violation: field.range,", "{violation: \"*\",", "unknown rule '*'"),
    ("{max_latency_us: 5000, message: BRAKE_REQ}", "{max_latency_us: 5000}", "needs a specific 'message'"),
    ("{max_latency_us: 5000, message: BRAKE_REQ}", "{max_latency_us: 5000, no_violation: size, message: X}",
     "exactly one of"),
    ("payload_hex: \"01100000 07000000 0000c040 00004841\"", "payload_hex: \"0110zz\"", "even number of hex digits"),
    ("payload_hex: \"01100000 07000000 0000c040 00004841\"", "payload_hex: \"01\"", "2-byte type header"),
    ("--mode=fast", "--mode fast", "whitespace"),
    ("path: /tmp/trace/fusion,", "path: /tmp/trace/my#fusion,", "whitespace or '#'"),
    ("label: \"load   phase begins\"", "label: \"load # phase\"", "without '#'"),
    ("  - {component: cpu_hog,", "  - {component: fusion,", "launched twice"),
    ("scenario: demo_run", "scenario: demo run", "[A-Za-z0-9_-]+"),
    ("duration_ms: 3000", "duration_ms: 0", ">= 1"),
    ("trace: true", "trace: sometimes", "true or false"),
    ("stubs: []", "stubs: [trace_demo/unknown]", "cannot stub 'trace_demo/unknown'"),
])
def test_validation_errors(contracts, old, new, needle):
    d = find(mutate(old, new), "error", needle, contracts)
    assert d.line is not None and d.line >= 1
    assert compile_(mutate(old, new), contracts).ok is False


@pytest.mark.parametrize("old, new, needle", [
    ("at_ms: 2500,", "at_ms: 3000,", "will never fire"),
    ("path: /tmp/trace/brake_ctrl,", "path: brake_ctrl,", "not absolute"),
    ("{at_ms: 500, label:", "{at_ms: 9000, label:", "after the end of the run"),
    ("at_us: 250000,", "at_us: 3000000,", "never happens"),
    ("payload_hex: \"01100000 07000000 0000c040 00004841\"", "payload_hex: \"9999000007000000\"",
     "expect an unknown_type violation"),
    ("payload_hex: \"01100000 07000000 0000c040 00004841\"", "payload_hex: \"0110000007000000\"",
     "is 16..16"),
    ("stubs: []", "stubs: [trace_demo/brake_ctrl]", "two servers would compete"),
    ("kind: drop, service: trace_demo/fusion, message: \"*\", count: 0}",
     "kind: drop, service: trace_demo/fusion, message: \"*\", value: 3, count: 0}", "ignored for drop"),
    ("description: exercise every section\n", "description: exercise every section\nlaunchs: []\n", "did you mean"),
])
def test_validation_warnings(contracts, old, new, needle):
    text = mutate(old, new)
    find(text, "warning", needle, contracts)
    assert compile_(text, contracts).ok


def test_structure_only_without_contracts():
    """Without a workspace the compiler still validates structure but cannot cross-check names."""
    text = mutate("contracts: [radar_fusion, brake_ctrl]", "contracts: [whatever]")
    r = compile_scenario(text)
    assert r.ok, [d.to_dict() for d in r.diagnostics]


def test_yaml_errors_and_non_mapping():
    assert compile_scenario("scenario: [x\n").ok is False
    r = compile_scenario("- a\n")
    assert not r.ok and "must be a YAML mapping" in r.diagnostics[0].message


def test_example_scenarios_compile_against_example_contracts(example_ws):
    names = {s.name for s in example_ws.scenarios()}
    assert {"nominal", "priority_inversion", "priority_fixed", "clamp_bug", "protocol_skip_init",
            "stubbed_brake", "fault_injection", "priority_overcorrected"} <= names
    pi = example_ws.scenario("priority_inversion").result.model
    assert [l["component"] for l in pi["launch"]] == ["brake_ctrl", "fusion", "radar", "cpu_hog"]
    assert pi["launch"][1]["args"] == ["-p", "10"] and pi["launch"][3]["observe"] is False
    assert {"kind": "no_violation", "rule": "timing.reply_within", "message": "BRAKE_REQ", "value": None} in pi["expect"]
    fixed = example_ws.scenario("priority_fixed").result.model
    assert fixed["launch"][1]["args"] == ["-p", "32"]
    over = example_ws.scenario("priority_overcorrected").result.model
    assert over["launch"][1]["args"] == ["-p", "40"]
    assert {"kind": "no_violation", "rule": "timing.reply_within", "message": "RADAR_FRAME", "value": None} in over["expect"]
    stub = example_ws.scenario("stubbed_brake").result.model
    assert stub["stubs"] == ["trace_demo/brake_ctrl"]
    assert "brake_ctrl" not in [l["component"] for l in stub["launch"]]
    fi = example_ws.scenario("fault_injection").result.model
    assert fi["faults"][0] == {"at_ms": 2000, "kind": "delay_us", "service": "trace_demo/brake_ctrl",
                               "message": "BRAKE_REQ", "value": 7000, "count": 1, "field": None}
    assert {"kind": "violation", "rule": "timing.reply_within", "message": "BRAKE_REQ", "value": None} in fi["expect"]
    clamp = example_ws.scenario("clamp_bug").result.model
    assert clamp["launch"][1]["args"] == ["-p", "22", "--clamp-bug"]
    skip = example_ws.scenario("protocol_skip_init").result.model
    assert skip["launch"][1]["args"] == ["-p", "22", "--skip-init"]
    for s in example_ws.scenarios():
        assert all(l["path"] == f"/tmp/trace/{l['component']}" for l in s.result.model["launch"])
