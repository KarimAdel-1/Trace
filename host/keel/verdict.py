"""Deterministic run verdicts (PROTOCOL.md section 7).

A run passes iff every ``expect`` holds, AND - when the scenario has no ``expect`` lines - there
are zero error-severity violations. In addition, a run that did not end normally (no ``run_end``
event, or ``run_end`` with reason ``error``) never passes: a verdict over incomplete evidence
would be meaningless. Every expectation result lists the evidence ``seq`` numbers that decided it.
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


def evaluate(scenario_model: dict, events: list[dict]) -> dict:
    """Compute ``{passed, expectations:[{text, passed, detail, evidence}], summary}``."""
    violations = [e for e in events if e.get("kind") == "violation"]
    expects = scenario_model.get("expect") or []
    results: list[dict] = []

    for exp in expects:
        kind = exp.get("kind")
        if kind in ("no_violation", "violation"):
            hits = [v for v in violations
                    if _matches(exp.get("rule"), v.get("rule")) and _matches(exp.get("message"), v.get("msg_id"))]
            seqs = [v["seq"] for v in hits if isinstance(v.get("seq"), int)]
            if kind == "no_violation":
                passed = not hits
                if passed:
                    detail = "no matching violation observed"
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
            samples = [(req, ev) for req, ev in reply_latencies(events) if req == exp.get("message")]
            over = [ev for _, ev in samples if ev["latency_ns"] > limit_ns]
            if not samples:
                results.append({"text": _describe(exp), "passed": True,
                                "detail": "no replies observed, so no latency exceeded the limit", "evidence": []})
                continue
            worst = max(samples, key=lambda s: s[1]["latency_ns"])[1]
            if over:
                evidence = [ev["seq"] for ev in over]
                detail = (f"{len(over)} of {len(samples)} replies exceeded {exp['value']} us; worst "
                          f"{_fmt_us(worst['latency_ns'])} at seq {worst.get('seq')}")
            else:
                evidence = [worst["seq"]]
                detail = f"worst {_fmt_us(worst['latency_ns'])} over {len(samples)} replies (seq {worst.get('seq')})"
            results.append({"text": _describe(exp), "passed": not over, "detail": detail,
                            "evidence": evidence[:EVIDENCE_LIMIT]})

    if not expects:
        errors = [v for v in violations if v.get("severity", "error") == "error"]
        detail = ("no error-severity violations" if not errors else
                  f"{len(errors)} error-severity violation{'s' if len(errors) != 1 else ''}; first at seq "
                  f"{errors[0].get('seq')}: {errors[0].get('message') or errors[0].get('rule')}")
        results.append({"text": "no error-severity violations (scenario has no expect lines)",
                        "passed": not errors, "detail": detail,
                        "evidence": [v["seq"] for v in errors if isinstance(v.get("seq"), int)][:EVIDENCE_LIMIT]})

    run_end = next((e for e in reversed(events) if e.get("kind") == "run_end"), None)
    if run_end is None or run_end.get("reason") == "error":
        reason = "no run_end event was received" if run_end is None else "the run ended with an error"
        results.append({"text": "run completed normally", "passed": False,
                        "detail": f"{reason}; evidence is incomplete",
                        "evidence": [run_end["seq"]] if run_end and isinstance(run_end.get("seq"), int) else []})

    passed = all(r["passed"] for r in results)
    failed = sum(1 for r in results if not r["passed"])
    summary = (f"PASS: {len(results)} expectation{'s' if len(results) != 1 else ''} held" if passed else
               f"FAIL: {failed} of {len(results)} expectation{'s' if len(results) != 1 else ''} failed")
    return {"passed": passed, "expectations": results, "summary": summary,
            "violations": len(violations)}
