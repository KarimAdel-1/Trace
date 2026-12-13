"""trace demo: the recording in the package opens as a workspace, and its runs are real QNX runs."""

from __future__ import annotations

import pytest

from trace_qnx import demo, fix, tune, why
from trace_qnx.server.api import TraceApi
from trace_qnx.server.runs import RunManager


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    return demo.unpack(tmp_path_factory.mktemp("demo"))


def test_every_recorded_run_came_from_qnx(recorded):
    ws, rec = recorded
    runs = ws.store.list_runs()
    assert len(runs) == len(rec["runs"]) >= 40
    for r in runs:
        assert r["simulated"] is False and r["finished_at"]
        assert ws.store.get_run(r["run_id"])["target_info"]["os"] == "QNX"


def test_every_run_behind_a_tune_or_fix_is_included(recorded):
    ws, _ = recorded
    ids = {r["run_id"] for r in ws.store.list_runs()}
    for t in tune.list_tunes(ws):
        assert {x["run_id"] for p in t["points"] for x in p["trials"]} <= ids
    outcomes = set()
    for f in fix.list_fixes(ws):
        outcomes.add(f["outcome"])
        assert {t["run_id"] for x in [{"trials": f["baseline"]}, *f["experiments"]] for t in x["trials"]} <= ids
    assert outcomes == {"fixed", "no_priority_fix"}


def test_late_replies_are_explained_without_the_kernel_trace(recorded):
    ws, _ = recorded
    doc = next(f for f in fix.list_fixes(ws) if f["scenario"] == "priority_inversion")
    run = ws.store.get_run(doc["baseline"][0]["run_id"])
    events = ws.store.get_events(run["run_id"])
    assert why.available(ws, run)
    groups = why.summarize(ws, run, events)
    assert any(g["process"] == "cpu_hog" for g in groups)
    assert why.explain(ws, run, events, groups[0]["example_seq"])["lanes"]["threads"]
    with pytest.raises(why.WhyError, match="no explanation"):
        why.explain(ws, run, events, 1)


def test_studio_is_told_that_these_are_recordings(recorded, example_ws):
    ws, rec = recorded
    status = TraceApi(ws, RunManager(ws)).status().body
    assert status["recorded"] == rec["note"]
    assert [t["id"] for t in status["targets"]] == ["sim"]      # the QNX target they ran on is not here
    assert demo.note(example_ws) is None
    assert fix.load(ws, rec["start"].removeprefix("fix/")) is not None


def test_a_damaged_recording_is_reported(tmp_path):
    bad = tmp_path / "x.gz"
    bad.write_bytes(b"nope")
    with pytest.raises(demo.DemoError, match="cannot read"):
        demo.unpack(tmp_path / "ws", bad)
