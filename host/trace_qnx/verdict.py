"""Deterministic run verdicts (PROTOCOL.md section 7).

A run passes iff every ``expect`` holds, AND - when the scenario has no ``expect`` lines - there
are zero error-severity violations. Absence of evidence is never a pass:

* an expectation about a message (or pulse) that was never observed fails, as does a deadline on a
  request that was never answered;
* the run must have completed: no ``run_end`` event, or a reason other than ``duration``, fails it;
* a launched component that crashed or exited with an error before the end of the run fails it;
* evidence the agent reports as lost (``records_lost``) fails it, since it may hide a violation.

Every expectation result lists the evidence ``seq`` numbers that decided it.
"""

from __future__ import annotations

from typing import Iterable

EVIDENCE_LIMIT = 50  # evidence seqs listed per expectation (the count is always exact in `detail`)


def _matches(pattern: str | None, value: str | None) -> bool:
    return pattern in (None, "*") or pattern == value


def _fmt_us(ns: int | float) -> str:
    us = ns / 1000.0
    if us >= 1000:
        return f"{us / 1000:.3f} ms"
    return f"{us:.1f} us"


def _describe(expect: dict) -> str:
    msg = expect.get("message") or "*"
    on = "any message" if msg == "*" else msg
    if expect["kind"] == "no_violation":
        rule = expect.get("rule") or "*"
        return f"no {'violations' if rule == '*' else rule + ' violation'} on {on}"
    if expect["kind"] == "violation":
        return f"{expect.get('rule')} violation is detected on {on}"
    return f"every {msg} reply arrives within {expect.get('value')} us"


def reply_latencies(events: Iterable[dict]) -> list[tuple[str, dict]]:
    """``(request_msg_id, reply_event)`` for every reply, pairing replies to requests via ``corr``."""
    request_of: dict[object, str] = {}
    out: list[tuple[str, dict]] = []
    for ev in events:
        kind = ev.get("kind")
        if kind == "msg" and ev.get("corr") is not None:
            request_of[(ev.get("service"), ev["corr"])] = ev.get("msg_id") or "?"
        elif kind == "reply" and isinstance(ev.get("latency_ns"), (int, float)):
            req = request_of.get((ev.get("service"), ev.get("corr")))
            if req is None:  # tolerate services named differently on the reply side
                req = next((v for (svc, c), v in request_of.items() if c == ev.get("corr")), None)
            if req is not None:
                out.append((req, ev))
    return out


def _seqs(events: Iterable[dict]) -> list[int]:
    return [e["seq"] for e in events if isinstance(e.get("seq"), int)][:EVIDENCE_LIMIT]


def _observed_ids(events: Iterable[dict]) -> set[str]:
    """Ids of every message, reply and pulse seen in the run."""
    return {str(ev.get("msg_id") or ev.get("pulse_id") or "?")
            for ev in events if ev.get("kind") in ("msg", "reply", "pulse")}


def _run_health(scenario_model: dict, events: list[dict]) -> list[dict]:
    """Failed results for anything that makes the run's evidence untrustworthy."""
    out: list[dict] = []
    run_end = next((e for e in reversed(events) if e.get("kind") == "run_end"), None)
    reason = run_end.get("reason") if run_end else None
    if reason != "duration":
        why = ("no run_end event was received" if run_end is None else
               "the run ended with an error" if reason == "error" else
               f"the run ended early ({reason or 'no reason given'})")
        out.append({"text": "run completed normally", "passed": False,
                    "detail": f"{why}; evidence is incomplete",
                    "evidence": _seqs([run_end] if run_end else [])})
    else:
        # The agent stops components once the duration has elapsed, so only earlier exits count.
        end_ns = int(scenario_model.get("duration_ms") or 0) * 1_000_000
        for ev in events:
            if ev.get("kind") != "component" or ev.get("state") != "exited":
                continue
            if int(ev.get("t_ns") or 0) >= end_ns or not (ev.get("exit_status") or ev.get("signal")):
                continue
            how = f"was killed by signal {ev['signal']}" if ev.get("signal") else \
                f"exited with status {ev['exit_status']}"
            out.append({"text": f"component {ev.get('comp')} stayed healthy", "passed": False,
                        "detail": f"{ev.get('comp')} {how} at {int(ev.get('t_ns') or 0) / 1e6:.0f} ms, "
                                  "before the end of the run", "evidence": _seqs([ev])})

    lost = ((run_end or {}).get("stats") or {}).get("records_lost") or 0
    if lost:
        out.append({"text": "no evidence was lost", "passed": False,
                    "detail": f"the agent lost {lost} record{'s' if lost != 1 else ''}; "
                              "a violation may have gone unseen", "evidence": _seqs([run_end])})
    return out


def evaluate(scenario_model: dict, events: list[dict]) -> dict:
    """Compute ``{passed, expectations:[{text, passed, detail, evidence}], summary}``."""
    observed = _observed_ids(events)
    latencies = reply_latencies(events)
    violations = [e for e in events if e.get("kind") == "violation"]
    expects = scenario_model.get("expect") or []
    results: list[dict] = []

    def unanswered(message: str | None) -> list[dict]:
        """timing.no_reply on ``message``, unless the scenario provokes it on purpose."""
        return [v for v in violations if v.get("rule") == "timing.no_reply"
                and _matches(message, v.get("msg_id"))
                and not any(e["kind"] == "violation" and _matches(e.get("rule"), "timing.no_reply")
                            and _matches(e.get("message"), v.get("msg_id")) for e in expects)]

    for exp in expects:
        kind = exp.get("kind")
        if kind in ("no_violation", "violation"):
            hits = [v for v in violations
                    if _matches(exp.get("rule"), v.get("rule")) and _matches(exp.get("message"), v.get("msg_id"))]
            if kind == "no_violation" and exp.get("rule") == "timing.reply_within":
                hits += unanswered(exp.get("message"))     # no reply at all is not "in time"
            seqs = [v["seq"] for v in hits if isinstance(v.get("seq"), int)]
            if kind == "no_violation":
                msg = exp.get("message")
                wild = msg in (None, "*")
                if exp.get("rule") == "timing.reply_within":
                    checked = any(wild or req == msg for req, _ in latencies)
                    missing = "no reply" if wild else f"no reply to {msg}"
                else:
                    checked = bool(observed) if wild else msg in observed
                    missing = "no message" if wild else f"no {msg}"
                passed = not hits and checked
                if passed:
                    detail = "no matching violation observed"
                elif not hits:
                    detail = f"{missing} was observed, so there was nothing to check"
                else:
                    first = hits[0]
                    detail = (f"{len(hits)} matching violation{'s' if len(hits) != 1 else ''}; first at seq "
                              f"{first.get('seq')}: {first.get('message') or first.get('rule')}")
            else:
                passed = bool(hits)
                detail = (f"detected {len(hits)} time{'s' if len(hits) != 1 else ''}; first at seq {seqs[0]}"
                          if hits else "no matching violation was detected")
            results.append({"text": _describe(exp), "passed": passed, "detail": detail,
                            "evidence": seqs[:EVIDENCE_LIMIT]})
        elif kind == "max_latency_us":
            limit_ns = int(exp["value"]) * 1000
            samples = [(req, ev) for req, ev in latencies if req == exp.get("message")]
            over = [ev for _, ev in samples if ev["latency_ns"] > limit_ns]
            if not samples:
                results.append({"text": _describe(exp), "passed": False,
                                "detail": f"no reply to {exp.get('message')} was observed, so there was "
                                          "nothing to check", "evidence": _seqs(unanswered(exp.get("message")))})
                continue
            silent = unanswered(exp.get("message"))
            worst = max(samples, key=lambda s: s[1]["latency_ns"])[1]
            if over:
                evidence = [ev["seq"] for ev in over]
                detail = (f"{len(over)} of {len(samples)} replies exceeded {exp['value']} us; worst "
                          f"{_fmt_us(worst['latency_ns'])} at seq {worst.get('seq')}")
            else:
                evidence = [worst["seq"]]
                detail = f"worst {_fmt_us(worst['latency_ns'])} over {len(samples)} replies (seq {worst.get('seq')})"
            if silent:
                detail += f"; {len(silent)} request{'s' if len(silent) != 1 else ''} got no reply"
                evidence = evidence + _seqs(silent)
            results.append({"text": _describe(exp), "passed": not over and not silent, "detail": detail,
                            "evidence": evidence[:EVIDENCE_LIMIT]})

    if not expects:
        errors = [v for v in violations if v.get("severity", "error") == "error"]
        detail = ("no error-severity violations" if not errors else
                  f"{len(errors)} error-severity violation{'s' if len(errors) != 1 else ''}; first at seq "
                  f"{errors[0].get('seq')}: {errors[0].get('message') or errors[0].get('rule')}")
        if not errors and not observed:
            detail = "no message was observed, so there was nothing to check"
        results.append({"text": "no error-severity violations (scenario has no expect lines)",
                        "passed": not errors and bool(observed), "detail": detail,
                        "evidence": [v["seq"] for v in errors if isinstance(v.get("seq"), int)][:EVIDENCE_LIMIT]})

    results += _run_health(scenario_model, events)

    passed = all(r["passed"] for r in results)
    failed = sum(1 for r in results if not r["passed"])
    summary = (f"PASS: {len(results)} expectation{'s' if len(results) != 1 else ''} held" if passed else
               f"FAIL: {failed} of {len(results)} expectation{'s' if len(results) != 1 else ''} failed")
    return {"passed": passed, "expectations": results, "summary": summary,
            "violations": len(violations)}
