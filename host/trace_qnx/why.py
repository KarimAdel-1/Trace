"""Say which thread had the CPU while a reply was late, from the QNX kernel trace of the run.

A contract violation says that a reply was late. The kernel trace of the same run records every
scheduling decision, so the reason does not have to be guessed: between the client's MsgSend and
the moment the client ran again, either the threads doing its work were running (the work is too
slow), or they were ready and another thread had the CPU (a priority problem), or they were
blocked on something. Trace measures how long each of those took and names the threads, and for
a blocked server what it was waiting for.

Nothing here is inferred by a model. Every number is a sum of intervals in the kernel trace.
"""

from __future__ import annotations

import functools
import json
import os
import re
from bisect import bisect_right

from trace_qnx import kev
from trace_qnx.workspace import Workspace

RULES = ("timing.reply_within",)
MAX_MISMATCH = 0.10         # the kernel's wait may differ from the shim's by this share ...
MAX_MISMATCH_NS = 300_000   # ... or this much, whichever is larger
MAX_LANES = 7
MIN_SHARE = 0.02            # threads that ran for less than this share of the wait are summed up
MARGIN = 0.15               # extra time shown on both sides of the wait
SEARCH_NS = 50_000_000      # how far the request may be from where the clocks say it is
#: what a blocked thread waits for, by kernel state; {0} is the process it sent a message to
WAITS = {kev.SEND: "for {0} to receive its message", kev.REPLY: "for a reply from {0}",
         kev.RECEIVE: "for a message or pulse", 9: "for a page of memory", 10: "for a signal", 11: "for a signal",
         12: "in a sleep", 13: "for a mutex", 14: "for a condition variable", 15: "for a thread to finish",
         16: "for an interrupt", 17: "for a semaphore", 19: "for a read lock", 20: "for a write lock",
         21: "at a barrier", 26: "for a mutex"}
OWN_PROCESSES = ("trace-agent", "tracelogger")    # Trace's own load on the target


class WhyError(Exception):
    """The question cannot be answered for this violation; the message says why."""


@functools.lru_cache(maxsize=2)
def _load(path: str, mtime_ns: int) -> kev.KernelTrace:
    with open(path, "rb") as fh:
        return kev.parse(fh.read())


def recorded_path(ws: Workspace, run_id: str) -> str:
    """Answers stored in place of a 40 MB kernel trace (``trace demo``)."""
    return ws.trace_path(run_id)[:-len(".kev")] + ".why.json"


@functools.lru_cache(maxsize=8)
def _recorded(path: str, mtime_ns: int) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _find_recorded(ws: Workspace, run_id: str) -> dict | None:
    path = recorded_path(ws, run_id)
    return _recorded(path, os.stat(path).st_mtime_ns) if os.path.isfile(path) else None


def available(ws: Workspace, run: dict) -> bool:
    return not run.get("simulated") and (os.path.isfile(ws.trace_path(run["run_id"]))
                                         or os.path.isfile(recorded_path(ws, run["run_id"])))


def explain(ws: Workspace, run: dict, events: list[dict], violation_seq: int) -> dict:
    """The scheduling facts behind one late reply. Raises WhyError when there are none."""
    if run.get("simulated"):
        raise WhyError("this run is simulated, so there is no kernel trace; run the scenario on a QNX target")
    path = ws.trace_path(run["run_id"])
    if not os.path.isfile(path) and (kept := _find_recorded(ws, run["run_id"])) is not None:
        if str(violation_seq) not in kept["replies"]:
            raise WhyError("this recording has no explanation for that violation")
        return kept["replies"][str(violation_seq)]
    if not os.path.isfile(path):
        raise WhyError("this run has no kernel trace; set 'trace: true' in the scenario and run it again")
    try:
        trace = _load(str(path), os.stat(path).st_mtime_ns)
    except (OSError, kev.KevError) as exc:
        raise WhyError(f"cannot read the kernel trace: {exc}") from None
    return analyze(trace, events, violation_seq)


def late_replies(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("kind") == "violation" and e.get("rule") in RULES]


def examples(ws: Workspace, run: dict, events: list[dict]) -> list[dict]:
    """One explained late reply per cause, with how many share it. Empty without a kernel trace."""
    if not available(ws, run) or not late_replies(events):
        return []
    try:
        return [{**explain(ws, run, events, g["example_seq"]), "count": g["count"]}
                for g in summarize(ws, run, events) if g["verdict"] != "unexplained"]
    except WhyError:
        return []


def summarize(ws: Workspace, run: dict, events: list[dict], limit: int = 2000) -> list[dict]:
    """Every late reply of the run, grouped by message and cause, most frequent first."""
    if not os.path.isfile(ws.trace_path(run["run_id"])) and (kept := _find_recorded(ws, run["run_id"])) is not None:
        return kept["summary"]
    groups: dict[tuple, dict] = {}
    for v in late_replies(events)[:limit]:
        try:
            r = explain(ws, run, events, v["seq"])
        except WhyError as exc:
            if not available(ws, run):
                raise
            key, r = (v.get("msg_id"), "unexplained", str(exc).split(" (")[0], None), None
        else:
            top = r["culprits"][0] if r["verdict"] == "preempted" else None
            waits = r["waits"][0]["process"] if r["verdict"] == "blocked" and r["waits"] else None
            key = (r["message"], r["verdict"], top["process"] if top else waits, top and top["priority"])
        g = groups.setdefault(key, {"message": key[0], "verdict": key[1], "process": key[2] if r else None,
                                    "priority": key[3], "count": 0, "us": [], "example_seq": v["seq"],
                                    "sentence": r["sentence"] if r else f"Not explained: {key[2]}."})
        g["count"] += 1
        if r and r["verdict"] == "blocked" and r["waits"]:
            g["us"].append(r["waits"][0]["us"])
        elif r and r["culprits"]:
            g["us"].append(r["culprits"][0]["us"])
    out = sorted(groups.values(), key=lambda g: -g["count"])
    for g in out:
        us = sorted(g.pop("us"))
        g["median_us"] = us[len(us) // 2] if us else None
    return out



# --------------------------------------------------------------------------- thread intervals

def _intervals(trace: kev.KernelTrace) -> dict[tuple[int, int], list[tuple[int, int, int, int]]]:
    """Per thread: ``(from_ns, to_ns, state, priority)`` without gaps."""
    cached = getattr(trace, "_intervals", None)
    if cached is not None:
        return cached
    out: dict[tuple[int, int], list] = {}
    open_: dict[tuple[int, int], tuple[int, int, int]] = {}
    for t, _cpu, pid, tid, state, prio in trace.states:
        key = (pid, tid)
        prev = open_.get(key)
        if prev is not None and t > prev[0]:
            out.setdefault(key, []).append((prev[0], t, prev[1], prev[2]))
        if state == kev.DESTROY:
            open_.pop(key, None)
        else:
            open_[key] = (t, state, prio)
    end = trace.states[-1][0] + 1 if trace.states else 0     # the last state is still seen
    for key, (t, state, prio) in open_.items():
        if end > t:
            out.setdefault(key, []).append((t, end, state, prio))
    trace._intervals = out               # type: ignore[attr-defined]
    return out


def _clip(spans, lo: int, hi: int):
    for i in range(max(0, bisect_right(spans, (lo,)) - 1), len(spans)):
        a, b, state, prio = spans[i]
        if a >= hi:
            return
        if b > lo:
            yield max(a, lo), min(b, hi), state, prio


def _overlap(xs: list[tuple[int, int]], lo: int, hi: int) -> int:
    return sum(max(0, min(b, hi) - max(a, lo)) for a, b in xs)


# --------------------------------------------------------------------------- matching the clocks

def _clock_offset(trace: kev.KernelTrace, events: list[dict]) -> int:
    """Kernel trace time minus run time, from the markers the agent wrote into both records.

    A marker is written just after the event it names, so every one gives a slightly large value
    and the smallest is the best.
    """
    t_of = {e.get("seq"): e.get("t_ns") for e in events if isinstance(e.get("t_ns"), int)}
    best = None
    for t, _code, text in trace.user:
        _, sep, rest = text.partition(" seq=")
        seq = rest.split(" ", 1)[0]
        if text.startswith("trace ") and sep and seq.isdigit() and int(seq) in t_of:
            offset = t - t_of[int(seq)]
            best = offset if best is None else min(best, offset)
    if best is None:
        raise WhyError("the kernel trace holds none of this run's markers")
    return best


def _client_wait(spans, near_ns: int, latency_ns: int) -> tuple[int, int, int]:
    """``(sent, replied, resumed)`` in kernel time for the client's blocking MsgSend.

    The wait starts when the client stops running to wait for the reply, and ends when it runs
    again. ``replied`` is when the server released it, so ``resumed - replied`` is time the client
    itself spent waiting for the CPU.
    """
    best = None
    i = max(0, bisect_right(spans, (near_ns - SEARCH_NS,)) - 1)
    while i < len(spans) and spans[i][0] < near_ns + SEARCH_NS:
        a, b, state, _ = spans[i]
        if state not in (kev.SEND, kev.REPLY):
            i += 1
            continue
        j = i
        while j < len(spans) and spans[j][2] in (kev.SEND, kev.REPLY):
            j += 1
        replied = spans[j - 1][1]
        while j < len(spans) and spans[j][2] != kev.RUNNING:
            j += 1
        if j < len(spans):
            resumed = spans[j][0]
            miss = abs((resumed - a) - latency_ns)
            if miss <= max(MAX_MISMATCH_NS, latency_ns * MAX_MISMATCH):
                score = abs(a - near_ns) + miss
                if best is None or score < best[0]:
                    best = (score, a, replied, resumed)
        i = max(j, i + 1)
    if best is None:
        raise WhyError("the late request is not in the kernel trace")
    return best[1], best[2], best[3]


# --------------------------------------------------------------------------- the analysis

def analyze(trace: kev.KernelTrace, events: list[dict], violation_seq: int) -> dict:
    by_seq = {e.get("seq"): e for e in events}
    v = by_seq.get(violation_seq)
    if v is None or v.get("kind") != "violation":
        raise WhyError(f"event {violation_seq} is not a violation")
    if v.get("rule") not in RULES:
        raise WhyError(f"a kernel trace explains late replies, and this is a {v.get('rule')} violation")
    cited = [by_seq[s] for s in v.get("evidence") or [] if s in by_seq]
    request = next((e for e in cited if e.get("kind") == "msg"), None)
    reply = next((e for e in events if request is not None and e.get("kind") == "reply"
                  and e.get("corr") == request.get("corr") and e.get("service") == request.get("service")), None)
    if request is None or reply is None or not reply.get("latency_ns"):
        raise WhyError("the violation does not cite a request that was answered")

    fault = next((e for e in events if e.get("kind") == "fault" and e.get("fault_kind") == "delay_us"
                  and e.get("corr") == request.get("corr") and e.get("service") == request.get("service")), None)
    if fault is not None:
        raise WhyError(f"the scenario delayed this request on purpose (fault, event {fault['seq']})")

    client = (request["src"]["pid"], request["src"]["tid"])
    server_pid = (request.get("dst") or {}).get("pid")
    spans = _intervals(trace)
    if client not in spans:
        raise WhyError(f"thread {client[1]} of {request['src'].get('comp')} is not in the kernel trace")
    latency = int(reply["latency_ns"])
    near = request["t_ns"] + _clock_offset(trace, events)
    t0, replied, t1 = _client_wait(spans[client], near, latency)
    wait = t1 - t0

    comp_of = {e.get("pid"): e.get("comp") for e in events if e.get("kind") == "component" and e.get("pid")}

    def name(key: tuple[int, int]) -> str:
        short = comp_of.get(key[0]) or trace.process(key[0])
        return "procnto" if short.startswith("procnto") else short

    def is_idle(key: tuple[int, int]) -> bool:
        return key[0] == 1 and trace.threads.get(key, "").startswith("idle")

    # The threads doing this request's work: the server's own, while the client is blocked. A
    # server may wait for another server, whose threads then do the work in turn.
    workers = {k for k in spans if k[0] == server_pid}

    ran: dict[tuple[int, int], dict] = {}
    for key, sp in spans.items():
        for a, b, state, prio in _clip(sp, t0, t1):
            if state == kev.RUNNING:
                r = ran.setdefault(key, {"ns": 0, "prio": prio, "spans": []})
                r["ns"] += b - a
                r["prio"] = max(r["prio"], prio)
                r["spans"].append((a, b, prio))

    # Time lost: a thread of the request was ready, and another thread had every CPU.
    lost: list[dict] = []

    def lose(key: tuple[int, int], lo: int, hi: int, role: str) -> None:
        for a, b, state, prio in _clip(spans[key], lo, hi):
            if state == kev.READY:
                lost.append({"key": key, "from": a, "to": b, "prio": prio, "role": role})

    for key in workers:
        lose(key, t0, replied, "server")
    lose(client, replied, t1, "client")
    lost = _without_double_counting(lost)

    blame: dict[tuple[tuple[int, int], int], dict] = {}
    for item in lost:
        for key, r in ran.items():
            if key == item["key"] or is_idle(key):
                continue
            for a, b, prio in r["spans"]:
                ns = max(0, min(b, item["to"]) - max(a, item["from"]))
                if ns:
                    entry = blame.setdefault((key, prio), {"ns": 0, "of": {}})
                    entry["ns"] += ns
                    who = (item["key"], item["role"], item["prio"])
                    entry["of"][who] = entry["of"].get(who, 0) + ns
    lost_ns = sum(i["to"] - i["from"] for i in lost)
    work_ns = sum(r["ns"] for k, r in ran.items() if k in workers)

    us = lambda ns: round(ns / 1000, 1)                  # noqa: E731
    culprits = []
    for (key, prio), e in sorted(blame.items(), key=lambda kv: -kv[1]["ns"]):
        (vkey, role, vprio), _ = max(e["of"].items(), key=lambda kv: kv[1])
        culprits.append({"process": name(key), "thread": trace.threads.get(key) or f"thread {key[1]}",
                         "pid": key[0], "tid": key[1], "priority": prio, "us": us(e["ns"]),
                         "kept_waiting": name(vkey), "kept_waiting_priority": vprio, "role": role,
                         "higher_priority": prio > vprio, "system": key[0] not in comp_of,
                         "own": name(key) in OWN_PROCESSES,
                         "inherited_from": _inherited(events, request, reply, key[0], prio)})
    handler = _handler(spans, workers, replied)
    shown = [c for c in culprits if c["us"] * 1000 >= MIN_SHARE * wait]

    result = {
        "violation_seq": violation_seq, "request_seq": request["seq"], "reply_seq": reply["seq"],
        "message": v.get("msg_id"), "client": name(client), "server": name((server_pid, 0)),
        "trace_us": us(latency), "kernel_us": us(wait), "deadline_us": _deadline_us(v),
        "server_ran_us": us(work_ns), "ready_us": us(lost_ns), "client_ready_us": us(sum(
            i["to"] - i["from"] for i in lost if i["role"] == "client")),
        "culprits": shown, "other_us": us(sum(c["us"] for c in culprits if c not in shown) * 1000),
        "waits": _waits(trace, spans, handler, t0, replied, name, us),
        "dropped": trace.dropped,
        # What Trace itself cost this request: its agent and the trace logger, which the product
        # would not have.
        "own_us": us(sum(_overlap([(a, b) for a, b, _ in r["spans"]], i["from"], i["to"])
                         for k, r in ran.items() if name(k) in OWN_PROCESSES for i in lost)),
        "needs_priority": None,
        "lanes": _lanes(trace, spans, client, workers, handler, shown, ran, name, t0, replied, t1),
    }
    result["verdict"], result["sentence"] = _sentence(result)
    top = next((c for c in shown if not c["own"]), None)
    if (result["verdict"] == "preempted" and top and top["higher_priority"] and not top["inherited_from"]
            and top["kept_waiting"] == result["server"] and top["kept_waiting_priority"] == request["src"].get("prio")):
        result["needs_priority"] = {"component": result["client"], "above": top["priority"], "process": top["process"]}
    return result


def _handler(spans, workers, replied: int) -> tuple[int, int] | None:
    """The server thread that replied: the one that was running when the client was released."""
    for key in workers:
        for _a, _b, state, _prio in _clip(spans[key], replied - 1, replied + 1):
            if state == kev.RUNNING:
                return key
    return None


def _waits(trace, spans, handler, lo: int, hi: int, name, us) -> list[dict]:
    """What the replying thread was blocked on, longest first."""
    total: dict[tuple[int, int | None], list[int]] = {}
    for start, end, state, _prio in spans.get(handler, ()):
        a, b = max(start, lo), min(end, hi)
        if b <= a or state not in WAITS:
            continue
        to = trace.sent_to.get(handler, {}).get(start)
        entry = total.setdefault((state, to), [0, 0])
        entry[0] += b - a
        entry[1] += 1
    out = []
    for (state, to), (ns, count) in sorted(total.items(), key=lambda kv: -kv[1][0]):
        process = name((to, 0)) if to is not None else None
        out.append({"state": kev.STATE_NAMES[state], "process": process, "us": us(ns), "count": count,
                    "what": WAITS[state].format(process or "another process")})
    return out


def _inherited(events: list[dict], request: dict, reply: dict, pid: int, prio: int) -> dict | None:
    """The message that gave a server its priority, if another request did."""
    for e in reversed(events):
        if (e.get("kind") == "msg" and e["t_ns"] <= reply["t_ns"] and e["seq"] != request["seq"]
                and (e.get("dst") or {}).get("pid") == pid and (e.get("src") or {}).get("prio") == prio):
            return {"component": e["src"].get("comp"), "message": e.get("msg_id"), "seq": e["seq"]}
        if e.get("t_ns", 0) < request["t_ns"] - 1_000_000_000:
            break
    return None


def _deadline_us(v: dict) -> float | None:
    m = re.search(r"([\d.]+)\s*(ms|us|µs|s)\b", str(v.get("expected") or ""))
    return round(float(m[1]) * {"s": 1e6, "ms": 1e3}.get(m[2], 1), 1) if m else None


def _without_double_counting(items: list[dict]) -> list[dict]:
    """Two ready threads of one server lose the same microsecond once, not twice."""
    out: list[dict] = []
    for item in sorted(items, key=lambda i: (i["from"], i["to"])):
        start = max(item["from"], out[-1]["to"]) if out else item["from"]
        if start < item["to"]:
            out.append({**item, "from": start})
    return out


def fmt_us(us: float) -> str:
    return f"{us / 1000:.2f} ms" if us >= 1000 else f"{us:.0f} µs"


def _sentence(r: dict) -> tuple[str, str]:
    """``(kind, text)``: preempted, slow or blocked, whichever took most of the wait."""
    wait, ready, ran = r["kernel_us"], r["ready_us"], r["server_ran_us"]
    if r["culprits"] and ready >= 0.3 * wait:
        c = r["culprits"][0]
        thread = f"'s {c['thread']} thread" if c["system"] and not c["thread"].startswith("thread ") else ""
        what = ("had its reply and was ready to run" if c["role"] == "client" else "was ready to run")
        text = (f"{c['process']}{thread} had the CPU at priority {c['priority']} for {fmt_us(c['us'])}, while "
                f"{c['kept_waiting']} {what} at priority {c['kept_waiting_priority']}.")
        if c["role"] == "server" and c["higher_priority"] and c["kept_waiting"] == r["server"]:
            text += (f" {r['server']} runs at {c['kept_waiting_priority']} here because it inherits "
                     f"the priority of {r['client']}, which sent the request.")
        if c["inherited_from"]:
            i = c["inherited_from"]
            text += f" {c['process']} runs at {c['priority']} because {i['component']} sent it {i['message']} at that priority."
        if c["own"]:
            text += " That is Trace itself, so without Trace this reply would have been earlier."
        return "preempted", text
    if ran >= 0.5 * wait:
        return "slow", (f"{r['server']} itself ran for {fmt_us(ran)} of the {fmt_us(wait)}. "
                        "Nothing kept it from the CPU, so a priority change will not help: the work takes too long.")
    if r["waits"] and r["waits"][0]["us"] >= 0.3 * wait:
        w = r["waits"][0]
        return "blocked", (f"{r['server']} waited {fmt_us(w['us'])} {w['what']}"
                           + (f" (in {w['count']} waits)" if w["count"] > 1 else "")
                           + f". In the {fmt_us(wait)} it ran for only {fmt_us(ran)} and waited for the CPU for "
                           f"{fmt_us(ready)}, so the time went to what it waited for, not to its own work.")
    return "blocked", (f"{r['server']} was blocked for most of the {fmt_us(wait)}. It ran for {fmt_us(ran)} and waited "
                       f"for the CPU for {fmt_us(ready)}, so it was waiting for something else, such as a timer, "
                       "a lock or another server.")


def _lanes(trace, spans, client, workers, handler, culprits, ran, name, t0, replied, t1) -> dict:
    """What to draw: one lane per thread that matters, over the wait and a little around it."""
    pad = int((t1 - t0) * MARGIN)
    lo, hi = t0 - pad, t1 + pad
    keys = [(client, "client")]
    keys += [(k, "server") for k in sorted(workers, key=lambda k: -ran.get(k, {"ns": 0})["ns"])
             if ran.get(k, {"ns": 0})["ns"] + sum(b - a for a, b, s, _ in _clip(spans[k], t0, replied) if s == kev.READY)
             >= MIN_SHARE * (t1 - t0)][:2]
    if handler is not None and all(handler != k for k, _ in keys):
        keys.append((handler, "server"))                 # it was blocked, and the empty lane shows it
    for c in culprits:
        key = (c["pid"], c["tid"])
        if all(key != k for k, _ in keys) and len(keys) < MAX_LANES:
            keys.append((key, "other"))
    us = lambda t: round((t - t0) / 1000, 1)             # noqa: E731
    smallest = (hi - lo) / 4000                          # below a quarter of a pixel
    lanes = []
    for key, role in keys:
        segs: list[list] = []
        waiting = []                                     # what the replying thread was blocked on
        for start, end, state, prio in spans[key] if key == handler else ():
            a, b = max(start, t0), min(end, replied)
            if state in WAITS and b - a >= MIN_SHARE * (t1 - t0):
                to = trace.sent_to.get(key, {}).get(start)
                waiting.append({"from_us": us(a), "to_us": us(b), "state": "blocked", "priority": prio,
                                "what": WAITS[state].format(name((to, 0)) if to is not None else "another process")})
        for a, b, state, prio in _clip(spans[key], lo, hi):
            if state not in (kev.RUNNING, kev.READY):
                if segs and segs[-1][2] == "blocked" and segs[-1][1] == a:
                    segs[-1][1] = b
                else:
                    segs.append([a, b, "blocked", prio])
                continue
            kind = "running" if state == kev.RUNNING else "ready"
            if segs and segs[-1][2:] == [kind, prio] and a - segs[-1][1] < smallest:
                segs[-1][1] = b
            else:
                segs.append([a, b, kind, prio])
        lanes.append({"process": name(key), "thread": trace.threads.get(key) or f"thread {key[1]}", "role": role,
                      "segments": sorted(
                          [{"from_us": us(a), "to_us": us(b), "state": s, "priority": p}
                           for a, b, s, p in segs if s != "blocked" and b - a >= smallest] + waiting,
                          key=lambda s: s["from_us"])})
    return {"from_us": us(lo), "to_us": us(hi), "end_us": us(t1), "threads": lanes}
