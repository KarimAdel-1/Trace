"""Regression generation and the standalone HTML evidence report."""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest
import yaml

from conftest import make_events
from trace_qnx.regress import RegressionError, default_name, make_regression, replay_horizon_ns
from trace_qnx.report import render_html
from trace_qnx.report.html import group_violations, latency_stats
from trace_qnx.scenario import compile_scenario
from trace_qnx.verdict import evaluate

RUN_ID = "priority_inversion-20261209-101500-beef"


@pytest.fixture
def pi(example_ws):
    entry = example_ws.scenario("priority_inversion")
    text = example_ws.read_text(entry.path)
    run = {"run_id": RUN_ID, "scenario": "priority_inversion", "target": "10.0.2.15:7878", "simulated": False,
           "scenario_yaml": text, "started_at": "2026-12-09T10:15:00.000Z", "finished_at": "2026-12-09T10:15:05.000Z",
           "target_info": {"agent": "trace-agent", "version": "0.1.0", "os": "QNX", "release": "8.0.0",
                           "arch": "x86_64", "hostname": "qnx-test"},
           "meta": {"deadlines_us": {"BRAKE_REQ": 5000, "RADAR_FRAME": 2000}}}
    return entry, text, run


# ---------------------------------------------------------------------------- regression

def test_regression_round_trip(pi, example_ws):
    entry, text, run = pi
    events = make_events(RUN_ID)
    name, out = make_regression(run, events, text)
    assert name == "regress_priority_inversion_beef" == default_name("priority_inversion", RUN_ID)

    # A header comment links the run id and the violation seqs.
    viol_seqs = [e["seq"] for e in events if e["kind"] == "violation"]
    header = "\n".join(l for l in out.splitlines() if l.startswith("#"))
    assert RUN_ID in header and all(str(s) in header for s in viol_seqs)

    # Valid YAML that compiles against the workspace contracts.
    result = compile_scenario(out, contracts=example_ws.contract_models())
    assert result.ok, [d.to_dict() for d in result.diagnostics]
    model, original = result.model, entry.result.model
    for key in ("contracts", "launch", "stubs", "faults", "marks", "duration_ms", "trace"):
        assert model[key] == original[key], key

    # It fails on the recorded evidence (defect present) and passes on clean evidence (fixed).
    assert evaluate(model, events)["passed"] is False
    clean = [e for e in make_events(RUN_ID, slow_seq=None) if e["kind"] != "violation"]
    assert evaluate(model, clean)["passed"] is True


def test_regression_negates_each_violated_rule_once(pi):
    _, text, run = pi
    no_expect = re.sub(r"(?s)expect:.*", "", text)
    _, out = make_regression(run, make_events(RUN_ID), no_expect)
    expect = yaml.safe_load(out)["expect"]
    assert {"no_violation": "prio.min", "message": "BRAKE_REQ"} in expect
    assert {"no_violation": "timing.reply_within", "message": "BRAKE_REQ"} in expect
    assert len(expect) == 2


def test_deliberately_provoked_violations_are_not_negated(example_ws):
    entry = example_ws.scenario("fault_injection")
    text = example_ws.read_text(entry.path)
    run = {"run_id": "fault_injection-20261209-000000-0001", "scenario": "fault_injection"}
    events = make_events(run["run_id"])            # contains timing.reply_within and prio.min
    _, out = make_regression(run, events, text)
    expect = yaml.safe_load(out)["expect"]
    assert {"violation": "timing.reply_within", "message": "BRAKE_REQ"} in expect
    assert {"no_violation": "timing.reply_within", "message": "BRAKE_REQ"} not in expect
    assert {"no_violation": "prio.min", "message": "BRAKE_REQ"} in expect


def test_replay_inputs_are_offered_commented_out(pi):
    _, text, run = pi
    events = make_events(RUN_ID)
    _, out = make_regression(run, events, text)
    assert yaml.safe_load(out)["sends"] == []        # opt-in: nothing is replayed by default
    replay = [l for l in out.splitlines() if l.startswith("#  - {at_us:")]
    assert replay, out
    horizon = replay_horizon_ns(events)
    radar = [e for e in events if e["kind"] == "msg" and e["src"]["comp"] == "radar" and e["t_ns"] <= horizon]
    assert len(replay) == len(radar)
    first = radar[0]
    assert f"at_us: {first['t_ns'] // 1000}," in replay[0] and first["payload_hex"] in replay[0]
    # fusion forwards work to brake_ctrl: it is relaunched, never replayed
    assert not any("trace_demo/brake_ctrl" in l for l in replay)

    # Opting in (uncomment, switch the key) gives a valid scenario with replay sends.
    opted = out.replace("sends: []", "sends:").replace("#  - {at_us:", "  - {at_us:")
    model = compile_scenario(opted).model
    assert len(model["sends"]) == len(radar) and model["sends"][0]["service"] == "trace_demo/fusion"


def test_existing_sends_are_kept(pi):
    _, text, run = pi
    with_sends = text.replace("stubs: []", "stubs: []\nsends:\n  - {at_us: 1000, service: trace_demo/fusion, "
                                           "payload_hex: \"0110000001000000\"}")
    _, out = make_regression(run, make_events(RUN_ID), with_sends)
    assert yaml.safe_load(out)["sends"] == [{"at_us": 1000, "service": "trace_demo/fusion",
                                             "payload_hex": "0110000001000000"}]


def test_regression_errors(pi):
    _, text, run = pi
    clean = [e for e in make_events(RUN_ID, slow_seq=None) if e["kind"] != "violation"]
    with pytest.raises(RegressionError, match="no violations"):
        make_regression(run, clean, text)
    with pytest.raises(RegressionError, match="does not compile"):
        make_regression(run, make_events(RUN_ID), "scenario: [broken\n")
    with pytest.raises(RegressionError, match="invalid regression name"):
        make_regression(run, make_events(RUN_ID), text, name="bad name")
    name, _ = make_regression(run, make_events(RUN_ID), text, name="my_regression")
    assert name == "my_regression"


# ---------------------------------------------------------------------------- report

class _Anchors(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.hrefs: list[str] = []
        self.external: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if tag == "a" and a.get("href", "").startswith("#"):
            self.hrefs.append(a["href"][1:])
        for key in ("src", "href"):
            if a.get(key, "").startswith(("http:", "https:", "//")):
                self.external.append(a[key])


def _render(run, events, ai=None):
    verdict = evaluate(compile_scenario(run["scenario_yaml"]).model, events)
    return render_html(run, events, verdict, ai), verdict


def test_report_structure_and_evidence_links(pi):
    _, _, run = pi
    events = make_events(RUN_ID)
    html, verdict = _render(run, events)
    assert html.lstrip().startswith("<!DOCTYPE html>") and html.rstrip().endswith("</html>")
    parser = _Anchors()
    parser.feed(html)
    assert parser.external == []                               # standalone: nothing fetched
    assert "<link" not in html and "<script src" not in html and "<style>" in html
    missing = [h for h in parser.hrefs if h not in parser.ids]
    assert missing == [], missing                              # every evidence link resolves
    assert {f"seq-{e['seq']}" for e in events} <= parser.ids  # every event has an anchor
    for exp in verdict["expectations"]:
        for s in exp["evidence"][:12]:
            assert f'href="#seq-{s}"' in html

    # header and verdict
    assert "qnx-test" in html and "8.0.0" in html and "10.0.2.15:7878" in html and "FAIL" in html
    assert "SIMULATED" not in html                            # real target: no watermark
    # violations: expected/observed and the decoded payload of the evidence
    assert "timing.reply_within" in html and "&lt;= 5000 us" in html and "7200 us" in html
    assert "decel_mps2" in html and "<svg" in html and "BRAKE_REQ deadline" in html


def test_report_marks_simulated_runs(pi):
    _, _, run = pi
    run = dict(run, simulated=True)
    html, _ = _render(run, make_events(RUN_ID, simulated=True))
    assert html.count("SIMULATED") >= 2 and 'class="watermark"' in html


def test_report_escapes_untrusted_text(pi):
    _, _, run = pi
    events = make_events(RUN_ID)
    for e in events:
        if e["kind"] == "violation":
            e["message"] = "<script>alert(1)</script>"
    html, _ = _render(run, events)
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_report_ai_section_is_labelled_and_separate(pi):
    _, _, run = pi
    ai = [{"id": 1, "run_id": RUN_ID, "kind": "explain", "created_at": "2026-12-09T10:20:00Z",
           "payload": {"model": "gpt-test", "summary": "fusion runs below the hog",
                       "hypotheses": [{"text": "priority inheritance runs brake_ctrl at 10",
                                       "confidence": "high", "evidence": [12, 14]}],
                       "next_steps": ["run fusion at priority 40"], "disclaimer": "AI output; verify."}}]
    html, _ = _render(run, make_events(RUN_ID), ai)
    assert "AI-generated hypothesis — not evidence" in html
    ai_part = html[html.index('class="ai"'):]
    assert "priority inheritance runs brake_ctrl at 10" in ai_part and 'href="#seq-12"' in ai_part
    assert html.index('class="ai"') > html.index("Reply latency")    # after all evidence sections
    plain, _ = _render(run, make_events(RUN_ID))
    assert "not evidence" not in plain


def test_report_groups_repeated_violations(pi):
    _, _, run = pi
    events = make_events(RUN_ID, n=6)
    extra = []
    seq = events[-1]["seq"]
    for i in range(40):                       # a flood of one rule must not hide another
        seq += 1
        extra.append({"seq": seq, "t_ns": 300_000_000 + i, "kind": "violation", "run_id": RUN_ID,
                      "simulated": False, "rule": "prio.min", "severity": "error",
                      "service": "trace_demo/brake_ctrl", "msg_id": "BRAKE_REQ", "expected": ">= 15",
                      "observed": "10", "message": "low prio", "evidence": [7]})
    events = events + extra
    groups = group_violations(events)
    assert [(g["rule"], g["count"]) for g in groups] == [("prio.min", 41), ("timing.reply_within", 1)]
    html, _ = _render(run, events)
    assert html.count('<article class="violation') == 3 + 1
    assert "38 more identical-rule violations" in html


def test_latency_stats():
    stats = {s["msg_id"]: s for s in latency_stats(make_events(), {"BRAKE_REQ": 5000})}
    brake = stats["BRAKE_REQ"]
    assert brake["count"] == 6 and brake["over"] == 1 and brake["max_ns"] == 7_200_000
    assert brake["deadline_us"] == 5000 and brake["min_ns"] <= brake["p50_ns"] <= brake["p95_ns"] <= brake["max_ns"]
    assert stats["RADAR_FRAME"]["deadline_us"] is None and stats["RADAR_FRAME"]["count"] == 6


def test_report_without_verdict_or_events():
    html = render_html({"run_id": "r", "scenario": "s", "target": "sim"}, [], None)
    assert "No verdict has been computed" in html and "No contract violations" in html
