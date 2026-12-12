"""Background run execution for the HTTP server.

Runs started through ``POST /api/runs`` execute ``trace_qnx.runner.execute_run`` on a worker thread.
The manager keeps a registry of active runs and their stop events (for ``POST .../stop``), refuses
a second concurrent run on the same real target (trace-agent runs one scenario at a time), and makes
sure that a run which fails before the runner could record it still shows up in the store with an
error verdict, so a client streaming it is never left waiting.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from trace_qnx import runner
from trace_qnx.client import parse_target
from trace_qnx.workspace import Workspace

log = logging.getLogger("trace_qnx.server")

SIM_TARGET = "sim"
ORPHAN_GRACE_S = runner.ABORT_GRACE_S + 15.0


def is_orphaned(run: dict, now: float | None = None) -> bool:
    """True for an unfinished run that no process can still be executing.

    A run that is not active in this server may still be live in another process sharing the
    store (``trace run`` while ``trace serve`` watches).  Every runner gives up ``ABORT_GRACE_S``
    after the scenario duration, so an unfinished run older than ``started_at + duration +
    grace`` was abandoned (host crashed or was killed mid-run).
    """
    if run.get("finished_at"):
        return False
    try:
        started = datetime.fromisoformat(str(run.get("started_at")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return True
    duration_s = 0.0
    try:
        from trace_qnx.scenario import compile_scenario
        model = compile_scenario(run.get("scenario_yaml") or "").model or {}
        duration_s = float(model.get("duration_ms") or 0) / 1000.0
    except Exception:
        pass
    return (time.time() if now is None else now) > started + duration_s + ORPHAN_GRACE_S


class RunRejected(Exception):
    """The run cannot be started; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str, **extra) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


@dataclass
class ActiveRun:
    run_id: str
    scenario: str
    target: str
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    started: float = field(default_factory=time.monotonic)
    error: str | None = None
    key: tuple | None = None          # normalised (host, port) of a real target; None for sim


class RunManager:
    def __init__(self, ws: Workspace) -> None:
        self.ws = ws
        self._lock = threading.Lock()
        self._active: dict[str, ActiveRun] = {}

    # ---------------------------------------------------------------------------------- start

    def start(self, scenario_name: str, target: str) -> str:
        entry = self.ws.scenario(scenario_name)
        if entry is None:
            raise RunRejected(404, f"unknown scenario '{scenario_name}'")
        if not entry.result.ok:
            diags = [d.to_dict() for d in entry.result.diagnostics]
            first = next((d for d in entry.result.diagnostics if d.level == "error"), None)
            raise RunRejected(400, f"scenario '{scenario_name}' does not compile"
                                   + (f": {first.message}" if first else ""), diagnostics=diags)
        target = (target or SIM_TARGET).strip()
        key = None
        if target != SIM_TARGET:
            try:
                host, port = parse_target(target)
            except ValueError as exc:
                raise RunRejected(400, str(exc)) from None
            # "localhost:7878", "LOCALHOST" and "127.0.0.1:7878" are the same agent.
            host = host.lower()
            key = ("127.0.0.1" if host in ("localhost", "::1") else host, port)

        run_id = runner.new_run_id(scenario_name)
        run = ActiveRun(run_id=run_id, scenario=scenario_name, target=target, key=key)
        with self._lock:
            if key is not None:
                busy = next((r for r in self._active.values() if r.key == key), None)
                if busy is not None:
                    raise RunRejected(409, f"target {target} is busy with run {busy.run_id}",
                                      run_id=busy.run_id)
            self._active[run_id] = run
        run.thread = threading.Thread(target=self._execute, args=(run,), name=f"trace-run-{run_id}",
                                      daemon=True)
        run.thread.start()
        return run_id

    def _execute(self, run: ActiveRun) -> None:
        try:
            runner.execute_run(self.ws, run.scenario, run.target, run_id=run.run_id,
                               stop_event=run.stop)
        except Exception as exc:                      # RunError and anything unexpected
            run.error = str(exc)
            if not isinstance(exc, runner.RunError):
                log.exception("run %s crashed", run.run_id)
            else:
                log.warning("%s", exc)
            self._record_failure(run, str(exc))
        finally:
            with self._lock:
                self._active.pop(run.run_id, None)

    def _record_failure(self, run: ActiveRun, message: str) -> None:
        """Ensure a failed run is visible and finished in the store."""
        store = self.ws.store
        try:
            existing = store.get_run(run.run_id)
            if existing is None:
                yaml_text = ""
                entry = self.ws.scenario(run.scenario)
                if entry is not None:
                    try:
                        yaml_text = self.ws.read_text(entry.path)
                    except OSError:
                        pass
                store.create_run(run.run_id, run.scenario, run.target, run.target == SIM_TARGET,
                                 yaml_text)
                existing = store.get_run(run.run_id)
            if existing is not None and not existing.get("finished_at"):
                store.finish_run(run.run_id, {"passed": False, "expectations": [], "error": message,
                                              "summary": f"ERROR: {message}"})
        except Exception:                             # never let bookkeeping mask the real error
            log.exception("could not record failure of run %s", run.run_id)

    # ---------------------------------------------------------------------------------- query

    def is_active(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._active

    def error(self, run_id: str) -> str | None:
        with self._lock:
            run = self._active.get(run_id)
        return run.error if run else None

    def active_ids(self) -> list[str]:
        with self._lock:
            return list(self._active)

    def stop(self, run_id: str) -> bool:
        with self._lock:
            run = self._active.get(run_id)
        if run is None:
            return False
        run.stop.set()
        return True

    def shutdown(self, timeout: float = 5.0) -> None:
        """Stop every active run and wait (bounded) for their evidence to be stored."""
        with self._lock:
            runs = list(self._active.values())
        for run in runs:
            run.stop.set()
        deadline = time.monotonic() + timeout
        for run in runs:
            if run.thread is not None:
                run.thread.join(max(0.0, deadline - time.monotonic()))
