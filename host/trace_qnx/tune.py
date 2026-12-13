"""Find the priority that meets every contract, by measuring it on the target.

``tune`` runs one scenario many times, changing only the priority of one component, and checks
every contract on every run. The result is a map from priority to outcome, with a stored run
behind each point, and the widest range of priorities that met every contract.

Which priorities to try: the QNX scheduler compares priorities, so moving a thread between two
other threads' priorities does not change who preempts whom. Outcomes can only change at a
priority some other thread uses. Trace therefore tries the priorities it knows about and their
neighbours first, then bisects between neighbouring points that disagree, in case a thread it
does not know about sits between them.

Everything here is measured or computed; no AI is involved.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import yaml

from trace_qnx import runner
from trace_qnx.scenario import compile_scenario
from trace_qnx.verdict import run_health
from trace_qnx.workspace import Workspace, WorkspaceError

MIN_PRIORITY, MAX_PRIORITY = 1, 254
MARGIN = 5                  # how far below/above the known priorities the default range reaches
MAX_POINTS = 60
RETEST_MISS_RATE = 0.05     # a first failure this small may be noise, so it is measured again
TUNE_ID_RE = re.compile(r"^tune-[A-Za-z0-9_-]{1,60}$")
CHECKED_RULES = ("size", "field.eq", "field.range", "field.oneof", "field.monotonic", "reply.type",
                 "reply.size", "reply.field", "timing.reply_within", "timing.no_reply",
                 "protocol.order", "prio.min")


class TuneError(Exception):
    pass


# --------------------------------------------------------------------------- what to vary

def _flag_index(args: list[str], flag: str) -> int | None:
    """Index of the value that follows ``flag`` in a component's arguments."""
    for i, a in enumerate(args[:-1]):
        if a == flag and re.fullmatch(r"\d+", args[i + 1]):
            return i + 1
    return None


def resolve_vary(model: dict, spec: str | None) -> tuple[str, str]:
    """``(component, knob)``, where knob is ``"priority"`` (launch priority) or an argument flag.

    ``spec`` is ``component`` or ``component:knob``. Without a knob, an existing ``-p <n>``
    argument is preferred, because it is what the component itself applies to its thread. Without
    a component, the only observed one with such an argument is taken.
    """
    launch = {e["component"]: e for e in model["launch"]}
    if not launch:
        raise TuneError(f"scenario '{model['name']}' launches no components, so there is nothing to tune")
    if not spec:
        # Load generators run unobserved, so one observed component with a priority argument is the one meant.
        own = [c for c, e in launch.items() if e.get("observe", True) and _flag_index(e["args"], "-p") is not None]
        if len(own) != 1:
            raise TuneError("say which component to tune, e.g. --vary " + (own or list(launch))[0])
        spec = own[0]
    comp, _, knob = spec.partition(":")
    entry = launch.get(comp)
    if entry is None:
        raise TuneError(f"scenario '{model['name']}' does not launch '{comp}'; it launches {', '.join(launch)}")
    if not knob:
        knob = "-p" if _flag_index(entry["args"], "-p") is not None else "priority"
    if knob != "priority" and _flag_index(entry["args"], knob) is None:
        raise TuneError(f"'{comp}' has no argument '{knob} <number>' in this scenario")
    return comp, knob


def knob_value(entry: dict, knob: str) -> int | None:
    if knob == "priority":
        return entry.get("priority")
    i = _flag_index(entry["args"], knob)
    return int(entry["args"][i]) if i is not None else None


def known_priorities(model: dict, vary: str, events: list[dict] = ()) -> list[dict]:
    """Priorities of the *other* components: from the scenario, then as observed on their messages."""
    found: dict[int, list[str]] = {}

    def add(prio, name: str) -> None:
        if isinstance(prio, int) and not isinstance(prio, bool) and MIN_PRIORITY <= prio <= MAX_PRIORITY:
            names = found.setdefault(prio, [])
            if name not in names:
                names.append(name)

    for e in model["launch"]:
        if e["component"] != vary:
            own = _flag_index(e["args"], "-p")
            add(int(e["args"][own]) if own is not None else e.get("priority"), e["component"])
    servers = {(e.get("dst") or {}).get("comp") for e in events if e.get("kind") == "msg"}
    for e in events:
        src = e.get("src") or {}
        # A server's own sends may run at an inherited priority, so only pure senders count.
        if e.get("kind") == "msg" and src.get("comp") not in (None, vary) and src.get("comp") not in servers:
            add(src.get("prio"), src["comp"])
    return [{"priority": p, "components": names} for p, names in sorted(found.items())]


def contract_minimums(models: dict[str, dict]) -> list[dict]:
    return [{"message": m["id"], "min_sender_priority": m["min_sender_priority"]}
            for model in models.values() for m in model.get("messages") or []
            if m.get("min_sender_priority")]


def first_points(known: list[int], lo: int, hi: int) -> list[int]:
    pts = {lo, hi}
    for p in known:
        pts.update((p - 1, p, p + 1))
    return sorted(p for p in pts if lo <= p <= hi)


# --------------------------------------------------------------------------- one trial

def trial_yaml(model: dict, comp: str, knob: str, value: int) -> str:
    """The scenario with one priority changed. Every contract rule is expected to hold."""
    # No kernel trace: it is 40 MB per run, and it adds load.
    return variant_yaml(model, [(comp, knob, value)], name=f"tune_{comp}_{value}",
                        description=f"{model['name']} with {comp} at priority {value}", trace=False)


def variant_yaml(model: dict, changes: list[tuple[str, str, int]], *, name: str, description: str,
                 trace: bool) -> str:
    """The scenario with the priorities in ``changes`` (component, knob, value) and nothing else changed."""
    new = {comp: (knob, value) for comp, knob, value in changes}
    launch = []
    for e in model["launch"]:
        item = {"component": e["component"], "path": e["path"], "args": list(e["args"])}
        if e.get("priority") is not None:
            item["priority"] = e["priority"]
        if not e.get("observe", True):
            item["observe"] = False
        if e["component"] in new:
            knob, value = new[e["component"]]
            if knob == "priority":
                item["priority"] = value
            else:
                item["args"][_flag_index(item["args"], knob)] = str(value)
        launch.append(item)
    doc = {
        "scenario": name,
        "description": description,
        "contracts": list(model["contracts"]),
        "duration_ms": model["duration_ms"],
        "trace": trace,
        "launch": launch,
        "stubs": list(model["stubs"]),
        "faults": [{k: v for k, v in f.items() if v is not None} for f in model["faults"]],
        "marks": [dict(m) for m in model["marks"]],
        "sends": [dict(s) for s in model["sends"]],
        "expect": [{"no_violation": r, "message": "*"} for r in CHECKED_RULES],
    }
    return yaml.safe_dump(doc, sort_keys=False, default_flow_style=None, width=120)


def measure(model: dict, deadlines_us: dict[str, int], events: list[dict]) -> dict:
    """Violations and latency of one finished run, in the form the map is drawn from."""
    end_ns = model["duration_ms"] * 1_000_000
    broken: dict[tuple, int] = {}
    for e in events:
        if e.get("kind") != "violation" or e.get("severity") != "error" or e.get("rule") not in CHECKED_RULES:
            continue
        if e["rule"] == "timing.no_reply" and (e.get("t_ns") or 0) >= end_ns:
            continue                      # the run was being torn down
        key = (str(e.get("msg_id")), e["rule"])
        broken[key] = broken.get(key, 0) + 1
    request = {(e.get("service"), e.get("corr")): e.get("msg_id") for e in events if e.get("kind") == "msg"}
    lat: dict[str, list[int]] = {}
    for e in events:
        ns = e.get("latency_ns")
        msg = request.get((e.get("service"), e.get("corr")))
        if e.get("kind") == "reply" and msg in deadlines_us and isinstance(ns, (int, float)):
            lat.setdefault(msg, []).append(int(ns))
    latency = {}
    for msg, values in lat.items():
        values.sort()
        limit = deadlines_us[msg] * 1000
        latency[msg] = {"n": len(values), "late": sum(v > limit for v in values), "deadline_us": deadlines_us[msg],
                        "p50_us": values[len(values) // 2] // 1000,
                        "p99_us": values[min(len(values) - 1, int(len(values) * 0.99))] // 1000,
                        "worst_us": values[-1] // 1000}
    return {"violations": [{"message": m, "rule": r, "count": n} for (m, r), n in sorted(broken.items())],
            "latency": latency}


def classify(trials: list[dict]) -> str:
    """safe: no trial broke a contract. broken: every trial did. mixed: some did."""
    valid = [t for t in trials if not t.get("error")]
    if not valid:
        return "invalid"
    bad = sum(bool(t["violations"]) for t in valid)
    return "safe" if bad == 0 else "broken" if bad == len(valid) else "mixed"


def _may_be_noise(trial: dict) -> bool:
    """Only late replies, and few of them: measure again before believing it."""
    if trial.get("error"):
        return True
    if any(v["rule"] != "timing.reply_within" for v in trial["violations"]):
        return False
    return all(s["late"] <= RETEST_MISS_RATE * s["n"] for s in trial["latency"].values())


# --------------------------------------------------------------------------- reading the map

def find_band(points: list[dict]) -> dict | None:
    """The widest range of neighbouring tested priorities that were all safe."""
    best: list[int] = []
    cur: list[int] = []
    for p in points:
        if p["status"] == "safe":
            cur.append(p["value"])
            if not best or cur[-1] - cur[0] > best[-1] - best[0]:
                best = list(cur)
        else:
            cur = []
    return {"lo": best[0], "hi": best[-1], "recommended": (best[0] + best[-1]) // 2} if best else None


def _edge(points: list[dict], known: list[dict], band: dict, side: str) -> dict | None:
    if side == "below":
        neighbour = next((p for p in reversed(points) if p["value"] < band["lo"]), None)
    else:
        neighbour = next((p for p in points if p["value"] > band["hi"]), None)
    if neighbour is None:
        return None
    counts: dict[tuple, int] = {}
    for t in neighbour["trials"]:
        for v in t.get("violations", []):
            key = (v["message"], v["rule"])
            counts[key] = counts.get(key, 0) + v["count"]
    at = next((k for k in known if k["priority"] == neighbour["value"]), None)
    return {"value": neighbour["value"], "status": neighbour["status"],
            "breaks": [{"message": m, "rule": r, "count": n}
                       for (m, r), n in sorted(counts.items(), key=lambda kv: -kv[1])],
            "shared_with": at["components"] if at else [],
            "beyond": all(p["status"] != "safe" for p in points
                          if (p["value"] < neighbour["value"]) == (side == "below"))}


def conclude(points: list[dict], known: list[dict], minimums: list[dict]) -> dict:
    band = find_band(points)
    if band is None:
        return {"band": None, "below": None, "above": None, "contract_gap": []}
    gaps = [m for m in minimums if m["min_sender_priority"] < band["lo"]]
    return {"band": band, "below": _edge(points, known, band, "below"),
            "above": _edge(points, known, band, "above"), "contract_gap": gaps}


# --------------------------------------------------------------------------- the sweep

def _tunes_dir(ws: Workspace):
    return ws.data_dir / "tunes"


def save(ws: Workspace, tune: dict) -> None:
    write_doc(_tunes_dir(ws) / f"{tune['id']}.json", tune)


def write_doc(path: Path, doc: dict) -> None:
    """Replace a JSON document in one step, so that a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc), encoding="utf-8")
    for attempt in range(20):             # Windows refuses the swap while a reader has it open
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            threading.Event().wait(0.05)


def load(ws: Workspace, tune_id: str) -> dict | None:
    return read_doc(_tunes_dir(ws) / f"{tune_id}.json") if TUNE_ID_RE.match(tune_id) else None


def read_doc(path: Path) -> dict | None:
    for _ in range(20):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:           # Windows refuses the open while save() swaps the file
            threading.Event().wait(0.02)
        except (OSError, ValueError):
            return None
    return None


def seconds_since_update(ws: Workspace, tune_id: str) -> float:
    return doc_age(_tunes_dir(ws) / f"{tune_id}.json")


def doc_age(path: Path) -> float:
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return float("inf")


def list_tunes(ws: Workspace) -> list[dict]:
    if not _tunes_dir(ws).is_dir():
        return []
    tunes = [t for p in _tunes_dir(ws).glob("tune-*.json") if (t := load(ws, p.stem)) is not None]
    return sorted(tunes, key=lambda t: t["started_at"], reverse=True)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def prepare(ws: Workspace, scenario: str, target: str, vary: str | None, *, lo: int | None = None,
            hi: int | None = None, repeat: int = 3) -> tuple[dict, dict]:
    """Validate the request. Returns ``(tune document, scenario model)`` without running anything."""
    entry = ws.scenario(scenario)
    if entry is None:
        raise TuneError(f"unknown scenario '{scenario}'")
    if not entry.result.ok:
        raise TuneError(f"scenario '{scenario}' does not compile")
    model = entry.result.model
    comp, knob = resolve_vary(model, vary)
    if not 1 <= repeat <= 50:
        raise TuneError("repeat must be between 1 and 50")
    try:
        ws.bundle_kct(model["contracts"])
    except WorkspaceError as exc:
        raise TuneError(str(exc)) from None
    minimums = contract_minimums({c: ws.contract(c).result.model for c in model["contracts"]})
    known = known_priorities(model, comp)
    current = knob_value(next(e for e in model["launch"] if e["component"] == comp), knob)
    around = [k["priority"] for k in known] + [m["min_sender_priority"] for m in minimums]
    around += [current] if current else []
    auto_lo, auto_hi = lo is None, hi is None
    lo = max(MIN_PRIORITY, min(around, default=10) - MARGIN) if auto_lo else lo
    hi = min(MAX_PRIORITY, max(around, default=30) + MARGIN) if auto_hi else hi
    if not MIN_PRIORITY <= lo < hi <= MAX_PRIORITY:
        raise TuneError(f"the range must satisfy {MIN_PRIORITY} <= from < to <= {MAX_PRIORITY}")
    tune = {
        "id": f"tune-{comp[:20]}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}",
        "scenario": scenario, "component": comp, "knob": knob, "current": current, "target": target,
        "simulated": target == runner.SIM_TARGET, "lo": lo, "hi": hi, "auto_hi": auto_hi, "repeat": repeat,
        "started_at": _now(), "finished_at": None, "state": "running", "error": None,
        "known": known, "minimums": minimums, "points": [], "next": None, "runs_done": 0,
        **conclude([], known, minimums),
    }
    return tune, model


def execute(ws: Workspace, tune: dict, model: dict, *, on_update: Callable[[dict], None] | None = None,
            stop: threading.Event | None = None) -> dict:
    """Run the sweep. The document is saved after every run, so a partial map survives a crash."""
    comp, knob = tune["component"], tune["knob"]
    models = {c: ws.contract(c).result.model for c in model["contracts"]}
    deadlines = {m["id"]: m["reply_within_us"] for c in models.values() for m in c.get("messages") or []
                 if m.get("reply_within_us")}
    points: dict[int, dict] = {}

    def publish(nxt: int | None = None) -> None:
        tune["points"] = [points[v] for v in sorted(points)]
        tune["next"] = nxt
        tune.update(conclude(tune["points"], tune["known"], tune["minimums"]))
        save(ws, tune)
        if on_update is not None:
            on_update(tune)

    def stopped() -> bool:
        return stop is not None and stop.is_set()

    def run_once(value: int) -> None:
        publish(value)
        if stopped():
            return
        run_id = runner.new_run_id(f"tune_{comp}_{value}")
        trial: dict = {"run_id": run_id, "violations": [], "latency": {}}
        text = trial_yaml(model, comp, knob, value)
        try:
            runner.execute_run(ws, tune["scenario"], tune["target"], run_id=run_id, stop_event=stop,
                               scenario_text=text)
            events = ws.store.get_events(run_id)
            unhealthy = [r["detail"] for r in run_health(model, events)]
            if not any(e.get("kind") == "reply" for e in events):
                unhealthy.append("no replies were observed")
            trial.update(measure(model, deadlines, events))
            if unhealthy:
                trial["error"] = "; ".join(unhealthy)
            elif tune["runs_done"] == 0:
                tune["known"] = known_priorities(model, comp, events)
        except runner.RunError as exc:
            trial["error"] = str(exc)
        if stopped():
            return                        # a run cut short is not a measurement
        tune["runs_done"] += 1
        point = points.setdefault(value, {"value": value, "status": "invalid", "trials": []})
        point["trials"].append(trial)
        point["status"] = classify(point["trials"])
        if trial.get("error") and tune["runs_done"] == 1:
            raise TuneError(trial["error"])   # nothing works: say why now, not after every point

    def bisect() -> None:
        while len(points) < MAX_POINTS and not stopped():
            vals = sorted(points)
            gap = next(((a, b) for a, b in zip(vals, vals[1:]) if b - a > 1
                        and (points[a]["status"] == "broken") != (points[b]["status"] == "broken")), None)
            if gap is None:
                return
            run_once(sum(gap) // 2)

    try:
        run_once(tune["current"] if tune["current"] and tune["lo"] <= tune["current"] <= tune["hi"] else tune["lo"])
        if tune["auto_hi"] and tune["known"]:
            tune["hi"] = max(tune["hi"], min(MAX_PRIORITY, tune["known"][-1]["priority"] + MARGIN))
        around = [k["priority"] for k in tune["known"]] + [m["min_sender_priority"] for m in tune["minimums"]]
        for v in first_points(around, tune["lo"], tune["hi"])[:MAX_POINTS]:
            if v not in points and not stopped():
                run_once(v)
        for _ in range(1, tune["repeat"]):
            for v in sorted(points):
                p = points[v]
                clear_failure = p["status"] == "broken" and not any(_may_be_noise(t) for t in p["trials"])
                if not stopped() and not clear_failure and len(p["trials"]) < tune["repeat"]:
                    run_once(v)
        bisect()
        for v in sorted(points):          # points added by the bisection get the same scrutiny
            while (not stopped() and len(points[v]["trials"]) < tune["repeat"]
                   and (points[v]["status"] != "broken" or any(_may_be_noise(t) for t in points[v]["trials"]))):
                run_once(v)
        # Never recommend a priority that was only inferred: measure it as well. If it fails, the
        # band changes and the new recommendation is measured in turn.
        while not stopped() and (band := find_band([points[v] for v in sorted(points)])) is not None:
            best = band["recommended"]
            if len(points.get(best, {"trials": []})["trials"]) >= tune["repeat"] or len(points) >= MAX_POINTS:
                break
            run_once(best)
        tune["state"] = "stopped" if stopped() else "done"
    except TuneError as exc:
        tune["state"], tune["error"] = "failed", str(exc)
    except Exception as exc:              # never leave a map that looks like it is still running
        tune["state"], tune["error"] = "failed", f"{type(exc).__name__}: {exc}"
        tune["finished_at"] = _now()
        publish()
        raise
    tune["finished_at"] = _now()
    publish()
    return tune


# --------------------------------------------------------------------------- keeping the answer

def tuned_scenario(ws: Workspace, tune: dict, value: int | None = None) -> tuple[str, str]:
    """Save the scenario with the recommended priority as a regression test. Returns (name, path)."""
    band = tune.get("band")
    value = value if value is not None else band and band["recommended"]
    if value is None:
        raise TuneError("no priority met every contract, so there is nothing to keep")
    entry = ws.scenario(tune["scenario"])
    if entry is None or not entry.result.ok:
        raise TuneError(f"scenario '{tune['scenario']}' is no longer available")
    doc = yaml.safe_load(trial_yaml(entry.result.model, tune["component"], tune["knob"], value))
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", f"tuned_{tune['scenario']}_{tune['component']}_{value}")[:63]
    doc["scenario"] = name
    where = "the SIMULATOR; confirm it on a QNX target" if tune["simulated"] else f"target {tune['target']}"
    span = f" Every contract held from {band['lo']} to {band['hi']}." if band else ""
    text = (f"# {tune['component']} at priority {value}, chosen by trace tune ({tune['id']}).\n"
            f"# Measured on {where}.{span}\n"
            + yaml.safe_dump(doc, sort_keys=False, default_flow_style=None, width=120))
    check = compile_scenario(text)
    if not check.ok:
        raise TuneError("the tuned scenario does not compile: " + "; ".join(d.format() for d in check.errors))
    return name, ws.save_regression(name, text)
