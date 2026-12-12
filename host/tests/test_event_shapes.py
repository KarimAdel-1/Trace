"""Evidence events are field-for-field identical between the target and the simulator.

Engine kinds (msg, reply, pulse, violation) are produced by the real C engine (compiled with
zig cc from target/engine) and compared key-for-key, in order, with the simulator's events.
Agent-side kinds are checked against the canonical key sequences that trace-agent writes in
target/agent/run.c (kept in sync by hand; see AGENT_SHAPES).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import PROJECT_DIR
from trace_qnx.runner import execute_run

COMMON = ["seq", "t_ns", "kind", "run_id", "simulated"]

# Key order exactly as target/agent/run.c emits it. Optional keys are listed in position;
# an event matches if its keys equal this list with some optional keys removed.
AGENT_SHAPES: dict[str, tuple[list[str], set[str]]] = {
    "run_start": (COMMON + ["scenario", "target", "contracts"], set()),
    "component": (COMMON + ["comp", "pid", "state", "priority", "exit_status", "signal"],
                  {"priority", "exit_status", "signal"}),
    "fault": (COMMON + ["fault_kind", "service", "msg_id", "value", "corr", "field"], {"corr", "field"}),
    "stub_reply": (COMMON + ["service", "msg_id", "corr", "payload_hex"], set()),
    "mark": (COMMON + ["label"], set()),
    "trace": (COMMON + ["state", "path", "nbytes"], {"nbytes"}),
    "log": (COMMON + ["level", "text"], set()),
    "run_end": (COMMON + ["reason", "stats"], set()),
}
RUN_END_STATS = ["msgs", "replies", "pulses", "violations", "violations_error", "violations_warning",
                 "max_latency_ns", "records_lost"]
TARGET_INFO = ["agent", "version", "os", "release", "arch", "hostname"]


def _matches(keys: list[str], canonical: list[str], optional: set[str]) -> bool:
    """``keys`` is ``canonical`` in the same order with only optional keys left out."""
    present = set(keys)
    return (present <= set(canonical)
            and keys == [k for k in canonical if k in present]
            and all(k in present or k in optional for k in canonical))


@pytest.fixture(scope="module")
def sim_events(tmp_path_factory):
    """Events from simulator runs that together cover every event kind and violation variant."""
    import shutil as _sh
    from conftest import EXAMPLES_DIR
    from trace_qnx.workspace import Workspace
    root = tmp_path_factory.mktemp("shapes") / "ws"
    _sh.copytree(EXAMPLES_DIR, root, ignore=_sh.ignore_patterns(".trace", "regressions"))
    ws = Workspace(root)
    os.environ["TRACE_SIM_SPEED"] = "100"
    try:
        events = []
        for name in ("priority_inversion", "clamp_bug", "stubbed_brake", "fault_injection"):
            events += ws.store.get_events(execute_run(ws, name, "sim"))
    finally:
        os.environ.pop("TRACE_SIM_SPEED", None)
    return events


def test_agent_side_kinds_match_trc_agent(sim_events):
    seen = set()
    for ev in sim_events:
        kind = ev["kind"]
        if kind not in AGENT_SHAPES:
            continue
        seen.add(kind)
        canonical, optional = AGENT_SHAPES[kind]
        assert _matches(list(ev), canonical, optional), (kind, list(ev))
        if kind == "run_end":
            assert list(ev["stats"]) == RUN_END_STATS
        if kind == "run_start":
            assert list(ev["target"])[:len(TARGET_INFO)] == TARGET_INFO
    assert seen == set(AGENT_SHAPES)


def _zig() -> str | None:
    found = shutil.which("zig")
    if found:
        return found
    pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if pkgs.is_dir():
        for hit in pkgs.rglob("zig.exe"):
            return str(hit)
    return None


@pytest.fixture(scope="module")
def engine_events(tmp_path_factory):
    zig = _zig()
    if zig is None:
        pytest.skip("zig is not installed; cannot build the C engine on the host")
    engine = PROJECT_DIR / "target" / "engine"
    out = tmp_path_factory.mktemp("engine")
    exe = out / ("emit_samples.exe" if os.name == "nt" else "emit_samples")
    srcs = [str(p) for p in sorted((engine / "src").glob("*.c"))] + [str(engine / "tools" / "emit_samples.c")]
    subprocess.run([zig, "cc", "-std=c99", "-O1", "-I", str(engine / "include"), "-I", str(engine / "src"),
                    "-o", str(exe), *srcs], check=True, capture_output=True, timeout=300)
    from trace_qnx.workspace import Workspace
    from conftest import EXAMPLES_DIR
    kct = out / "bundle.kct"
    kct.write_text(Workspace(EXAMPLES_DIR).bundle_kct(["radar_fusion", "brake_ctrl"]), encoding="utf-8")
    proc = subprocess.run([str(exe), str(kct)], check=True, capture_output=True, timeout=60, text=True)
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def _sig(ev: dict) -> tuple:
    keys = tuple(ev)
    nested = tuple((k, tuple(ev[k])) for k in ("src", "dst") if isinstance(ev.get(k), dict))
    return keys, nested


def test_engine_kinds_match_the_c_engine(engine_events, sim_events):
    c_rules = {e["rule"] for e in engine_events if e["kind"] == "violation"}
    # The violation variants the demo scenarios produce must be among the engine's samples.
    assert {"prio.min", "field.range", "timing.reply_within", "timing.no_reply"} <= c_rules
    sim_sigs = {(e["kind"], e.get("rule")): set() for e in sim_events}
    for e in sim_events:
        sim_sigs[(e["kind"], e.get("rule"))].add(_sig(e))
    compared = 0
    for ev in engine_events:
        assert ev["simulated"] is False
        key = (ev["kind"], ev.get("rule"))
        if key not in sim_sigs:
            continue          # e.g. timing.no_reply does not occur in the demo scenarios
        assert _sig(ev) in sim_sigs[key], (key, _sig(ev), sim_sigs[key])
        compared += 1
    kinds = {e["kind"] for e in engine_events}
    assert {"msg", "reply", "pulse", "violation"} <= kinds
    assert compared >= 6


def _reply_direction(events: list[dict]) -> set[bool]:
    """For every paired reply: does it travel server -> client (src = request's dst)?"""
    # Keyed by run as well: the simulator fixture concatenates several runs and corr restarts.
    msgs = {(e["run_id"], e["corr"]): e for e in events if e["kind"] == "msg"}
    out = set()
    for e in events:
        if e["kind"] == "reply" and (e["run_id"], e["corr"]) in msgs:
            m = msgs[(e["run_id"], e["corr"])]
            out.add(e["src"]["comp"] == m["dst"]["comp"] and e["dst"]["comp"] == m["src"]["comp"])
    return out


def test_reply_direction_and_null_latency_agree(engine_events, sim_events):
    assert _reply_direction(engine_events) == {True}
    assert _reply_direction(sim_events) == {True}
    for ev in sim_events:
        if ev["kind"] == "reply":
            assert ev["latency_ns"] is None or (isinstance(ev["latency_ns"], int) and ev["latency_ns"] >= 0)
