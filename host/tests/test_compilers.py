"""Contract and scenario compilers against the normative examples in PROTOCOL.md."""

from __future__ import annotations

import re

import pytest

from conftest import PROTOCOL_MD
from trace_qnx.contracts import compile_yaml
from trace_qnx.scenario import compile_scenario


def _blocks() -> list[str]:
    return [b for _, b in re.findall(r"```(\w*)\n(.*?)```", PROTOCOL_MD.read_text(encoding="utf-8"), re.S)]


def _tokens(text: str) -> list[list[str]]:
    """Significant lines as token lists (comments and blank lines are not significant in KCT/KST)."""
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line.split())
    return out


def test_protocol_contract_example_compiles_to_the_documented_kct():
    blocks = _blocks()
    yaml_text, kct_example = blocks[0], blocks[2]
    result = compile_yaml(yaml_text)
    assert result.ok, [d.to_dict() for d in result.diagnostics]
    assert result.diagnostics == []
    assert _tokens(result.kct) == _tokens(kct_example)


def test_protocol_scenario_example_compiles_to_kst():
    result = compile_scenario(_blocks()[3])
    assert result.ok, [d.to_dict() for d in result.diagnostics]
    toks = _tokens(result.kst)
    assert toks[0] == ["kst", "1"] and toks[-1] == ["end"]
    assert ["launch", "brake_ctrl", "20", "1", "/tmp/trace/brake_ctrl"] in toks
    assert ["launch", "cpu_hog", "-", "0", "/tmp/trace/cpu_hog", "-p", "30", "-b", "8", "-i", "500"] in toks
    assert ["fault", "2000", "delay_us", "trace_demo/brake_ctrl", "BRAKE_REQ", "7000", "1"] in toks
    assert ["expect", "max_latency_us", "BRAKE_REQ", "5000"] in toks
    model = result.model
    assert model["duration_ms"] == 5000 and model["trace"] is True
    assert model["expect"][0]["kind"] == "no_violation"


BASE = """contract: demo
version: 1
service: a/demo
messages:
  - id: PING
    type: 0x3001
    size: 8
    reply: PONG
    reply_within_us: 1000
    fields:
      - {name: seq, offset: 4, type: u32}
replies:
  - id: PONG
    type: 0x3081
    size: 8
"""


@pytest.mark.parametrize("mutation, level, needle", [
    (("offset: 4, type: u32", "offset: 6, type: u32"), "error", "outside"),
    (("replies:\n", "  - {id: PING2, type: 0x3001, size: 8}\nreplies:\n"), "error", "duplicate type"),
    (("reply: PONG", "reply: NOPE"), "error", "NOPE"),
    (("type: 0x3001", "type: 0x0100"), "warning", "_IO_"),
    (("    reply_within_us: 1000\n", ""), "warning", "reply_within_us"),
])
def test_contract_diagnostics_are_line_anchored(mutation, level, needle):
    result = compile_yaml(BASE.replace(*mutation))
    hits = [d for d in result.diagnostics if d.level == level and needle.lower() in d.message.lower()]
    assert hits, [d.to_dict() for d in result.diagnostics]
    assert hits[0].line is not None and hits[0].line > 0
    assert result.ok is (level == "warning")


def test_example_workspace_compiles_cleanly(example_ws):
    contracts = example_ws.contracts()
    scenarios = example_ws.scenarios()
    assert {c.id for c in contracts} == {"brake_ctrl", "radar_fusion"}
    assert len(scenarios) >= 7
    for entry in [*contracts, *scenarios]:
        assert entry.result.ok, (entry.path, [d.to_dict() for d in entry.result.diagnostics])
    bundle = example_ws.bundle_kct(["radar_fusion", "brake_ctrl"])
    assert bundle.count("\nservice ") == 2 and bundle.rstrip().endswith("end")
