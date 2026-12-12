"""Deterministic evidence-pack construction and citation validation for violation explanations.

The evidence pack is the *only* information the model sees about a run. It is bounded (so the
prompt stays small and cheap) and every event in it carries its ``seq``. After the model
answers, :func:`validate_explanation` checks every citation against the pack: the model can
only point at evidence it was actually shown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

# Bounds on what goes into a pack. They keep the prompt to a few thousand tokens even for
# runs with hundreds of thousands of events.
DEFAULT_WINDOW_MS = 100.0
MAX_CONTEXT_EVENTS = 60
MAX_OTHER_VIOLATIONS = 10
MAX_CITED_EVENTS = 24
MAX_DURING_WAIT = 24
MAX_COMPONENT_EVENTS = 24
MAX_MARK_FAULT_EVENTS = 20
FULL_PAYLOAD_HEX = 512        # 256 bytes, the protocol maximum
CONTEXT_PAYLOAD_HEX = 64      # 32 bytes for surrounding events; decoded fields carry the meaning

_DROP_KEYS = ("run_id", "simulated")
_CONFIDENCE = ("high", "medium", "low")
_INLINE_REF = re.compile(r"\[#(\d+)\]")


@dataclass
class EvidencePack:
    """The bounded evidence given to the model, plus the set of citable seqs."""

    payload: dict[str, Any]
    seqs: frozenset[int]
    violation: dict[str, Any]
    simulated: bool = False
    truncated: bool = False
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- helpers


def _seq(ev: dict[str, Any]) -> int | None:
    value = ev.get("seq")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _t_ns(ev: dict[str, Any]) -> int:
    value = ev.get("t_ns")
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def compact_event(ev: dict[str, Any], *, payload_hex_cap: int = CONTEXT_PAYLOAD_HEX) -> dict[str, Any]:
    """Copy of ``ev`` without per-run boilerplate, with a readable ``t_ms`` and capped payload."""
    out: dict[str, Any] = {}
    for key, value in ev.items():
        if key in _DROP_KEYS:
            continue
        if key == "payload_hex" and isinstance(value, str) and len(value) > payload_hex_cap:
            out[key] = value[:payload_hex_cap] + f"...(+{(len(value) - payload_hex_cap) // 2} bytes)"
            continue
        out[key] = value
        if key == "t_ns" and isinstance(value, (int, float)) and not isinstance(value, bool):
            out["t_ms"] = round(value / 1e6, 3)
    return out


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    k = max(0, min(len(sorted_values) - 1, int(round(pct / 100.0 * (len(sorted_values) - 1)))))
    return sorted_values[k]


def find_violation(events: Iterable[dict[str, Any]], violation_seq: int) -> dict[str, Any] | None:
    for ev in events:
        if _seq(ev) == violation_seq:
            return ev if ev.get("kind") == "violation" else None
    return None


# --------------------------------------------------------------------------- contract excerpt


def contract_excerpt(model: dict[str, Any] | None, violation: dict[str, Any]) -> dict[str, Any] | None:
    """The parts of a compiled contract model relevant to ``violation``."""
    if not isinstance(model, dict):
        return None
    msg_id = violation.get("msg_id")
    rule = str(violation.get("rule") or "")
    messages = [m for m in model.get("messages") or [] if isinstance(m, dict)]
    replies = [r for r in model.get("replies") or [] if isinstance(r, dict)]
    pulses = [p for p in model.get("pulses") or [] if isinstance(p, dict)]

    rel_messages = [m for m in messages if m.get("id") == msg_id or m.get("reply") == msg_id]
    reply_ids = {m.get("reply") for m in rel_messages if m.get("reply")}
    rel_replies = [r for r in replies if r.get("id") == msg_id or r.get("id") in reply_ids]
    rel_pulses = [p for p in pulses if p.get("id") == msg_id or rule.startswith("pulse")]

    excerpt: dict[str, Any] = {
        "contract": model.get("id"),
        "version": model.get("version"),
        "service": model.get("service"),
        "description": model.get("description"),
        "messages": rel_messages,
        "replies": rel_replies,
        "pulses": rel_pulses,
        "all_message_ids": [m.get("id") for m in messages],
        "protocol": model.get("protocol"),
    }
    return excerpt


def resolve_contract_model(service: str | None, *, contract: Any = None, workspace: Any = None) -> dict | None:
    """Find the compiled contract model for ``service``.

    ``contract`` may be a model dict (used as is). ``workspace`` may be a ``trace_qnx.workspace.Workspace``
    or a path to one. Any failure to load a workspace degrades to "no excerpt", never an error.
    """
    if isinstance(contract, dict):
        return contract
    if workspace is None or not service:
        return None
    try:
        if isinstance(workspace, (str, bytes)) or hasattr(workspace, "__fspath__"):
            from trace_qnx.workspace import Workspace  # lazy: sibling module

            workspace = Workspace(workspace)
        for entry in workspace.contracts():
            if getattr(entry, "service", None) == service:
                result = getattr(entry, "result", None)
                model = getattr(result, "model", None)
                return model if isinstance(model, dict) else None
    except Exception:  # noqa: BLE001 - an excerpt is optional context
        return None
    return None


# --------------------------------------------------------------------------- components


def _scenario_launch(run: dict[str, Any]) -> list[dict[str, Any]]:
    text = run.get("scenario_yaml")
    if not isinstance(text, str) or not text.strip():
        return []
    try:
        import yaml

        doc = yaml.safe_load(text)
    except Exception:  # noqa: BLE001 - malformed stored YAML just means no launch info
        return []
    launch = doc.get("launch") if isinstance(doc, dict) else None
    return [x for x in launch or [] if isinstance(x, dict)]


def component_priorities(run: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per component: launch config, spawn-time priority, and priorities observed on its messages."""
    comps: dict[str, dict[str, Any]] = {}

    def entry(name: str) -> dict[str, Any]:
        return comps.setdefault(name, {"comp": name})

    for item in _scenario_launch(run):
        name = str(item.get("component") or "")
        if not name:
            continue
        e = entry(name)
        e["launch_priority"] = item.get("priority")
        if item.get("args"):
            e["args"] = [str(a) for a in item.get("args") or []]
        if item.get("observe") is False:
            e["observed"] = False

    observed: dict[str, set[int]] = {}
    for ev in events:
        kind = ev.get("kind")
        if kind == "component":
            name = str(ev.get("comp") or "")
            if not name:
                continue
            e = entry(name)
            if ev.get("pid") is not None:
                e["pid"] = ev.get("pid")
            if ev.get("priority") is not None:
                e["priority"] = ev.get("priority")
            states = e.setdefault("states", [])
            if ev.get("state") not in states:
                states.append(ev.get("state"))
        elif kind in ("msg", "pulse"):
            src = ev.get("src") if isinstance(ev.get("src"), dict) else {}
            name, prio = src.get("comp"), src.get("prio")
            if name and isinstance(prio, int) and prio >= 0:
                observed.setdefault(str(name), set()).add(prio)

    for name, prios in observed.items():
        entry(name)["observed_send_priorities"] = sorted(prios)
    return [comps[k] for k in sorted(comps)]


# --------------------------------------------------------------------------- derived stats


def latency_stats(events: list[dict[str, Any]], service: str | None, msg_id: str | None) -> dict[str, Any] | None:
    """Exact reply-latency statistics for requests ``msg_id`` on ``service``."""
    if not service or not msg_id or msg_id == "?":
        return None
    requests: dict[Any, dict[str, Any]] = {}
    for ev in events:
        if ev.get("kind") == "msg" and ev.get("service") == service and ev.get("msg_id") == msg_id:
            if ev.get("corr") is not None:
                requests[ev.get("corr")] = ev
    if not requests:
        return None
    latencies: list[float] = []
    worst_seq: int | None = None
    worst = -1.0
    for ev in events:
        if ev.get("kind") != "reply" or ev.get("service") != service or ev.get("corr") not in requests:
            continue
        lat = ev.get("latency_ns")
        if isinstance(lat, (int, float)) and not isinstance(lat, bool) and lat >= 0:
            latencies.append(lat / 1000.0)
            if lat > worst:
                worst, worst_seq = float(lat), _seq(ev)
    latencies.sort()
    prios = sorted({r["src"]["prio"] for r in requests.values()
                    if isinstance(r.get("src"), dict) and isinstance(r["src"].get("prio"), int)})
    return {
        "message": msg_id,
        "requests": len(requests),
        "replies": len(latencies),
        "unanswered": len(requests) - len(latencies),
        "latency_us_p50": round(_percentile(latencies, 50), 1) if latencies else None,
        "latency_us_p99": round(_percentile(latencies, 99), 1) if latencies else None,
        "latency_us_max": round(latencies[-1], 1) if latencies else None,
        "worst_reply_seq": worst_seq,
        "sender_priorities": prios,
    }


def during_wait(events: list[dict[str, Any]], violation: dict[str, Any]) -> tuple[dict[str, Any], list[dict]] | None:
    """What the rest of the system did while the client waited for a late reply.

    The cause of a late reply is often traffic on another service, which a window on the violated
    service alone cannot show. Returns the description and the events of other services between the
    request and its reply, oldest first.
    """
    cited = {s for s in violation.get("evidence") or [] if isinstance(s, int)}
    request = next((e for e in events if _seq(e) in cited and e.get("kind") == "msg"), None)
    if request is None:
        return None
    reply = next((e for e in events if e.get("kind") == "reply" and e.get("corr") == request.get("corr")
                  and e.get("service") == request.get("service")), None)
    if reply is None:
        return None
    t_req, t_rep = _t_ns(request), _t_ns(reply)
    inside = [e for e in events if e.get("kind") in ("msg", "reply", "fault", "stub_reply")
              and e.get("service") != request.get("service") and t_req <= _t_ns(e) <= t_rep]
    src = request.get("src") if isinstance(request.get("src"), dict) else {}
    info = {"request_seq": _seq(request), "reply_seq": _seq(reply), "waiting_component": src.get("comp"),
            "waiting_priority": src.get("prio"), "wait_us": round((t_rep - t_req) / 1000, 1)}
    return info, inside


def priority_landscape(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every priority known to be in use, highest first, with where Trace learned it."""
    rows: set[tuple[int, str, str]] = set()
    for c in components:
        name, args = str(c.get("comp")), c.get("args") or []
        for prio in c.get("observed_send_priorities") or []:
            rows.add((prio, name, "observed on its messages"))
        if c.get("observed_send_priorities"):
            continue
        own = next((args[i + 1] for i, a in enumerate(args[:-1]) if a == "-p" and str(args[i + 1]).isdigit()), None)
        if own is not None:
            rows.add((int(own), name, "its -p argument"))
        elif isinstance(c.get("launch_priority"), int):
            rows.add((c["launch_priority"], name, "launch configuration"))
    return [{"priority": p, "component": n, "source": s} for p, n, s in sorted(rows, key=lambda r: (-r[0], r[1]))]


# --------------------------------------------------------------------------- pack


def build_evidence_pack(
    run: dict[str, Any],
    events: list[dict[str, Any]],
    violation_seq: int,
    *,
    contract_model: dict[str, Any] | None = None,
    window_ms: float = DEFAULT_WINDOW_MS,
    max_context: int = MAX_CONTEXT_EVENTS,
) -> EvidencePack:
    """Build the bounded evidence pack for one violation. Raises LookupError if not found."""
    events = [e for e in events if isinstance(e, dict) and _seq(e) is not None]
    events.sort(key=lambda e: _seq(e) or 0)
    by_seq = {_seq(e): e for e in events}
    violation = by_seq.get(violation_seq)
    if violation is None or violation.get("kind") != "violation":
        raise LookupError(f"event {violation_seq} is not a violation in this run")

    service = violation.get("service")
    t0 = _t_ns(violation)
    window_ns = int(window_ms * 1e6)
    included: set[int] = {violation_seq}
    notes: list[str] = []
    truncated = False

    # 1. Events the violation itself cites (full payloads), plus their msg<->reply partners.
    cited_seqs = [s for s in (violation.get("evidence") or []) if isinstance(s, int) and s in by_seq]
    missing = [s for s in (violation.get("evidence") or []) if not (isinstance(s, int) and s in by_seq)]
    if missing:
        notes.append(f"violation cites events not present in the stored run: {missing}")
    corrs = {(by_seq[s].get("service"), by_seq[s].get("corr")) for s in cited_seqs if by_seq[s].get("corr") is not None}
    partner_seqs = [
        _seq(e) for e in events
        if e.get("corr") is not None and (e.get("service"), e.get("corr")) in corrs and _seq(e) not in cited_seqs
        and e.get("kind") in ("msg", "reply", "fault", "stub_reply")
    ]
    cited_all = (cited_seqs + [s for s in partner_seqs if s is not None])[:MAX_CITED_EVENTS]
    if len(cited_seqs) + len(partner_seqs) > MAX_CITED_EVENTS:
        truncated = True
    cited_events = [compact_event(by_seq[s], payload_hex_cap=FULL_PAYLOAD_HEX) for s in cited_all]
    included.update(cited_all)

    # 2. Time window on the same service, nearest first, capped.
    candidates = [
        e for e in events
        if _seq(e) not in included
        and e.get("kind") in ("msg", "reply", "pulse", "fault", "stub_reply")
        and e.get("service") == service
        and abs(_t_ns(e) - t0) <= window_ns
    ]
    candidates.sort(key=lambda e: (abs(_t_ns(e) - t0), _seq(e)))
    if len(candidates) > max_context:
        truncated = True
        notes.append(f"{len(candidates) - max_context} more same-service events in the window were omitted")
    window = sorted(candidates[:max_context], key=lambda e: _seq(e) or 0)
    included.update(_seq(e) for e in window)  # type: ignore[misc]

    # 2b. Everything other services did while the client waited, so the cause can be outside the service.
    wait = during_wait(events, violation)
    if wait is not None:
        info, inside = wait
        if len(inside) > MAX_DURING_WAIT:
            truncated = True
            notes.append(f"{len(inside) - MAX_DURING_WAIT} more events during the wait were omitted")
            inside = inside[:MAX_DURING_WAIT]
        included.update(_seq(e) for e in inside)  # type: ignore[misc]
        wait_payload = {**info, "events_on_other_services": [compact_event(e) for e in inside]}
    else:
        wait_payload = None

    # 3. Other violations near in time (any service) - often the same root cause.
    others = [e for e in events if e.get("kind") == "violation" and _seq(e) != violation_seq]
    others.sort(key=lambda e: (abs(_t_ns(e) - t0), _seq(e)))
    if len(others) > MAX_OTHER_VIOLATIONS:
        notes.append(f"{len(others) - MAX_OTHER_VIOLATIONS} more violations in this run were omitted")
    others = sorted(others[:MAX_OTHER_VIOLATIONS], key=lambda e: _seq(e) or 0)
    included.update(_seq(e) for e in others)  # type: ignore[misc]

    # 4. Scenario context: component lifecycle, marks, injected faults, trace and run boundaries.
    comp_events = [e for e in events if e.get("kind") == "component"][:MAX_COMPONENT_EVENTS]
    scenario_events = [e for e in events if e.get("kind") in ("mark", "fault") and _seq(e) not in included]
    scenario_events.sort(key=lambda e: (abs(_t_ns(e) - t0), _seq(e)))
    scenario_events = sorted(scenario_events[:MAX_MARK_FAULT_EVENTS], key=lambda e: _seq(e) or 0)
    boundary = [e for e in events if e.get("kind") in ("run_start", "run_end", "trace")]
    for group in (comp_events, scenario_events, boundary):
        included.update(_seq(e) for e in group)  # type: ignore[misc]

    run_start = next((e for e in events if e.get("kind") == "run_start"), None)
    simulated = bool(run.get("simulated")) or any(e.get("simulated") is True for e in events[:5])

    components = component_priorities(run, events)
    payload: dict[str, Any] = {
        "run": {
            "run_id": run.get("run_id"),
            "scenario": run.get("scenario") or (run_start or {}).get("scenario"),
            "target": (run_start or {}).get("target") or run.get("target"),
            "contracts": (run_start or {}).get("contracts"),
            "simulated": simulated,
        },
        "violation": compact_event(violation, payload_hex_cap=FULL_PAYLOAD_HEX),
        "cited_events": cited_events,
        "context_window": {
            "service": service,
            "window_ms": window_ms,
            "events": [compact_event(e) for e in window],
        },
        "other_violations": [compact_event(e) for e in others],
        "scenario_events": [compact_event(e) for e in sorted(comp_events + scenario_events + boundary,
                                                             key=lambda e: _seq(e) or 0)],
        "during_wait": wait_payload,
        "components": components,
        "priority_landscape": priority_landscape(components),
        "derived": {
            "note": "Computed deterministically by Trace from all events in the run.",
            "latency": latency_stats(events, service, violation.get("msg_id")),
        },
        "contract_excerpt": contract_excerpt(contract_model, violation),
        "pack_notes": notes,
    }
    return EvidencePack(
        payload=payload,
        seqs=frozenset(s for s in included if s is not None),
        violation=violation,
        simulated=simulated,
        truncated=truncated,
        notes=notes,
    )


# --------------------------------------------------------------------------- validation


def _coerce_seqs(value: Any) -> list[int]:
    out: list[int] = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            seq = item
        elif isinstance(item, str) and item.strip().lstrip("#").isdigit():
            seq = int(item.strip().lstrip("#"))
        else:
            continue
        if seq not in out:
            out.append(seq)
    return out


def _check_inline_refs(text: str, seqs: frozenset[int], bad: list[int]) -> str:
    """Mark ``[#n]`` references to events outside the pack so a reader cannot be misled."""

    def repl(match: re.Match[str]) -> str:
        n = int(match.group(1))
        if n in seqs:
            return match.group(0)
        if n not in bad:
            bad.append(n)
        return f"[#{n} not in evidence]"

    return _INLINE_REF.sub(repl, text)


def validate_explanation(raw: dict[str, Any], pack: EvidencePack) -> dict[str, Any]:
    """Deterministically police the model's answer against the evidence pack.

    * citations to seqs outside the pack are removed (and reported in ``dropped_evidence``),
    * hypotheses left with no valid citation are downgraded to ``low`` and flagged ``uncited``,
    * facts with no valid citation are dropped (a fact must be observable),
    * inline ``[#n]`` references outside the pack are rewritten to ``[#n not in evidence]``.
    """
    seqs = pack.seqs
    dropped: list[int] = []
    bad_inline: list[int] = []

    def split(value: Any) -> tuple[list[int], list[int]]:
        cited = _coerce_seqs(value)
        valid = [s for s in cited if s in seqs]
        invalid = [s for s in cited if s not in seqs]
        dropped.extend(s for s in invalid if s not in dropped)
        return valid, invalid

    summary = raw.get("summary") if isinstance(raw.get("summary"), str) else ""
    summary = _check_inline_refs(summary.strip(), seqs, bad_inline)

    facts: list[dict[str, Any]] = []
    dropped_facts = 0
    for item in raw.get("facts") or []:
        if not isinstance(item, dict) or not str(item.get("text") or "").strip():
            continue
        valid, _ = split(item.get("evidence"))
        if not valid:
            dropped_facts += 1
            continue
        facts.append({"text": _check_inline_refs(str(item["text"]).strip(), seqs, bad_inline), "evidence": valid})

    hypotheses: list[dict[str, Any]] = []
    for item in raw.get("hypotheses") or []:
        if not isinstance(item, dict) or not str(item.get("text") or "").strip():
            continue
        valid, invalid = split(item.get("evidence"))
        confidence = str(item.get("confidence") or "").strip().lower()
        if confidence not in _CONFIDENCE:
            confidence = "low"
        uncited = not valid
        if uncited:
            confidence = "low"
        hypotheses.append({
            "text": _check_inline_refs(str(item["text"]).strip(), seqs, bad_inline),
            "confidence": confidence,
            "evidence": valid,
            "uncited": uncited,
            "dropped_evidence": invalid,
        })

    next_steps = [str(s).strip() for s in raw.get("next_steps") or [] if isinstance(s, str) and s.strip()][:8]

    return {
        "summary": summary,
        "facts": facts,
        "hypotheses": hypotheses,
        "next_steps": next_steps,
        "validation": {
            "dropped_citations": sorted(dropped),
            "invalid_inline_refs": sorted(bad_inline),
            "dropped_facts": dropped_facts,
            "uncited_hypotheses": sum(1 for h in hypotheses if h["uncited"]),
            "evidence_pack_size": len(seqs),
            "evidence_pack_truncated": pack.truncated,
        },
    }
