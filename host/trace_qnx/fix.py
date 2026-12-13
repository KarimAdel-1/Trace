"""``trace fix``: an AI model proposes a change, Trace tests it, and the contracts decide.

The loop runs the scenario once as it is, gives the model the measurements, and asks for one
change of priorities together with a prediction. Trace checks the proposal against the rules below,
runs it on the target, and gives the model the measured result. It ends when a change has met every
contract in every confirmation run, when the model concludes that no priority can help, or when the
experiments are used up.

What keeps it honest:

* The model can change only the priorities of observed components. It cannot touch a contract, the
  load, a fault, or a component's other arguments, so it cannot pass by making the test easier.
* It never sees the scenario's name, description or comments, which may give the answer away.
* Only the contract engine decides whether a change worked. Nothing the model writes can.
* Every experiment is a stored run, and predictions are kept next to what was measured.
"""

from __future__ import annotations

import re
import secrets
import threading
from datetime import datetime, timezone
from typing import Any, Callable

from trace_qnx import runner, tune as tuning, why
from trace_qnx.scenario import compile_scenario
from trace_qnx.verdict import run_health
from trace_qnx.workspace import Workspace, WorkspaceError

MAX_USER_PRIORITY = 63      # the highest an unprivileged QNX thread may use
MAX_REJECTED = 3            # proposals that break a rule, in one fix
FIX_ID_RE = re.compile(r"^fix-[A-Za-z0-9_-]{1,60}$")
OUTCOMES = ("fixed", "nothing_to_fix", "no_priority_fix", "not_found")


class FixError(Exception):
    pass


# --------------------------------------------------------------------------- stored documents

def _path(ws: Workspace, fix_id: str):
    return ws.data_dir / "fixes" / f"{fix_id}.json"


def save(ws: Workspace, doc: dict) -> None:
    tuning.write_doc(_path(ws, doc["id"]), doc)


def load(ws: Workspace, fix_id: str) -> dict | None:
    return tuning.read_doc(_path(ws, fix_id)) if FIX_ID_RE.match(fix_id) else None


def seconds_since_update(ws: Workspace, fix_id: str) -> float:
    return tuning.doc_age(_path(ws, fix_id))


def list_fixes(ws: Workspace) -> list[dict]:
    folder = ws.data_dir / "fixes"
    docs = [d for p in folder.glob("fix-*.json") if (d := load(ws, p.stem))] if folder.is_dir() else []
    return sorted(docs, key=lambda d: d["started_at"], reverse=True)


# --------------------------------------------------------------------------- what may change

def adjustable(model: dict) -> dict[str, tuple[str, int | None]]:
    """``component -> (knob, current priority)`` for every component the model may change."""
    out = {}
    for e in model["launch"]:
        if e.get("observe", True):        # unobserved components are the load
            _, knob = tuning.resolve_vary(model, e["component"])
            out[e["component"]] = (knob, tuning.knob_value(e, knob))
    return out


def check_proposal(answer: dict, knobs: dict[str, tuple[str, int | None]],
                   tried: list[dict[str, int]]) -> tuple[dict[str, int], str | None]:
    """``(changes, problem)``. The changes leave out those that equal the original priority."""
    changes: dict[str, int] = {}
    for c in answer["changes"]:
        comp, prio = c.get("component"), c.get("priority")
        if comp not in knobs:
            return {}, f"'{comp}' is not an adjustable component"
        if isinstance(prio, bool) or not isinstance(prio, int) or not 1 <= prio <= MAX_USER_PRIORITY:
            return {}, f"priority {prio} of '{comp}' is outside 1 to {MAX_USER_PRIORITY}"
        if comp in changes:
            return {}, f"'{comp}' is listed twice"
        changes[comp] = prio
    changes = {c: p for c, p in changes.items() if p != knobs[c][1]}
    if not changes:
        return {}, "it changes nothing"
    if changes in tried:
        return {}, "this experiment has already been run"
    return changes, None


# --------------------------------------------------------------------------- what the model sees

def _traffic(events: list[dict]) -> list[dict]:
    found: dict[tuple, dict] = {}
    for e in events:
        if e.get("kind") != "msg":
            continue
        src, dst = e.get("src") or {}, e.get("dst") or {}
        row = found.setdefault((e.get("msg_id"), src.get("comp"), dst.get("comp")), {"n": 0, "prio": set()})
        row["n"] += 1
        if isinstance(src.get("prio"), int):
            row["prio"].add(src["prio"])
    return [{"message": m, "from": a, "to": b, "count": r["n"], "sender_priorities": sorted(r["prio"])}
            for (m, a, b), r in sorted(found.items(), key=lambda kv: str(kv[0]))]


def _result(trials: list[dict]) -> dict:
    """A result as the model gets it: the failing run if there is one, else the last."""
    shown = next((t for t in trials if t["violations"]), trials[-1])
    return {"every_contract_met": not shown["violations"], "runs": len(trials),
            "broken_rules": shown["violations"], "latency": shown["latency"],
            "late_reply_causes": [{k: c[k] for k in ("message", "count", "sentence")} for c in shown["causes"]]}


def facts(doc: dict, model: dict, contracts: dict[str, dict], traffic: list[dict]) -> dict[str, Any]:
    knobs = adjustable(model)
    return {
        "simulated": doc["simulated"],
        "components": [{"name": e["component"], "adjustable": e["component"] in knobs,
                        "priority": knobs[e["component"]][1] if e["component"] in knobs
                        else tuning.knob_value(e, tuning.resolve_vary(model, e["component"])[1]),
                        "arguments": e["args"]} for e in model["launch"]],
        "traffic": traffic,
        "contracts": [{"service": c.get("service"), "messages": [
            {"message": m["id"], "reply_within_us": m.get("reply_within_us"),
             "min_sender_priority": m.get("min_sender_priority")} for m in c.get("messages") or []]}
            for c in contracts.values()],
        "original": _result(doc["baseline"]),
        "experiments": [{"changes": x["changes"], "predictions": [
            {k: p[k] for k in ("message", "predicted", "measured")} for p in x["predictions"]],
            "result": _result(x["trials"])} for x in doc["experiments"]],
        "rejected": [{k: r[k] for k in ("changes", "problem")} for r in doc["rejected"]],
        "experiments_left": doc["max_experiments"] - len(doc["experiments"]),
    }


def score(predictions: list[dict], trials: list[dict]) -> list[dict]:
    """Each prediction next to the measurement. A deadline is met if no run had a late or missing reply."""
    told = {p.get("message"): bool(p.get("deadline_met")) for p in predictions}
    out = []
    for msg in sorted({m for t in trials for m in t["latency"]}):
        broken = any(v["message"] == msg and v["rule"].startswith("timing.") for t in trials for v in t["violations"])
        met = not broken and not any(t["latency"].get(msg, {}).get("late") for t in trials)
        out.append({"message": msg, "predicted": told.get(msg), "measured": met})
    return out


# --------------------------------------------------------------------------- the loop

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def prepare(ws: Workspace, scenario: str, target: str, *, experiments: int = 5,
            repeat: int = 3) -> tuple[dict, dict]:
    """Validate the request. Returns ``(fix document, scenario model)`` without running anything."""
    entry = ws.scenario(scenario)
    if entry is None:
        raise FixError(f"unknown scenario '{scenario}'")
    if not entry.result.ok:
        raise FixError(f"scenario '{scenario}' does not compile")
    model = entry.result.model
    if not 1 <= experiments <= 20:
        raise FixError("experiments must be between 1 and 20")
    if not 1 <= repeat <= 50:
        raise FixError("repeat must be between 1 and 50")
    if not adjustable(model):
        raise FixError(f"scenario '{scenario}' launches no observed component whose priority could change")
    try:
        ws.bundle_kct(model["contracts"])
    except WorkspaceError as exc:
        raise FixError(str(exc)) from None
    return {
        "id": f"fix-{scenario[:24]}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}",
        "scenario": scenario, "target": target, "simulated": target == runner.SIM_TARGET,
        "max_experiments": experiments, "repeat": repeat, "started_at": _now(), "finished_at": None,
        "state": "running", "phase": "baseline", "error": None, "model": None, "usage": {}, "runs_done": 0,
        "original": {c: p for c, (_, p) in adjustable(model).items()},
        "baseline": [], "experiments": [], "rejected": [], "pending": None, "outcome": None, "answer": None,
    }, model


def execute(ws: Workspace, doc: dict, model: dict, *, client: Any = None,
            on_update: Callable[[dict], None] | None = None, stop: threading.Event | None = None) -> dict:
    """Run the loop. The document is saved after every step."""
    from trace_qnx.ai import AIError
    from trace_qnx.ai.propose import make_client, propose_change

    contracts = {c: ws.contract(c).result.model for c in model["contracts"]}
    deadlines = {m["id"]: m["reply_within_us"] for c in contracts.values() for m in c.get("messages") or []
                 if m.get("reply_within_us")}
    knobs = adjustable(model)
    traffic: list[dict] = []

    def publish(phase: str) -> None:
        doc["phase"] = phase
        save(ws, doc)
        if on_update is not None:
            on_update(doc)

    def stopped() -> bool:
        return stop is not None and stop.is_set()

    def run_once(changes: dict[str, int]) -> dict | None:
        """One measured run, or None if it was cut short."""
        label = "_".join(f"{c}_{p}" for c, p in changes.items()) or "original"
        name = re.sub(r"[^A-Za-z0-9_-]+", "_", f"fix_{label}")[:40]
        run_id = runner.new_run_id(name)
        text = tuning.variant_yaml(model, [(c, knobs[c][0], p) for c, p in changes.items()], name=name,
                                   description=f"{model['name']} with {label}", trace=True)
        runner.execute_run(ws, doc["scenario"], doc["target"], run_id=run_id, stop_event=stop, scenario_text=text)
        if stopped():
            return None
        events = ws.store.get_events(run_id)
        unhealthy = [r["detail"] for r in run_health(model, events)]
        if not any(e.get("kind") == "reply" for e in events):
            unhealthy.append("no replies were observed")
        if unhealthy:
            raise FixError("; ".join(unhealthy))
        if not traffic:
            traffic.extend(_traffic(events))
        try:
            causes = why.summarize(ws, ws.store.get_run(run_id), events) if why.late_replies(events) else []
        except why.WhyError:
            causes = []                   # no kernel trace: simulated, or the target could not record one
        doc["runs_done"] += 1
        return {"run_id": run_id, **tuning.measure(model, deadlines, events), "causes": causes}

    def confirm(changes: dict[str, int], trials: list[dict], phase: str) -> None:
        """Repeat until a run breaks a contract or ``repeat`` runs in a row met every one."""
        while len(trials) < doc["repeat"] and not (trials and trials[-1]["violations"]) and not stopped():
            publish(phase)
            trial = run_once(changes)
            if trial:
                trials.append(trial)

    def finish(outcome: str, **answer: Any) -> None:
        doc["outcome"], doc["answer"] = outcome, answer

    def loop() -> None:
        confirm({}, doc["baseline"], "baseline")
        if stopped():
            return
        if not doc["baseline"][-1]["violations"]:
            return finish("nothing_to_fix")
        ai = client or make_client()
        while not stopped() and len(doc["experiments"]) < doc["max_experiments"]:
            publish("thinking")
            answer = propose_change(facts(doc, model, contracts, traffic), client=ai)
            doc["model"] = answer["model"]
            for k, v in answer["usage"].items():
                doc["usage"][k] = doc["usage"].get(k, 0) + v
            if stopped():
                return
            if answer["action"] == "no_priority_fix":
                return finish("no_priority_fix", **{k: answer[k] for k in ("diagnosis", "reason", "advice")})
            changes, problem = check_proposal(answer, knobs, [x["changes"] for x in doc["experiments"]])
            if problem:
                doc["rejected"].append({"changes": answer["changes"], "problem": problem})
                if len(doc["rejected"]) >= MAX_REJECTED:
                    raise FixError(f"the model's proposals keep breaking the rules; the last one: {problem}")
                continue
            exp = {"changes": changes, "diagnosis": answer["diagnosis"], "reason": answer["reason"],
                   "predictions": [], "trials": [], "status": "running"}
            # Predictions are stored before the run, so they cannot be adjusted to fit it.
            exp["predictions"] = [{"message": p.get("message"), "predicted": bool(p.get("deadline_met")),
                                   "measured": None} for p in answer["predictions"]]
            doc["pending"] = exp
            confirm(changes, exp["trials"], "testing")
            doc["pending"] = None
            if stopped():
                return
            exp["predictions"] = score(answer["predictions"], exp["trials"])
            exp["status"] = "held" if not exp["trials"][-1]["violations"] else "broken"
            doc["experiments"].append(exp)
            if exp["status"] == "held":
                return finish("fixed", changes=changes, diagnosis=exp["diagnosis"], reason=exp["reason"])
        if not stopped():
            finish("not_found")

    try:
        loop()
        doc["state"] = "stopped" if stopped() else "done"
    except (FixError, AIError, runner.RunError) as exc:
        doc["state"], doc["error"] = ("stopped", None) if stopped() else ("failed", str(exc))
    except Exception as exc:              # never leave a document that looks like it is still running
        doc["state"], doc["error"] = "failed", f"{type(exc).__name__}: {exc}"
        raise
    finally:
        doc["pending"], doc["finished_at"] = None, _now()
        publish("finished")
    return doc


# --------------------------------------------------------------------------- keeping the answer

def fixed_scenario(ws: Workspace, doc: dict) -> tuple[str, str]:
    """Save the scenario with the tested change as a regression test. Returns (name, path)."""
    if doc.get("outcome") != "fixed":
        raise FixError("no change met every contract, so there is nothing to keep")
    entry = ws.scenario(doc["scenario"])
    if entry is None or not entry.result.ok:
        raise FixError(f"scenario '{doc['scenario']}' is no longer available")
    model, changes = entry.result.model, doc["answer"]["changes"]
    knobs = adjustable(model)
    label = "_".join(f"{c}_{p}" for c, p in changes.items())
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", f"fixed_{doc['scenario']}_{label}")[:63]
    what = ", ".join(f"{c} at priority {p}" for c, p in changes.items())
    where = "the SIMULATOR; confirm it on a QNX target" if doc["simulated"] else f"target {doc['target']}"
    runs = len(doc["experiments"][-1]["trials"])
    text = (f"# {what}: proposed by {doc['model']}, tested by trace fix ({doc['id']}).\n"
            f"# Every contract held in {runs} of {runs} runs on {where}.\n"
            + tuning.variant_yaml(model, [(c, knobs[c][0], p) for c, p in changes.items()], name=name,
                                  description=f"{doc['scenario']} with {what}", trace=False))
    check = compile_scenario(text)
    if not check.ok:
        raise FixError("the fixed scenario does not compile: " + "; ".join(d.format() for d in check.errors))
    return name, ws.save_regression(name, text)
