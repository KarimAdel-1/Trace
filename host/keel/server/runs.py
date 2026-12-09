"""Background run execution for the HTTP server.

Runs started through ``POST /api/runs`` execute ``keel.runner.execute_run`` on a worker thread.
The manager keeps a registry of active runs and their stop events (for ``POST .../stop``), refuses
a second concurrent run on the same real target (keel-agent runs one scenario at a time), and makes
sure that a run which fails before the runner could record it still shows up in the store with an
error verdict, so a client streaming it is never left waiting.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

from keel import runner
from keel.client import parse_target
from keel.workspace import Workspace

log = logging.getLogger("keel.server")

SIM_TARGET = "sim"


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
        if target != SIM_TARGET:
            try:
                parse_target(target)
            except ValueError as exc:
                raise RunRejected(400, str(exc)) from None

        run_id = runner.new_run_id(scenario_name)
        run = ActiveRun(run_id=run_id, scenario=scenario_name, target=target)
        with self._lock:
            if target != SIM_TARGET:
                busy = next((r for r in self._active.values() if r.target == target), None)
                if busy is not None:
                    raise RunRejected(409, f"target {target} is busy with run {busy.run_id}",
                                      run_id=busy.run_id)
            self._active[run_id] = run
        run.thread = threading.Thread(target=self._execute, args=(run,), name=f"keel-run-{run_id}",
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
