"""Endpoint implementations for the Trace HTTP API (PROTOCOL.md section 6).

Transport-independent: each handler takes parsed inputs and returns a :class:`Reply` or raises
:class:`ApiError`.  HTTP plumbing, streaming and static files live in :mod:`trace_qnx.server.app`.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import trace_qnx
from trace_qnx import demo, fix as fixing, tune as tuning, why
from trace_qnx.contracts import compile_yaml
from trace_qnx.workspace import Workspace, WorkspaceError

from .runs import SIM_TARGET, RunManager, RunRejected, is_orphaned

log = logging.getLogger("trace_qnx.server")

CONTRACT_ID_RE = re.compile(r"^[a-z0-9_]{1,63}$")
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,63}$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
TARGET_RE = re.compile(r"^(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(:\d{1,5})?$")


class ApiError(Exception):
    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra

    def body(self) -> dict:
        return {"error": self.message, **self.extra}


@dataclass
class Reply:
    status: int = 200
    body: Any = None                       # JSON-serialisable, or bytes/str with content_type
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)


def _diags(result) -> list[dict]:
    return [d.to_dict() for d in (result.diagnostics or [])]


def _compile_payload(result) -> dict:
    return {"ok": bool(result.ok), "kct": result.kct or "", "model": result.model,
            "diagnostics": _diags(result)}


def _require_str(body: dict, key: str, *, optional: bool = False, max_len: int = 1_000_000) -> str | None:
    value = body.get(key)
    if value is None:
        if optional:
            return None
        raise ApiError(400, f"missing '{key}'")
    if not isinstance(value, str):
        raise ApiError(400, f"'{key}' must be a string")
    if len(value) > max_len:
        raise ApiError(413, f"'{key}' is too large (max {max_len} characters)")
    return value


class TraceApi:
    def __init__(self, ws: Workspace, runs: RunManager) -> None:
        self.ws = ws
        self.runs = runs

    # -------------------------------------------------------------------------------- status

    def status(self) -> Reply:
        ai_enabled, ai_model = self._ai_state()
        return Reply(body={
            "version": getattr(trace_qnx, "__version__", "0.1.0"),
            "ai_enabled": ai_enabled,
            "ai_model": ai_model,
            "workspace": str(self.ws.root),
            "targets": self._targets(),
            "active_runs": self.runs.active_ids(),
            "recorded": demo.note(self.ws),
        })

    def targets(self) -> Reply:
        return Reply(body=self._targets())

    def _targets(self) -> list[dict]:
        """Simulator first, then configured targets (``TRACE_TARGETS`` env, comma separated, and
        ``<ws>/.trace/targets.json``), then real targets that past runs used."""
        from trace_qnx.sim.server import TARGET_INFO as SIM_INFO
        # The simulator is in-process, so its HELLO info is known without connecting.
        out = [{"id": SIM_TARGET, "label": "Simulator", "simulated": True, "info": dict(SIM_INFO)}]
        seen = {SIM_TARGET}

        def add(tid: str, label: str | None = None, source: str = "config") -> None:
            tid = tid.strip()
            if not tid or tid in seen or not TARGET_RE.match(tid):
                return
            seen.add(tid)
            out.append({"id": tid, "label": label or f"QNX target {tid}", "simulated": False,
                        "source": source})

        for tid in os.environ.get("TRACE_TARGETS", "").split(","):
            add(tid, source="env")
        cfg = self.ws.root / ".trace" / "targets.json"
        if cfg.is_file():
            try:
                data = json.loads(cfg.read_text(encoding="utf-8"))
                for item in data if isinstance(data, list) else []:
                    if isinstance(item, str):
                        add(item)
                    elif isinstance(item, dict) and isinstance(item.get("id"), str):
                        add(item["id"], item.get("label") if isinstance(item.get("label"), str) else None)
            except (OSError, ValueError) as exc:
                log.warning("ignoring %s: %s", cfg, exc)
        if demo.note(self.ws) is not None:
            return out                                  # the recorded runs used a target nobody here can reach
        try:
            for run in self.ws.store.list_runs():
                if run.get("target") and run["target"] != SIM_TARGET:
                    add(run["target"], source="history")
        except Exception:                               # a broken DB must not hide the simulator
            log.exception("could not list runs for targets")
        return out

    @staticmethod
    def _ai_state() -> tuple[bool, str | None]:
        try:
            from trace_qnx import ai
        except Exception:                               # optional module
            return False, None
        try:
            return bool(ai.is_enabled()), ai.model_name()
        except Exception:
            return False, None

    # ----------------------------------------------------------------------------- contracts

    def list_contracts(self) -> Reply:
        out = []
        for c in self.ws.contracts():
            model = c.result.model or {}
            out.append({
                "id": c.id, "service": c.service, "path": self.ws.relpath(c.path),
                "messages": len(model.get("messages") or []),
                "replies": len(model.get("replies") or []),
                "pulses": len(model.get("pulses") or []),
                "description": model.get("description"),
                "version": model.get("version"),
                "ok": bool(c.result.ok),
                "diagnostics": _diags(c.result),
            })
        return Reply(body=out)

    def get_contract(self, cid: str) -> Reply:
        entry = self.ws.contract(cid)
        if entry is None:
            raise ApiError(404, f"unknown contract '{cid}'")
        return Reply(body={
            "id": entry.id, "service": entry.service, "path": self.ws.relpath(entry.path),
            "yaml": self.ws.read_text(entry.path), **_compile_payload(entry.result),
        })

    def compile_contract(self, body: dict) -> Reply:
        text = _require_str(body, "yaml")
        return Reply(body=_compile_payload(compile_yaml(text)))

    def put_contract(self, cid: str, body: dict) -> Reply:
        if not CONTRACT_ID_RE.match(cid):
            raise ApiError(400, "contract id must match [a-z0-9_]+ (at most 63 characters)")
        text = _require_str(body, "yaml")
        result = compile_yaml(text)
        declared = (result.model or {}).get("id")
        if declared and declared != cid:
            raise ApiError(400, f"the YAML declares contract '{declared}' but the URL names '{cid}'",
                           **_compile_payload(result))
        entry = self.ws.contract(cid)
        path = Path(entry.path) if entry is not None else self.ws.root / "contracts" / f"{cid}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
        return Reply(status=200 if entry is not None else 201,
                     body={"id": cid, "path": self.ws.relpath(path), "saved": True,
                           **_compile_payload(result)})

    # ----------------------------------------------------------------------------- scenarios

    def list_scenarios(self) -> Reply:
        out = []
        for s in self.ws.scenarios():
            model = s.result.model or {}
            out.append({
                "name": s.name, "path": self.ws.relpath(s.path), "description": s.description,
                "is_regression": s.is_regression, "ok": bool(s.result.ok),
                "contracts": model.get("contracts") or [], "duration_ms": model.get("duration_ms"),
                "diagnostics": _diags(s.result),
            })
        return Reply(body=out)

    def get_scenario(self, name: str) -> Reply:
        entry = self.ws.scenario(name)
        if entry is None:
            raise ApiError(404, f"unknown scenario '{name}'")
        return Reply(body={
            "name": entry.name, "path": self.ws.relpath(entry.path), "description": entry.description,
            "is_regression": entry.is_regression, "yaml": self.ws.read_text(entry.path),
            "kst": entry.result.kst or "", "ok": bool(entry.result.ok), "model": entry.result.model,
            "diagnostics": _diags(entry.result),
        })

    # ---------------------------------------------------------------------------------- runs

    def start_run(self, body: dict) -> Reply:
        scenario = _require_str(body, "scenario", max_len=200)
        target = _require_str(body, "target", optional=True, max_len=200) or SIM_TARGET
        try:
            run_id = self.runs.start(scenario, target)
        except RunRejected as exc:
            raise ApiError(exc.status, exc.message, **exc.extra) from None
        return Reply(status=201, body={"run_id": run_id})

    def list_runs(self) -> Reply:
        out = []
        for r in self.ws.store.list_runs():
            out.append(self._run_summary(r))
        return Reply(body=out)

    def _run_summary(self, r: dict) -> dict:
        active = self.runs.is_active(r["run_id"])
        passed = r.get("verdict_passed")
        if active:
            verdict = "running"
        elif r.get("finished_at") is None and passed is None:
            # Not executing here: live in another process (trace run), or abandoned by a host
            # that stopped or crashed mid-run.
            full = r if "scenario_yaml" in r else (self.ws.store.get_run(r["run_id"]) or r)
            verdict = "interrupted" if is_orphaned(full) else "running"
        else:
            verdict = "passed" if passed else "failed"
        return {**r, "verdict": verdict, "passed": passed, "active": active}

    # --------------------------------------------------------------------------------- tunes

    def start_tune(self, body: dict) -> Reply:
        options: dict[str, Any] = {}
        for key, name in (("lo", "lo"), ("hi", "hi"), ("repeat", "repeat")):
            value = body.get(key)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise ApiError(400, f"'{key}' must be an integer")
            options[name] = value
        try:
            tune_id = self.runs.start_tune(
                _require_str(body, "scenario", max_len=200),
                _require_str(body, "target", optional=True, max_len=200) or SIM_TARGET,
                _require_str(body, "vary", optional=True, max_len=100), **options)
        except RunRejected as exc:
            raise ApiError(exc.status, exc.message, **exc.extra) from None
        return Reply(status=201, body={"tune_id": tune_id})

    def _load_tune(self, tune_id: str) -> dict:
        tune = tuning.load(self.ws, tune_id)
        if tune is None:
            raise ApiError(404, f"unknown tune '{tune_id}'")
        if tune["state"] == "running" and not self.runs.tune_active(tune_id):
            # Run by "trace tune" in another process, or by a host that was killed.
            age = tuning.seconds_since_update(self.ws, tune_id)
            if age > 120:
                tune["state"] = "stopped"
        return tune

    def list_tunes(self) -> Reply:
        keep = ("id", "scenario", "component", "target", "simulated", "state", "started_at", "band", "runs_done")
        return Reply(body=[{k: t.get(k) for k in keep} for t in tuning.list_tunes(self.ws)])

    def get_tune(self, tune_id: str) -> Reply:
        return Reply(body=self._load_tune(tune_id))

    def stop_tune(self, tune_id: str) -> Reply:
        self._load_tune(tune_id)
        ok = self.runs.stop_tune(tune_id)
        return Reply(body={"ok": ok, "detail": "stop requested" if ok else "not running in this server"})

    def save_tune(self, tune_id: str) -> Reply:
        try:
            name, path = tuning.tuned_scenario(self.ws, self._load_tune(tune_id))
        except (tuning.TuneError, WorkspaceError) as exc:
            raise ApiError(400, str(exc)) from None
        return Reply(status=201, body={"name": name, "path": self.ws.relpath(path)})

    # --------------------------------------------------------------------------------- fixes

    def start_fix(self, body: dict) -> Reply:
        self._ai_module()
        options: dict[str, Any] = {}
        for key in ("experiments", "repeat"):
            value = body.get(key)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise ApiError(400, f"'{key}' must be an integer")
            options[key] = value
        try:
            fix_id = self.runs.start_fix(
                _require_str(body, "scenario", max_len=200),
                _require_str(body, "target", optional=True, max_len=200) or SIM_TARGET, **options)
        except RunRejected as exc:
            raise ApiError(exc.status, exc.message, **exc.extra) from None
        return Reply(status=201, body={"fix_id": fix_id})

    def _load_fix(self, fix_id: str) -> dict:
        doc = fixing.load(self.ws, fix_id)
        if doc is None:
            raise ApiError(404, f"unknown fix '{fix_id}'")
        if doc["state"] == "running" and not self.runs.tune_active(fix_id):
            # Run by "trace fix" in another process, or by a host that was killed. The model may think for minutes.
            if fixing.seconds_since_update(self.ws, fix_id) > 600:
                doc["state"] = "stopped"
        return doc

    def list_fixes(self) -> Reply:
        keep = ("id", "scenario", "target", "simulated", "state", "started_at", "outcome", "runs_done", "model")
        return Reply(body=[{**{k: d.get(k) for k in keep}, "experiments": len(d["experiments"])}
                           for d in fixing.list_fixes(self.ws)])

    def get_fix(self, fix_id: str) -> Reply:
        return Reply(body=self._load_fix(fix_id))

    def stop_fix(self, fix_id: str) -> Reply:
        self._load_fix(fix_id)
        ok = self.runs.stop_tune(fix_id)
        return Reply(body={"ok": ok, "detail": "stop requested" if ok else "not running in this server"})

    def save_fix(self, fix_id: str) -> Reply:
        try:
            name, path = fixing.fixed_scenario(self.ws, self._load_fix(fix_id))
        except (fixing.FixError, WorkspaceError) as exc:
            raise ApiError(400, str(exc)) from None
        return Reply(status=201, body={"name": name, "path": self.ws.relpath(path)})

    def _load_run(self, run_id: str) -> dict:
        if not RUN_ID_RE.match(run_id):
            raise ApiError(400, "invalid run id")
        run = self.ws.store.get_run(run_id)
        if run is None:
            raise ApiError(404, f"unknown run '{run_id}'")
        return run

    def get_run(self, run_id: str, since: int = 0, limit: int | None = None) -> Reply:
        """The run, its events and verdict.  ``since``/``limit`` page through the events of a big
        run (``?since=<seq>&limit=<n>``); ``next_since`` is set when more events follow."""
        run = self._load_run(run_id)
        paged = since > 0 or limit is not None
        events = self.ws.store.get_events(run_id, since_seq=since, limit=limit)
        verdict = run.get("verdict")
        active = self.runs.is_active(run_id)
        if verdict is None:
            all_events = self.ws.store.get_events(run_id) if paged else events
            verdict = self._provisional_verdict(run, all_events)
        summary = self._run_summary(run)
        run_out = {k: v for k, v in run.items() if k != "verdict"}
        run_out.update(active=active, verdict_state=summary["verdict"],
                       trace_available=self._trace_file(run_id) is not None,
                       why_available=why.available(self.ws, run))
        body = {"run": run_out, "events": events, "verdict": verdict}
        if paged:
            body["next_since"] = (events[-1]["seq"] if limit is not None and len(events) >= limit and events
                                  else None)
        return Reply(body=body)

    @staticmethod
    def _provisional_verdict(run: dict, events: list[dict]) -> dict | None:
        """Verdict so far for a run that is still going (marked ``provisional``)."""
        try:
            from trace_qnx.scenario import compile_scenario
            from trace_qnx.verdict import evaluate
            result = compile_scenario(run.get("scenario_yaml") or "")
            if not result.ok:
                return None
            verdict = evaluate(result.model, events)
            verdict["provisional"] = True
            return verdict
        except Exception:
            log.exception("provisional verdict failed")
            return None

    def stop_run(self, run_id: str) -> Reply:
        run = self._load_run(run_id)
        if self.runs.stop(run_id):
            return Reply(body={"ok": True, "detail": "stop requested"})
        detail = "run already finished" if run.get("finished_at") else "run is not active in this server"
        return Reply(body={"ok": False, "detail": detail})

    def make_regression(self, run_id: str, body: dict) -> Reply:
        from trace_qnx.regress import RegressionError, make_regression
        run = self._load_run(run_id)
        if self.runs.is_active(run_id) or not run.get("finished_at"):
            raise ApiError(409, "the run is still in progress; regressions are made from finished runs")
        name = _require_str(body, "name", optional=True, max_len=63)
        if name is not None and not NAME_RE.match(name):
            raise ApiError(400, "name must match [A-Za-z0-9_-], at most 63 characters")
        events = self.ws.store.get_events(run_id)
        try:
            reg_name, yaml_text = make_regression(run, events, run.get("scenario_yaml") or "", name)
            path = self.ws.save_regression(reg_name, yaml_text)
        except RegressionError as exc:
            raise ApiError(400, str(exc)) from None
        except WorkspaceError as exc:
            raise ApiError(400, str(exc)) from None
        return Reply(status=201, body={"name": reg_name, "path": self.ws.relpath(path), "yaml": yaml_text})

    def report(self, run_id: str, download: bool) -> Reply:
        from trace_qnx.report import render_html
        run = self._load_run(run_id)
        events = self.ws.store.get_events(run_id)
        verdict = run.get("verdict") or self._provisional_verdict(run, events)
        html = render_html(run, events, verdict, self.ws.store.get_ai(run_id),
                           why=why.examples(self.ws, run, events))
        headers = {"Cache-Control": "no-store"}
        if download:
            headers["Content-Disposition"] = f'attachment; filename="trace-report-{run_id}.html"'
        return Reply(body=html, content_type="text/html; charset=utf-8", headers=headers)

    def _trace_file(self, run_id: str) -> Path | None:
        try:
            path = Path(self.ws.trace_path(run_id))
        except WorkspaceError:
            return None
        return path if path.is_file() else None

    def trace(self, run_id: str) -> Reply:
        run = self._load_run(run_id)
        path = self._trace_file(run_id)
        if path is None:
            raise ApiError(404, f"no kernel trace was captured for run '{run_id}'")
        data = path.read_bytes()
        headers = {"Content-Disposition": f'attachment; filename="{run_id}.kev"',
                   "Cache-Control": "no-store"}
        if run.get("simulated"):
            headers["X-Trace-Simulated"] = "true"     # placeholder blob, not a real .kev
        return Reply(body=data, content_type="application/octet-stream", headers=headers)

    # ---------------------------------------------------------------- scheduling (kernel trace)

    def why(self, run_id: str, seq: int) -> Reply:
        run = self._load_run(run_id)
        try:
            return Reply(body=why.explain(self.ws, run, self.ws.store.get_events(run_id), seq))
        except why.WhyError as exc:
            raise ApiError(404, str(exc)) from None

    def why_summary(self, run_id: str) -> Reply:
        run = self._load_run(run_id)
        try:
            return Reply(body=why.summarize(self.ws, run, self.ws.store.get_events(run_id)))
        except why.WhyError as exc:
            raise ApiError(404, str(exc)) from None

    # ------------------------------------------------------------------------------------ AI

    @staticmethod
    def _ai_module():
        try:
            from trace_qnx import ai
        except Exception as exc:
            raise ApiError(503, f"AI assist is unavailable: {exc}") from None
        if not ai.is_enabled():
            reason = "AI assist is disabled: set OPENAI_API_KEY and install the 'openai' package."
            try:
                from trace_qnx.ai._client import disabled_reason
                reason = disabled_reason()
            except Exception:
                pass
            raise ApiError(503, reason, code="disabled")
        return ai

    def ai_explain(self, body: dict) -> Reply:
        ai = self._ai_module()
        run_id = _require_str(body, "run_id", max_len=40)
        seq = body.get("violation_seq")
        if isinstance(seq, bool) or not isinstance(seq, int):
            raise ApiError(400, "'violation_seq' must be an integer")
        run = self._load_run(run_id)
        events = self.ws.store.get_events(run_id)
        target = next((e for e in events if e.get("seq") == seq), None)
        if target is None or target.get("kind") != "violation":
            raise ApiError(400, f"event {seq} of run {run_id} is not a violation")
        try:
            # The workspace lets trace_qnx.ai attach the violated contract's excerpt to the evidence pack.
            result = ai.explain_violation(run, events, seq, workspace=self.ws)
        except ai.AIError as exc:
            raise ApiError(exc.status, exc.message, code=exc.code) from None
        self.ws.store.save_ai(run_id, "explain", {"violation_seq": seq, **result})
        return Reply(body=result)

    def ai_draft_contract(self, body: dict) -> Reply:
        ai = self._ai_module()
        requirements = _require_str(body, "requirements", max_len=200_000)
        header = _require_str(body, "header", optional=True, max_len=200_000)
        if not (requirements or "").strip() and not (header or "").strip():
            raise ApiError(400, "provide requirements text and/or a C header")
        try:
            result = ai.draft_contract(requirements or "", header)
        except ai.AIError as exc:
            raise ApiError(exc.status, exc.message, code=exc.code) from None
        return Reply(body=result)
