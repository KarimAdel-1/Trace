"""Run orchestration: compile, connect, load, run, persist evidence, fetch trace, verdict.

``execute_run`` is used by the CLI (``trace run``) and by the HTTP server (``POST /api/runs``,
on a worker thread). Deployment of component binaries to a remote target is out of scope: the
scenario's launch paths must already exist on the target.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Callable

from trace_qnx.client import AgentClient, AgentError, parse_target
from trace_qnx.events import MalformedEvent, normalize_event
from trace_qnx.scenario import compile_scenario
from trace_qnx.verdict import evaluate
from trace_qnx.workspace import Workspace, WorkspaceError

log = logging.getLogger("trace_qnx.runner")

SIM_TARGET = "sim"
STOP_GRACE_S = 15.0       # after duration_ms, ask the agent to STOP if run_end has not arrived
ABORT_GRACE_S = 30.0      # after duration_ms, give up waiting for run_end
CONNECT_TIMEOUT_S = 10.0

EventCallback = Callable[[dict], None]


class RunError(Exception):
    """A run could not be started or completed (the stored run carries the reason)."""


def new_run_id(scenario_name: str) -> str:
    """``<scenario-slug>-<YYYYmmdd-HHMMSS>-<4 hex>``; always matches ``[A-Za-z0-9_-]{1,40}``."""
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", scenario_name).strip("-_") or "run"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{slug[:19].rstrip('-_')}-{stamp}-{secrets.token_hex(2)}"


def _contract_meta(ws: Workspace, contract_ids: list[str]) -> dict:
    """Host-side context stored with the run: contract models (for deadlines/decoding in reports)."""
    models = {}
    for cid in contract_ids:
        entry = ws.contract(cid)
        if entry is not None and entry.result.ok:
            models[cid] = entry.result.model
    deadlines = {}
    for model in models.values():
        for msg in model.get("messages") or []:
            if msg.get("reply_within_us") is not None:
                deadlines[msg["id"]] = msg["reply_within_us"]
    return {"contracts": models, "deadlines_us": deadlines}


def execute_run(ws: Workspace, scenario_name: str, target: str, run_id: str | None = None,
                on_event: EventCallback | None = None,
                stop_event: threading.Event | None = None, *, scenario_text: str | None = None) -> str:
    """Execute ``scenario_name`` on ``target`` (``"sim"`` or ``"host:port"``); returns the run id.

    Every event is stored as it arrives and passed to ``on_event``. Setting ``stop_event`` ends
    the run early (the agent emits ``run_end`` with reason ``stopped``). The verdict is computed
    and stored when the run ends. On failure the run is still stored, with a failed verdict
    carrying the error, and RunError is raised.

    ``scenario_text`` runs a variant of the named scenario that is not saved in the workspace.
    """
    entry = ws.scenario(scenario_name)
    if entry is None:
        raise RunError(f"unknown scenario '{scenario_name}'")
    result, source = entry.result, scenario_text
    if source is None:
        source = ws.read_text(entry.path)
    else:
        result = compile_scenario(source, contracts=ws.contract_models())
    if not result.ok:
        first = next((d for d in result.diagnostics if d.level == "error"), None)
        raise RunError(f"scenario '{scenario_name}' does not compile: "
                       f"{first.format(ws.relpath(entry.path)) if first else 'see diagnostics'}")
    model = result.model
    try:
        kct = ws.bundle_kct(model["contracts"])
    except WorkspaceError as exc:
        raise RunError(str(exc)) from exc

    run_id = run_id or new_run_id(scenario_name)
    simulated = target == SIM_TARGET
    store = ws.store
    meta = _contract_meta(ws, model["contracts"])
    meta["kct"] = kct
    meta["kst"] = result.kst
    store.create_run(run_id, model["name"], target, simulated, source, meta=meta)

    events: list[dict] = []
    sim_server = None
    client: AgentClient | None = None
    watcher_done = threading.Event()
    try:
        if simulated:
            from trace_qnx.sim import SimulatorServer  # lazy: the simulator is optional at import time
            sim_server = SimulatorServer(host="127.0.0.1", port=0)
            host, port = "127.0.0.1", sim_server.start()
        else:
            host, port = parse_target(target)
        client = AgentClient(host, port, timeout=CONNECT_TIMEOUT_S)
        client.hello()
        client.load(kct)
        client.scenario(result.kst)
        client.run(run_id)

        duration_s = model["duration_ms"] / 1000.0
        speed = _sim_speed() if simulated else 1.0
        started = time.monotonic()
        stop_at = started + duration_s / speed + STOP_GRACE_S
        abort_at = started + duration_s / speed + ABORT_GRACE_S

        def watch() -> None:
            # Sends STOP when the user asks, or when the agent overruns the scenario duration.
            stop_sent = False
            while not watcher_done.is_set():
                user_stop = stop_event is not None and stop_event.is_set()
                if not stop_sent and (user_stop or time.monotonic() >= stop_at):
                    try:
                        client.stop(wait=False)
                    except AgentError as exc:
                        log.warning("STOP failed: %s", exc)
                    stop_sent = True
                watcher_done.wait(0.1)

        watcher = threading.Thread(target=watch, name=f"trace-run-watch-{run_id}", daemon=True)
        watcher.start()

        trace_available = False
        dropped = 0
        for raw in client.events(deadline=abort_at):
            try:
                ev = normalize_event(raw)
            except MalformedEvent as exc:
                # Not storable (no seq). Keep going: one bad line must not lose the whole run.
                dropped += 1
                if dropped <= 5:
                    log.warning("run %s: dropped an event from the agent: %s", run_id, exc)
                if raw.get("kind") != "run_end":
                    continue
                raise AgentError(f"agent sent run_end without an integer seq: {str(raw)[:120]}")
            events.append(ev)
            store.add_event(run_id, ev)
            if ev.get("kind") == "trace" and (ev.get("state") == "stopped" or ev.get("nbytes")):
                trace_available = True
            if on_event is not None:
                try:
                    on_event(ev)
                except Exception:  # a broken UI callback must never lose evidence
                    log.exception("on_event callback failed")
        watcher_done.set()

        if trace_available and model.get("trace"):
            try:
                data = client.fetch_trace(run_id)
                path = ws.trace_path(run_id)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(data)
            except (AgentError, OSError) as exc:
                log.warning("could not fetch kernel trace for %s: %s", run_id, exc)

        verdict = evaluate(model, events)
        if dropped:
            # Evidence is incomplete (a dropped event may have been a violation): never pass.
            verdict["dropped_events"] = dropped
            verdict["expectations"].append({
                "text": "every event from the agent was well-formed", "passed": False,
                "detail": f"{dropped} event{'s' if dropped != 1 else ''} without an integer seq "
                          f"could not be stored; evidence is incomplete", "evidence": []})
            verdict["passed"] = False
            failed = sum(1 for r in verdict["expectations"] if not r["passed"])
            verdict["summary"] = f"FAIL: {failed} of {len(verdict['expectations'])} expectations failed"
        store.finish_run(run_id, verdict)
        return run_id
    except Exception as exc:
        # Whatever went wrong (agent disconnect, garbage, a bug here), the stored run must end
        # up finished with an error verdict - never left looking like it is still running.
        expected = isinstance(exc, (AgentError, OSError, ValueError, ImportError))
        if not expected:
            log.exception("run %s crashed", run_id)
        try:
            verdict = evaluate(model, events)
        except Exception:
            verdict = {"expectations": [], "violations": 0}
        verdict["passed"] = False
        verdict["error"] = str(exc) if expected else f"{type(exc).__name__}: {exc}"
        verdict["summary"] = f"ERROR: {verdict['error']}"
        try:
            store.finish_run(run_id, verdict)
        except Exception:
            log.exception("could not record the failure of run %s", run_id)
        raise RunError(f"run {run_id} failed: {verdict['error']}") from exc
    finally:
        watcher_done.set()
        if client is not None:
            client.close()
        if sim_server is not None:
            try:
                sim_server.stop()
            except Exception:
                log.exception("simulator did not stop cleanly")


def _sim_speed() -> float:
    try:
        return max(1.0, float(os.environ.get("TRACE_SIM_SPEED", "1")))
    except ValueError:
        return 1.0
