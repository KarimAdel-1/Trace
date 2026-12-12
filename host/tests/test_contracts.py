"""Contract compiler: every diagnostic of PROTOCOL.md section 1, line numbers, KCT rendering."""

from __future__ import annotations

import struct

import pytest

from trace_qnx.contracts import compile_yaml, fmt_number, fmt_type, render_kct

# A clean contract; tests mutate one line at a time. Line numbers are 1-based and noted where used.
GOOD = """\
contract: demo
version: 1
service: acme/demo
description: Demo service
messages:
  - id: PING
    type: 0x3001
    size: 12
    reply: PONG
    reply_within_us: 1000
    min_sender_priority: 10
    fields:
      - {name: seq,   offset: 4, type: u32, monotonic: true}
      - {name: level, offset: 8, type: f32, range: [-1.5, 2.25]}
  - id: RESET
    type: 0x3002
    size: {min: 2, max: 64}
replies:
  - id: PONG
    type: 0x3081
    size: 8
    fields:
      - {name: status, offset: 2, type: u16, oneof: [0, 1, 7]}
      - {name: seq,    offset: 4, type: u32}
    stub: {status: 0, seq: "$request.seq"}
pulses:
  - {id: TICK, code: 5, period_us: 20000, jitter_us: 500}
protocol:
  initial: idle
  transitions:
    - {from: idle, on: PING, to: busy}
    - {from: busy, on: RESET, to: idle}
"""


def diags(text: str, level: str | None = None) -> list:
    result = compile_yaml(text)
    return [d for d in result.diagnostics if level is None or d.level == level]


def find(text: str, level: str, needle: str):
    hits = [d for d in diags(text, level) if needle.lower() in d.message.lower()]
    assert hits, f"no {level} containing {needle!r}: {[d.to_dict() for d in diags(text)]}"
    return hits[0]


def mutate(old: str, new: str) -> str:
    assert old in GOOD, old
    return GOOD.replace(old, new, 1)


def test_good_contract_compiles_without_diagnostics():
    result = compile_yaml(GOOD)
    assert result.ok and result.diagnostics == []
    m = result.model
    assert m["id"] == "demo" and m["service"] == "acme/demo" and m["version"] == 1
    ping = m["messages"][0]
    assert ping == {"id": "PING", "type": 0x3001, "size_min": 12, "size_max": 12, "reply": "PONG",
                    "reply_within_us": 1000, "min_sender_priority": 10, "fields": ping["fields"]}
    assert ping["fields"][1] == {"name": "level", "offset": 8, "type": "f32", "eq": None,
                                 "range": [-1.5, 2.25], "oneof": None, "monotonic": False}
    reset = m["messages"][1]
    assert (reset["size_min"], reset["size_max"], reset["reply"], reset["reply_within_us"]) == (2, 64, None, None)
    assert m["replies"][0]["stub"] == {"status": 0, "seq": "$request.seq"}
    assert m["pulses"] == [{"id": "TICK", "code": 5, "period_us": 20000, "jitter_us": 500}]
    # 'on' must stay a key (PyYAML's YAML 1.1 resolver would turn it into True)
    assert m["protocol"]["transitions"][0] == {"from": "idle", "on": "PING", "to": "busy"}


def test_kct_rendering_is_exact():
    kct = compile_yaml(GOOD).kct
    lines = [l for l in kct.splitlines() if l and not l.startswith("#")]
    assert lines == [
        "kct 1",
        "service acme/demo demo",
        "msg PING type 0x3001 size 12 12 reply PONG within_us 1000 min_prio 10",
        "field PING seq u32 4 monotonic",
        "field PING level f32 8 range -1.5 2.25",
        "msg RESET type 0x3002 size 2 64",
        "rmsg PONG type 0x3081 size 8 8",
        "field PONG status u16 2 oneof 0,1,7",
        "field PONG seq u32 4",
        "stub PONG status 0",
        "stub PONG seq $req.seq",
        "pulse TICK code 5 period_us 20000 jitter_us 500",
        "state initial idle",
        "trans idle PING busy",
        "trans busy RESET idle",
        "end",
    ]
    assert kct.endswith("end\n")


def test_render_kct_bundles_several_services_in_order():
    a = compile_yaml(GOOD).model
    b = compile_yaml(GOOD.replace("contract: demo", "contract: other").replace("acme/demo", "acme/other")).model
    text = render_kct([b, a])
    services = [l for l in text.splitlines() if l.startswith("service ")]
    assert services == ["service acme/other other", "service acme/demo demo"]
    assert text.count("\nend") == 2 and text.startswith("kct 1\n")


@pytest.mark.parametrize("value", [0.0, 9.81, -2e-7, 1.0 / 3.0, 3.4028234663852886e38, 1e300, 123456789.125])
def test_float_rendering_round_trips(value):
    text = fmt_number(value)
    assert float(text) == value
    assert " " not in text and "nan" not in text.lower()


def test_number_and_type_formatting():
    assert fmt_number(0.0) == "0" and fmt_number(5) == "5" and fmt_number(-3) == "-3"
    assert fmt_type(0x2001) == "0x2001" and fmt_type(0x1A) == "0x001a"
    with pytest.raises(TypeError):
        fmt_number(True)
    with pytest.raises(ValueError):
        fmt_number(float("inf"))


def test_f32_bound_survives_single_precision():
    """9.81 is stored as the nearest f32 by the engine; the KCT carries the exact decimal."""
    kct = compile_yaml(GOOD.replace("[-1.5, 2.25]", "[0.0, 9.81]")).kct
    assert "range 0 9.81" in kct
    assert struct.unpack("<f", struct.pack("<f", 9.81))[0] != 9.81  # why "as written" matters


def test_type_offset_for_messages_that_start_with_a_header():
    """Many projects put a magic number first, and number requests and replies separately."""
    text = """contract: arm
service: arm_ctrl
type_offset: 6
messages:
  - {id: MOVE, type: 1, size: 12, reply: ACK, reply_within_us: 1000}
replies:
  - {id: ACK, type: 1, size: 12}
"""
    result = compile_yaml(text)
    assert result.ok and not result.diagnostics          # no _IO_* warning: offset 0 is not the type
    assert "service arm_ctrl arm type_at 6\n" in result.kct
    short = compile_yaml(text.replace("type: 1, size: 12}", "type: 1, size: 7}"))
    assert "size of 'ACK' (7) is smaller than the 2-byte type at offset 6" in [d.message for d in short.diagnostics]
    assert not compile_yaml(text.replace("type_offset: 6", "type_offset: 63")).ok
    assert "type_at" not in compile_yaml(GOOD).kct


# ---------------------------------------------------------------------------- errors (PROTOCOL 1)

@pytest.mark.parametrize("old, new, needle, line", [
    # duplicate ids (message vs reply) and duplicate types
    ("  - id: RESET\n", "  - id: PING\n", "duplicate id 'PING'", 15),
    ("    type: 0x3002\n", "    type: 0x3001\n", "duplicate type 0x3001", 16),
    # field outside the message size
    ("{name: level, offset: 8, type: f32", "{name: level, offset: 10, type: f32", "outside 'PING'", 14),
    # overlapping fields
    ("{name: level, offset: 8, type: f32", "{name: level, offset: 6, type: f32", "overlaps field 'seq'", 14),
    # unknown reply id
    ("    reply: PONG\n", "    reply: PANG\n", "unknown reply id 'PANG'", 9),
    # range lo > hi
    ("[-1.5, 2.25]", "[3.0, 2.25]", "lo 3.0 > hi 2.25", 14),
    # stub refers to an unknown field (reply side and request side)
    ('stub: {status: 0, seq: "$request.seq"}', 'stub: {stat: 0, seq: "$request.seq"}', "unknown field 'stat'", 25),
    ('stub: {status: 0, seq: "$request.seq"}', 'stub: {status: 0, seq: "$request.sequence"}',
     "$request.sequence", 25),
    ('stub: {status: 0, seq: "$request.seq"}', 'stub: {status: 0, seq: "$req.seq"}', "invalid", 25),
    # transition on unknown message, and on a reply
    ("{from: busy, on: RESET, to: idle}", "{from: busy, on: REBOOT, to: idle}", "unknown message 'REBOOT'", 32),
    ("{from: busy, on: RESET, to: idle}", "{from: busy, on: PONG, to: idle}", "it is a reply", 32),
    # type not u16
    ("    type: 0x3001\n", "    type: 0x13001\n", "not a u16", 7),
    ("    type: 0x3001\n", "    type: -4\n", "not a u16", 7),
    ("    type: 0x3001\n", "    type: ping\n", "not a u16", 7),
    # unknown field type, missing required keys, bad ids
    ("type: u32, monotonic", "type: u24, monotonic", "unknown field type 'u24'", 13),
    ("contract: demo\n", "contract: Demo-1\n", "[a-z0-9_]+", 1),
    ("  - id: RESET\n", "  - id: reset\n", "[A-Z0-9_]+", 15),
    ("    size: 12\n", "    size: 1\n", "smaller than the 2-byte type header", 8),
    ("    size: {min: 2, max: 64}\n", "    size: {min: 65, max: 64}\n", "min 65 is greater than max 64", 17),
    ("    min_sender_priority: 10\n", "    min_sender_priority: 256\n", "<= 255", 11),
    # pulse codes are signed 8-bit on QNX: beyond 127 cannot be encoded at all
    ("{id: TICK, code: 5,", "{id: TICK, code: 200,", "must be <= 127", 27),
    ("{name: status, offset: 2, type: u16, oneof: [0, 1, 7]}", "{name: status, offset: 2, type: u16, oneof: []}",
     "non-empty list", 23),
    ("{name: seq,   offset: 4, type: u32, monotonic: true}",
     "{name: seq,   offset: 4, type: u32, monotonic: true, eq: 3}", "both eq and monotonic", 13),
    ("    - {from: busy, on: RESET, to: idle}\n",
     "    - {from: busy, on: RESET, to: idle}\n    - {from: busy, on: RESET, to: busy}\n", "nondeterministic", 33),
    ("  - {id: TICK, code: 5, period_us: 20000, jitter_us: 500}\n",
     "  - {id: TICK, code: 5, period_us: 20000, jitter_us: 500}\n  - {id: TOCK, code: 5}\n",
     "duplicate pulse code 5", 28),
])
def test_errors_are_reported_on_the_right_line(old, new, needle, line):
    d = find(mutate(old, new), "error", needle)
    assert d.line == line, d.to_dict()
    result = compile_yaml(mutate(old, new))
    assert result.ok is False and result.kct == ""


# ---------------------------------------------------------------------------- warnings (PROTOCOL 1)

@pytest.mark.parametrize("old, new, needle, line", [
    ("    type: 0x3002\n", "    type: 0x01ff\n", "_IO_", 16),
    ("    reply_within_us: 1000\n", "", "no reply_within_us", 9),
    ("    - {from: busy, on: RESET, to: idle}\n", "", "'RESET' is never reachable", 15),
    ("{id: TICK, code: 5,", "{id: TICK, code: -3,", "outside _PULSE_CODE_MINAVAIL", 27),
    ("    min_sender_priority: 10\n", "    min_sender_prio: 10\n", "did you mean 'min_sender_priority'", 11),
    ("[-1.5, 2.25]", "[-1.5, 1e40]", "", 14),  # f32 cannot hold 1e40: never an error, only a hint
])
def test_warnings_do_not_fail_compilation(old, new, needle, line):
    text = mutate(old, new)
    result = compile_yaml(text)
    assert result.ok, [d.to_dict() for d in result.diagnostics]
    warnings = [d for d in result.diagnostics if d.level == "warning" and needle.lower() in d.message.lower()]
    if needle:
        assert warnings and warnings[0].line == line, [d.to_dict() for d in result.diagnostics]


def test_unreachable_state_and_unused_reply_warn():
    text = mutate("    - {from: busy, on: RESET, to: idle}\n",
                  "    - {from: busy, on: RESET, to: idle}\n    - {from: lost, on: RESET, to: idle}\n")
    find(text, "warning", "state 'lost' is unreachable")
    text = GOOD.replace("    reply: PONG\n", "").replace("    reply_within_us: 1000\n", "")
    find(text, "warning", "reply 'PONG' is never used")


def test_every_problem_is_reported_in_one_pass():
    text = (GOOD.replace("    reply: PONG\n", "    reply: PANG\n")
                .replace("[-1.5, 2.25]", "[3.0, 2.25]")
                .replace("    type: 0x3002\n", "    type: 0x3001\n"))
    errors = diags(text, "error")
    assert len(errors) >= 3
    assert [d.line for d in errors] == sorted(d.line for d in errors)


def test_yaml_syntax_errors_carry_a_line():
    d = diags("contract: demo\nmessages:\n  - id: [unclosed\n", "error")
    assert d and d[0].line in (3, 4) and "YAML syntax error" in d[0].message
    assert compile_yaml("").ok is False
    assert compile_yaml("- just\n- a list\n").diagnostics[0].message.startswith("a contract file must be")


def test_duplicate_yaml_keys_are_errors():
    d = find(GOOD.replace("version: 1\n", "version: 1\nversion: 2\n"), "error", "duplicate key 'version'")
    assert d.line == 3


def test_diagnostic_format_and_dict():
    d = find(mutate("    reply: PONG\n", "    reply: PANG\n"), "error", "PANG")
    assert d.to_dict() == {"level": "error", "line": 9, "message": d.message}
    assert d.format("contracts/demo.yaml").startswith("contracts/demo.yaml:9: error: ")


def test_protocol_is_optional_and_any_order_is_legal():
    head = GOOD.split("protocol:")[0]
    result = compile_yaml(head)
    assert result.ok and result.model["protocol"] is None
    assert "state initial" not in result.kct and "trans " not in result.kct


def test_example_contracts_match_architecture_section_5(example_ws):
    fusion = example_ws.contract("radar_fusion").result.model
    brake = example_ws.contract("brake_ctrl").result.model
    assert fusion["service"] == "trace_demo/fusion" and brake["service"] == "trace_demo/brake_ctrl"
    rf = fusion["messages"][0]
    assert (rf["id"], rf["type"], rf["size_min"], rf["reply"], rf["reply_within_us"]) == \
        ("RADAR_FRAME", 0x1001, 16, "RADAR_ACK", 2000)
    assert fusion["replies"][0]["type"] == 0x1081
    assert fusion["pulses"] == [{"id": "SENSOR_TICK", "code": 1, "period_us": 10000, "jitter_us": 2000}]
    msgs = {m["id"]: m for m in brake["messages"]}
    assert msgs["BRAKE_INIT"]["type"] == 0x2000 and msgs["BRAKE_INIT"]["fields"][0]["eq"] == 1
    req = msgs["BRAKE_REQ"]
    assert (req["type"], req["size_min"], req["reply_within_us"], req["min_sender_priority"]) == (0x2001, 16, 5000, 15)
    by_name = {f["name"]: f for f in req["fields"]}
    assert by_name["seq"]["monotonic"] and by_name["decel_mps2"]["range"] == [0.0, 9.81]
    assert brake["replies"][0]["fields"][0]["oneof"] == [0, 1]
    assert brake["protocol"] == {"initial": "idle", "transitions": [
        {"from": "idle", "on": "BRAKE_INIT", "to": "armed"}, {"from": "armed", "on": "BRAKE_REQ", "to": "armed"}]}


def test_a_reply_no_request_expects_still_gives_a_contract_the_engine_loads():
    text = """contract: demo
version: 1
service: a/demo
messages:
  - {id: PING, type: 0x3001, size: 8, reply: PONG, reply_within_us: 1000, fields: [{name: seq, offset: 4, type: u32}]}
replies:
  - {id: PONG, type: 0x3081, size: 8, fields: [{name: seq, offset: 4, type: u32}], stub: {seq: "$request.seq"}}
  - {id: FAILED, type: 0x3082, size: 8, fields: [{name: seq, offset: 4, type: u32}], stub: {seq: "$request.seq"}}
"""
    result = compile_yaml(text)
    assert result.ok and any("FAILED" in d.message for d in result.diagnostics)
    assert "stub PONG seq $req.seq" in result.kct
    assert "rmsg FAILED" in result.kct and "stub FAILED" not in result.kct
