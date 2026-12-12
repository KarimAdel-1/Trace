"""Turn a failing run into a deterministic regression scenario.

The regression keeps the original contracts, launch set, stubs, faults, marks and sends, so the
defect is reproduced exactly as recorded. Its ``expect`` list keeps the original expectations and
adds ``no_violation <rule> <msg>`` for every rule/message pair that was violated, so it FAILS
while the defect is present and PASSES once it is fixed.

Inputs that reached contracted services from *pure sources* (components that only send, such as
``radar``, or external clients) are reconstructed as ``sends`` with the recorded timing and bytes,
from run start until every distinct (rule, message) violation had occurred at least once.
They are emitted commented out: replaying them while the source still runs would double the
traffic, so a developer opts in by uncommenting them and removing the source from ``launch``.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from trace_qnx.scenario import compile_scenario

MAX_REPLAY_SENDS = 256                # keep the latest inputs before the horizon beyond this
_PLAIN_SCALAR_RE = re.compile(r"^[A-Za-z0-9_./*-]+$")
_YAML_RESERVED = {"y", "n", "yes", "no", "on", "off", "true", "false", "null", "~"}


class RegressionError(Exception):
    pass


def _short_id(run_id: str) -> str:
    tail = run_id.rsplit("-", 1)[-1]
    return tail if re.fullmatch(r"[0-9a-fA-F]{4,8}", tail) else re.sub(r"[^A-Za-z0-9]", "", run_id)[-6:]


def default_name(scenario: str, run_id: str) -> str:
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", scenario)
    return f"regress_{base}_{_short_id(run_id)}"[:63]


def _scalar(value: object) -> str:
    """A YAML flow scalar for value (quoted when needed)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        from trace_qnx.contracts.kct import fmt_number
        return fmt_number(value)
    text = str(value)
    if _PLAIN_SCALAR_RE.match(text) and text.lower() not in _YAML_RESERVED and not _looks_numeric(text) \
            and not text.startswith(("*", "-")):
        return text
    return json.dumps(text, ensure_ascii=False)


def _looks_numeric(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return text.lower().startswith(("0x", "0o", "0b"))


def _flow(mapping: dict) -> str:
    parts = [f"{k}: {_scalar(v) if not isinstance(v, list) else '[' + ', '.join(_scalar(x) for x in v) + ']'}"
             for k, v in mapping.items()]
    return "{" + ", ".join(parts) + "}"


def replay_horizon_ns(events: list[dict]) -> int | None:
    """Run time by which every distinct violated (rule, message) had occurred at least once.

    Replaying the recorded inputs up to this point is enough to provoke every kind of violation
    the run showed, without copying the whole run.
    """
    first: dict[tuple, int] = {}
    for v in events:
        if v.get("kind") == "violation":
            first.setdefault((v.get("rule"), v.get("msg_id")), int(v.get("t_ns") or 0))
    return max(first.values()) if first else None


def _replay_candidates(model: dict, events: list[dict]) -> list[dict]:
    """Recorded inputs from pure sources, from run start up to the replay horizon."""
    horizon = replay_horizon_ns(events)
    if horizon is None:
        return []
    receivers = {str((e.get("dst") or {}).get("comp") or "") for e in events if e.get("kind") == "msg"}
    contracted = {e.get("service") for e in events if e.get("kind") == "msg" and e.get("msg_id") not in (None, "?")}
    out: list[dict] = []
    for ev in events:
        if ev.get("kind") != "msg" or not ev.get("payload_hex"):
            continue
        t = int(ev.get("t_ns") or 0)
        if t > horizon:
            continue
        src = str((ev.get("src") or {}).get("comp") or "")
        if src in receivers or src == "trace-replay":
            continue  # servers forwarding work are reproduced by relaunching them, not by replay
        if ev.get("service") not in contracted:
            continue  # only inputs to contracted services are meaningful to replay
        if int(ev.get("size") or 0) > 256 and len(ev["payload_hex"]) // 2 < int(ev.get("size") or 0):
            continue  # payload was truncated in the evidence; cannot be replayed faithfully
        out.append({"at_us": t // 1000, "service": ev.get("service"), "payload_hex": ev["payload_hex"],
                    "_seq": ev.get("seq"), "_msg": ev.get("msg_id"), "_src": src})
    return out[-MAX_REPLAY_SENDS:]


def make_regression(run: dict, events: list, scenario_yaml: str, name: str | None = None) -> tuple[str, str]:
    """Build ``(name, yaml_text)`` for a regression of the failing ``run``.

    Raises RegressionError if the run recorded no violations (nothing to regress) or its
    scenario YAML no longer compiles.
    """
    run_id = str(run.get("run_id") or "unknown")
    original = compile_scenario(scenario_yaml)
    if not original.ok:
        msgs = "; ".join(d.format() for d in original.errors[:3])
        raise RegressionError(f"the scenario recorded with run {run_id} does not compile: {msgs}")
    model = original.model
    violations = [e for e in events if e.get("kind") == "violation"]
    if not violations:
        raise RegressionError(f"run {run_id} recorded no violations; there is nothing to regress")

    name = name or default_name(model["name"], run_id)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,63}", name):
        raise RegressionError(f"invalid regression name '{name}'")

    # Distinct violated (rule, msg_id) pairs, in order of first occurrence, with their seqs.
    pairs: dict[tuple[str, str], list[int]] = {}
    for v in violations:
        key = (str(v.get("rule")), str(v.get("msg_id") or "*"))
        pairs.setdefault(key, []).append(v.get("seq"))

    expected_violations = {(e["rule"], e["message"]) for e in model["expect"] if e["kind"] == "violation"}
    expect: list[dict] = []
    for e in model["expect"]:
        if e["kind"] == "max_latency_us":
            expect.append({"max_latency_us": e["value"], "message": e["message"]})
        else:
            expect.append({e["kind"]: e["rule"], "message": e["message"]})
    existing = {(e.get("no_violation"), e.get("message")) for e in expect if "no_violation" in e}
    for rule, msg in pairs:
        if (rule, msg) in expected_violations or (rule, "*") in expected_violations:
            continue  # the scenario deliberately provokes this one
        if (rule, msg) in existing or ("*", msg) in existing or (rule, "*") in existing or ("*", "*") in existing:
            continue
        msg_ref = msg if re.fullmatch(r"[A-Z0-9_]+", msg) else "*"
        expect.append({"no_violation": rule, "message": msg_ref})

    sends = [] if model["sends"] else _replay_candidates(model, events)
    violated = ", ".join(f"{rule} on {msg}" for (rule, msg) in pairs
                         if (rule, msg) not in expected_violations and (rule, "*") not in expected_violations)
    violated = violated or "the original expectations"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    seq_list = ", ".join(f"{rule} on {msg} (seq {', '.join(str(s) for s in seqs[:5])}"
                         f"{', ...' if len(seqs) > 5 else ''})" for (rule, msg), seqs in pairs.items())

    out: list[str] = [
        f"# Trace regression generated {now} from run {run_id} (scenario '{model['name']}').",
        f"# Observed violations: {seq_list}.",
        "# Same contracts, launch set, stubs and faults as the original run. It fails while the",
        "# defect is present and passes once it is fixed. Evidence: trace show " + run_id,
    ]
    if run.get("simulated") or any(e.get("simulated") is True for e in events[:1]):
        out.append("# The source run was SIMULATED (trace sim), not observed on a QNX target: confirm the")
        out.append("# defect by running this regression against a real target.")
    out += [
        f"scenario: {name}",
        f"description: {_scalar('Regression for run ' + run_id + ': ' + violated + ' must not recur')}",
        f"contracts: [{', '.join(_scalar(c) for c in model['contracts'])}]",
        f"duration_ms: {model['duration_ms']}",
        f"trace: {'true' if model.get('trace') else 'false'}",
    ]
    if model["launch"]:
        out.append("launch:")
        for entry in model["launch"]:
            item = {"component": entry["component"], "path": entry["path"], "args": entry["args"]}
            if entry.get("priority") is not None:
                item["priority"] = entry["priority"]
            if not entry.get("observe", True):
                item["observe"] = False
            out.append(f"  - {_flow(item)}")
    else:
        out.append("launch: []")
    out.append(f"stubs: [{', '.join(_scalar(s) for s in model['stubs'])}]")
    if model["faults"]:
        out.append("faults:")
        for f in model["faults"]:
            item = {"at_ms": f["at_ms"], "kind": f["kind"], "service": f["service"], "message": f["message"]}
            if f.get("value") is not None:
                item["value"] = f["value"]
            item["count"] = f["count"]
            if f.get("field"):
                item["field"] = f["field"]
            out.append(f"  - {_flow(item)}")
    else:
        out.append("faults: []")
    marks = list(model["marks"])
    if marks:
        out.append("marks:")
        out.extend(f"  - {_flow({'at_ms': mk['at_ms'], 'label': mk['label']})}" for mk in marks)
    if model["sends"]:
        out.append("sends:")
        out.extend(f"  - {_flow({'at_us': s['at_us'], 'service': s['service'], 'payload_hex': s['payload_hex']})}"
                   for s in model["sends"])
    elif sends:
        sources = ", ".join(sorted({s["_src"] or "?" for s in sends}))
        plural = "input" if len(sends) == 1 else "inputs"
        out.append(f"# {len(sends)} recorded {plural} from {sources}, from run start until every observed kind")
        out.append("# of violation had occurred. The agent replays them bit-for-bit (comp trace-replay).")
        out.append("# Opt in: change 'sends: []' to 'sends:',")
        out.append(f"# uncomment the items below, and remove {sources} from launch.")
        out.append("sends: []")
        for s in sends:
            item = {"at_us": s["at_us"], "service": s["service"], "payload_hex": s["payload_hex"]}
            out.append(f"#  - {_flow(item)}   # seq {s['_seq']} {s['_msg']}")
    else:
        out.append("sends: []")
    out.append("expect:")
    for e in expect:
        out.append(f"  - {_flow(e)}")
    text = "\n".join(out) + "\n"

    check = compile_scenario(text)
    if not check.ok:  # defensive: the emitter must always produce a valid scenario
        raise RegressionError("internal error: generated regression does not compile: "
                              + "; ".join(d.format() for d in check.errors))
    return name, text
