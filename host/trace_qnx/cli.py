"""``trace`` command line interface.

    trace compile <yaml...>        compile contracts/scenarios to KCT/KST, print diagnostics
    trace check                    compile everything in the workspace
    trace run <scenario>           run on the simulator or a target, live console, exit 0/1
    trace tune <scenario>          find the priority that meets every contract
    trace fix <scenario>           let an AI model propose a change, and test it on the target
    trace runs | show | report | regress
    trace serve                    Trace Studio + HTTP API
    trace sim                      standalone simulator speaking the agent protocol
    trace doctor                   environment checks

Exit codes: 0 success / run passed, 1 failure (compile errors, run failed), 2 usage or
infrastructure error.
"""

from __future__ import annotations

import argparse
import errno
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Sequence

from trace_qnx import __version__
from trace_qnx.envfile import load_env

EXIT_OK, EXIT_FAIL, EXIT_ERROR = 0, 1, 2


# ---------------------------------------------------------------------------- terminal styling

def _enable_windows_vt(stream) -> bool:
    """Turn on ANSI escape processing for a Windows console. Returns True if colours will work."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        if mode.value & ENABLE_VIRTUAL_TERMINAL_PROCESSING:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING))
    except Exception:
        return False


class Style:
    """ANSI styling that degrades to plain text (NO_COLOR, pipes, old consoles) and ASCII symbols
    when the output encoding cannot represent Unicode."""

    CODES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33", "blue": "34",
             "magenta": "35", "cyan": "36", "grey": "90", "inv": "7"}

    def __init__(self, stream=None, color: bool | None = None) -> None:
        self.stream = stream or sys.stdout
        isatty = hasattr(self.stream, "isatty") and self.stream.isatty()
        if color is None:
            color = isatty and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
            if os.environ.get("FORCE_COLOR"):
                color = True
        if color and not os.environ.get("FORCE_COLOR"):
            color = _enable_windows_vt(self.stream)
        self.color = bool(color)
        self.tty = isatty
        encoding = getattr(self.stream, "encoding", None) or "ascii"
        try:
            "✓✗▶◆⚡·→─".encode(encoding)
            self.unicode = True
        except (UnicodeEncodeError, LookupError):
            self.unicode = False

    def __call__(self, text: str, *styles: str) -> str:
        if not self.color or not styles:
            return text
        codes = ";".join(self.CODES[s] for s in styles)
        return f"\x1b[{codes}m{text}\x1b[0m"

    def sym(self, name: str) -> str:
        uni = {"ok": "✓", "fail": "✗", "run": "▶", "mark": "◆", "fault": "⚡",
               "dot": "·", "arrow": "→", "rule": "─", "comp": "+", "warn": "!", "info": "i"}
        ascii_ = {"ok": "OK", "fail": "X", "run": ">", "mark": "*", "fault": "!", "dot": "-", "arrow": "->",
                  "rule": "-", "comp": "+", "warn": "!", "info": "i"}
        return (uni if self.unicode else ascii_)[name]


def _out(text: str = "") -> None:
    print(text, flush=True)


def _err(style: Style, text: str) -> None:
    print(style(f"error: {text}", "red"), file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------- helpers

def _workspace(args, style: Style):
    from trace_qnx.workspace import Workspace, WorkspaceError

    root = args.workspace or os.environ.get("TRACE_WORKSPACE") or os.getcwd()
    try:
        return Workspace(root)
    except WorkspaceError as exc:
        _err(style, str(exc))
        raise SystemExit(EXIT_ERROR)


def _target_hint(target: str, error: str) -> list[str]:
    """Actionable next steps when a QNX target cannot be reached."""
    from trace_qnx.client import DEFAULT_PORT, parse_target
    try:
        host, port = parse_target(target)
    except ValueError:
        return ["targets are 'sim' or host[:port] of trace-agent, e.g. 127.0.0.1:7878"]
    low = error.lower()
    hints = []
    if host.startswith("10.0.2."):
        hints.append(f"{host} is the QEMU guest's own address; with QEMU user networking the host cannot "
                     f"reach it. Forward the agent port instead (-netdev user,id=n0,hostfwd=tcp::{port}-:"
                     f"{DEFAULT_PORT}) and use --target 127.0.0.1:{port}")
    if "refused" in low or "10061" in low or "actively refused" in low:
        hints.append(f"nothing is listening on {host}:{port}: start the agent on the target "
                     f"(/tmp/trace/trace-agent -v) and, for QEMU, forward the port: "
                     f"hostfwd=tcp::{port}-:{DEFAULT_PORT}")
    elif "timed out" in low or "unreachable" in low or "10060" in low:
        hints.append(f"{host}:{port} did not answer: check the address, the target's network and any "
                     f"firewall; for QEMU user networking forward the agent port "
                     f"(hostfwd=tcp::{port}-:{DEFAULT_PORT}) and use --target 127.0.0.1:{port}")
    elif "getaddrinfo" in low or "name or service" in low or "11001" in low:
        hints.append(f"cannot resolve host name '{host}'")
    elif "closed the connection" in low and port != DEFAULT_PORT:
        hints.append(f"something answered on {host}:{port} but it is not trace-agent (default port {DEFAULT_PORT})")
    hints.append(f"check connectivity: trace doctor --target {target}   (no target? use --target sim)")
    return hints


def _resolve_run(ws, ref: str, style: Style) -> str:
    """Exact run id, unique prefix, or 'latest'."""
    store = ws.store
    if ref == "latest":
        runs = store.list_runs()
        if not runs:
            _err(style, "no runs recorded in this workspace yet")
            raise SystemExit(EXIT_ERROR)
        return runs[0]["run_id"]
    if store.get_run(ref) is not None:
        return ref
    matches = store.find_runs(ref)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        _err(style, f"no run matches '{ref}' (see: trace runs)")
    else:
        _err(style, f"'{ref}' is ambiguous: {', '.join(matches[:5])}{' ...' if len(matches) > 5 else ''}")
    raise SystemExit(EXIT_ERROR)


def _print_diagnostics(style: Style, diagnostics, path: str) -> None:
    for d in diagnostics:
        colour = "red" if d.level == "error" else "yellow"
        loc = f"{path}:{d.line}" if d.line is not None else path
        print(f"{style(loc, 'bold')}: {style(d.level, colour, 'bold')}: {d.message}", file=sys.stderr)


def _fmt_ns(ns) -> str:
    if not isinstance(ns, (int, float)):
        return "-"
    if ns >= 1_000_000:
        return f"{ns / 1e6:.3f} ms"
    return f"{ns / 1e3:.1f} us"


def _detect_kind(text: str) -> str:
    """'scenario' or 'contract', from the first top-level key."""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or line[:1] in (" ", "\t"):
            continue
        if stripped.startswith("scenario:"):
            return "scenario"
        if stripped.startswith("contract:"):
            return "contract"
    return "contract"


# ---------------------------------------------------------------------------- compile / check

def cmd_compile(args, style: Style) -> int:
    from trace_qnx.contracts import compile_yaml
    from trace_qnx.scenario import compile_scenario

    contract_models = None
    if args.workspace or os.environ.get("TRACE_WORKSPACE"):
        contract_models = _workspace(args, style).contract_models()
    failed = False
    outputs: list[tuple[Path, str]] = []
    for name in args.files:
        path = Path(name)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            _err(style, f"{name}: {exc.strerror or exc}")
            failed = True
            continue
        kind = _detect_kind(text)
        if kind == "scenario":
            if contract_models is None:
                contract_models = _sibling_contracts(path)
            result = compile_scenario(text, str(path), contracts=contract_models)
            compiled, suffix = result.kst, ".kst"
        else:
            result = compile_yaml(text, str(path))
            compiled, suffix = result.kct, ".kct"
        _print_diagnostics(style, result.diagnostics, str(path))
        if not result.ok:
            failed = True
            continue
        outputs.append((path.with_suffix(suffix), compiled))
    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        for src, text in outputs:
            dest = out_dir / src.name
            dest.write_text(text, encoding="utf-8", newline="\n")
            print(f"{style(style.sym('ok'), 'green')} wrote {dest}", file=sys.stderr)
    else:
        for i, (src, text) in enumerate(outputs):
            if len(outputs) > 1:
                sys.stdout.write(("\n" if i else "") + f"# ---- {src.name}\n")
            sys.stdout.write(text)
        sys.stdout.flush()
    return EXIT_FAIL if failed else EXIT_OK


def _sibling_contracts(scenario_path: Path) -> dict | None:
    """For a lone scenario file, cross-check against ``../contracts/*.yaml`` if that exists."""
    from trace_qnx.contracts import compile_yaml

    contracts_dir = scenario_path.resolve().parent.parent / "contracts"
    if not contracts_dir.is_dir():
        return None
    models = {}
    for p in sorted(contracts_dir.glob("*.y*ml")):
        r = compile_yaml(p.read_text(encoding="utf-8"), str(p))
        if r.ok:
            models[r.model["id"]] = r.model
    return models


def cmd_check(args, style: Style) -> int:
    ws = _workspace(args, style)
    contracts = ws.contracts()
    scenarios = ws.scenarios()
    errors = warnings = 0
    _out(style(f"Workspace {ws.root}", "bold"))
    if not contracts and not scenarios:
        _out(style("  no contracts/ or scenarios/ directories found", "yellow"))
        return EXIT_FAIL

    def line(kind: str, ident: str, path: str, result, extra: str) -> None:
        nonlocal errors, warnings
        e = sum(1 for d in result.diagnostics if d.level == "error")
        w = len(result.diagnostics) - e
        errors += e
        warnings += w
        mark = style(style.sym("ok"), "green") if result.ok else style(style.sym("fail"), "red", "bold")
        notes = []
        if e:
            notes.append(style(f"{e} error{'s' if e != 1 else ''}", "red"))
        if w:
            notes.append(style(f"{w} warning{'s' if w != 1 else ''}", "yellow"))
        _out(f"  {mark} {kind:<9} {ident:<28} {style(ws.relpath(path), 'grey')}  {extra} {' '.join(notes)}")

    for c in contracts:
        n = len(c.result.model.get("messages") or []) if c.result.model else 0
        line("contract", c.id, c.path, c.result, style(f"{c.service} ({n} messages)", "dim"))
    for s in scenarios:
        line("regress" if s.is_regression else "scenario", s.name, s.path, s.result, "")
    for c in contracts:
        _print_diagnostics(style, c.result.diagnostics, ws.relpath(c.path))
    for s in scenarios:
        _print_diagnostics(style, s.result.diagnostics, ws.relpath(s.path))
    summary = f"{len(contracts)} contracts, {len(scenarios)} scenarios: {errors} errors, {warnings} warnings"
    _out(style(summary, "red" if errors else "green", "bold"))
    return EXIT_FAIL if errors else EXIT_OK


# ---------------------------------------------------------------------------- run

class LiveConsole:
    """Pretty live output for ``trace run``: notable events as lines, traffic as a status line."""

    MAX_VIOLATION_LINES = 25
    LINES_PER_RULE = 3

    def __init__(self, style: Style, duration_ms: int, verbose: bool) -> None:
        self.s = style
        self.per_key: dict[tuple, int] = {}
        self.duration_s = duration_ms / 1000.0
        self.verbose = verbose
        self.counts = {"msg": 0, "reply": 0, "pulse": 0, "violation": 0}
        self.max_lat: dict[str, int] = {}
        self.request_of: dict[object, str] = {}
        self.t_ns = 0
        self.violation_lines = 0
        self.suppressed = 0
        self.status_visible = False
        self.last_status = 0.0
        self.lock = threading.Lock()
        self.simulated = False

    def _clear_status(self) -> None:
        if self.status_visible:
            sys.stdout.write("\r\x1b[2K" if self.s.color else "\r" + " " * 100 + "\r")
            self.status_visible = False

    def _line(self, t_ns, icon: str, text: str) -> None:
        self._clear_status()
        stamp = self.s(f"{(t_ns or 0) / 1e9:8.3f}s", "grey")
        sys.stdout.write(f"  {stamp}  {icon} {text}\n")

    def _status(self, force: bool = False) -> None:
        if not self.s.tty:
            return
        now = time.monotonic()
        if not force and now - self.last_status < 0.1:
            return
        self.last_status = now
        c = self.counts
        lat = "  ".join(f"{k} max {_fmt_ns(v)}" for k, v in sorted(self.max_lat.items())[:3])
        progress = min(1.0, (self.t_ns / 1e9) / self.duration_s) if self.duration_s else 0
        bar_w = 20
        filled = int(progress * bar_w)
        bar = ("█" * filled + "░" * (bar_w - filled)) if self.s.unicode else ("#" * filled + "." * (bar_w - filled))
        viol = self.s(f"violations {c['violation']}", "red", "bold") if c["violation"] else "violations 0"
        text = (f"  {self.s(bar, 'cyan')} {self.t_ns / 1e9:5.2f}/{self.duration_s:.2f}s  msgs {c['msg']}  "
                f"replies {c['reply']}  pulses {c['pulse']}  {viol}  {self.s(lat, 'dim')}")
        sys.stdout.write("\r" + ("\x1b[2K" if self.s.color else "") + text)
        sys.stdout.flush()
        self.status_visible = True

    def on_event(self, ev: dict) -> None:
        with self.lock:
            self._handle(ev)
            sys.stdout.flush()

    def _handle(self, ev: dict) -> None:
        s = self.s
        kind = ev.get("kind")
        t = ev.get("t_ns") if isinstance(ev.get("t_ns"), int) else self.t_ns
        self.t_ns = max(self.t_ns, t or 0)
        if ev.get("simulated"):
            self.simulated = True
        if kind in self.counts:
            self.counts[kind] += 1
        if kind == "msg":
            self.request_of[ev.get("corr")] = ev.get("msg_id") or "?"
        elif kind == "reply" and isinstance(ev.get("latency_ns"), (int, float)):
            req = self.request_of.get(ev.get("corr"), ev.get("msg_id") or "?")
            self.max_lat[req] = max(self.max_lat.get(req, 0), int(ev["latency_ns"]))

        if kind == "run_start":
            info = ev.get("target") if isinstance(ev.get("target"), dict) else {}
            where = " ".join(str(info[k]) for k in ("agent", "os", "release", "arch") if info.get(k))
            sim_tag = s("  [SIMULATED]", "yellow", "bold") if ev.get("simulated") else ""
            self._line(t, s(s.sym("run"), "cyan"), f"run started {s.sym('dot')} contracts "
                       f"{', '.join(ev.get('contracts') or []) or '-'}"
                       + (f" {s.sym('dot')} {where}" if where else "") + sim_tag)
        elif kind == "component":
            state = ev.get("state")
            colour = "green" if state in ("spawned", "stubbed") else "yellow"
            extra = f" exit {ev.get('exit_status')}" if ev.get("exit_status") is not None else ""
            prio = f" prio {ev.get('priority')}" if ev.get("priority") is not None else ""
            details = s(f"pid {ev.get('pid')}{prio}{extra}", "dim")
            self._line(t, s(s.sym("comp"), colour), f"{s(str(ev.get('comp')), 'bold')} {state} {details}")
        elif kind == "mark":
            self._line(t, s(s.sym("mark"), "blue"), s(str(ev.get("label")), "blue", "bold"))
        elif kind == "fault":
            self._line(t, s(s.sym("fault"), "magenta"), f"fault {s(str(ev.get('fault_kind')), 'magenta', 'bold')} "
                       f"on {ev.get('service')} {ev.get('msg_id')} value {ev.get('value')}")
        elif kind == "trace":
            self._line(t, s(s.sym("info"), "grey"), f"kernel trace {ev.get('state')} {s(str(ev.get('path') or ''), 'dim')}")
        elif kind == "log":
            level = str(ev.get("level") or "info")
            colour = "red" if level in ("error", "fatal") else "yellow" if level.startswith("warn") else "grey"
            self._line(t, s(s.sym("info"), colour), s(str(ev.get("text")), colour))
        elif kind == "violation":
            # A systematic defect repeats the same violation hundreds of times; print the first
            # few of each (rule, message) so that rarer findings stay visible.
            key = (ev.get("rule"), ev.get("msg_id"))
            self.per_key[key] = self.per_key.get(key, 0) + 1
            if self.per_key[key] <= self.LINES_PER_RULE and self.violation_lines < self.MAX_VIOLATION_LINES:
                self.violation_lines += 1
                sev = ev.get("severity", "error")
                colour = "red" if sev == "error" else "yellow"
                head = s(f"{'VIOLATION' if sev == 'error' else 'WARNING'} {ev.get('rule')}", colour, "bold")
                self._line(t, s(s.sym("fail") if sev == "error" else s.sym("warn"), colour, "bold"),
                           f"{head} {s(str(ev.get('msg_id')), 'bold')} {ev.get('message')} "
                           f"{s('#' + str(ev.get('seq')), 'grey')}")
            else:
                self.suppressed += 1
        elif kind == "run_end":
            if self.suppressed:
                breakdown = ", ".join(f"{rule} {msg} x{n}" for (rule, msg), n in self.per_key.items())
                self._line(t, s(s.sym("warn"), "yellow"), f"{self.suppressed} repeated violations not shown "
                                                          f"(totals: {breakdown}; trace show <run> lists all)")
            self._status(force=True)
            self._clear_status()
            self._line(t, s(s.sym("run"), "cyan"), f"run ended ({ev.get('reason')})")
        elif self.verbose and kind in ("msg", "reply", "pulse", "stub_reply"):
            from trace_qnx.report.html import summarize
            self._line(t, s(s.sym("dot"), "grey"), s(summarize(ev), "dim"))
        self._status()

    def finish(self) -> None:
        with self.lock:
            self._clear_status()
            sys.stdout.flush()


def _print_verdict(style: Style, verdict: dict) -> None:
    passed = verdict.get("passed")
    badge = style(f" {style.sym('ok')} PASS ", "green", "bold", "inv") if passed else \
        style(f" {style.sym('fail')} FAIL ", "red", "bold", "inv")
    summary = str(verdict.get("summary") or "")
    for prefix in ("PASS:", "FAIL:"):        # the badge already says it
        if summary.startswith(prefix):
            summary = summary[len(prefix):].strip()
    _out(f"\n  {badge}  {summary}")
    for e in verdict.get("expectations") or []:
        mark = style(style.sym("ok"), "green") if e.get("passed") else style(style.sym("fail"), "red", "bold")
        evidence = " ".join(f"#{s}" for s in (e.get("evidence") or [])[:6])
        if len(e.get("evidence") or []) > 6:
            evidence += " ..."
        _out(f"    {mark} {e.get('text')}")
        _out(f"        {style(str(e.get('detail')), 'dim')}" + (f"  {style('evidence ' + evidence, 'grey')}" if evidence else ""))
    if verdict.get("error"):
        _out(style(f"    run error: {verdict['error']}", "red"))


def cmd_run(args, style: Style) -> int:
    from trace_qnx.runner import RunError, execute_run, new_run_id

    ws = _workspace(args, style)
    entry = ws.scenario(args.scenario)
    if entry is None:
        scenarios = ws.scenarios()
        if not scenarios:
            _err(style, f"unknown scenario '{args.scenario}': the workspace {ws.root} has no scenarios")
            print(style("  hint: run from a workspace directory or pass one with -w, e.g. "
                        "trace run nominal -w examples/brake-by-wire", "dim"), file=sys.stderr)
            return EXIT_ERROR
        names = [s.name for s in scenarios]
        import difflib
        close = difflib.get_close_matches(args.scenario, names, n=1)
        _err(style, f"unknown scenario '{args.scenario}'" + (f" - did you mean '{close[0]}'?" if close else "")
             + f" (available: {', '.join(names)})")
        return EXIT_ERROR
    if not entry.result.ok:
        _print_diagnostics(style, entry.result.diagnostics, ws.relpath(entry.path))
        _err(style, f"scenario '{args.scenario}' does not compile")
        return EXIT_ERROR
    model = entry.result.model
    target = args.target.strip()
    sim = target == "sim"
    if not sim:
        from trace_qnx.client import parse_target
        try:
            parse_target(target)
        except ValueError as exc:
            _err(style, f"{exc}; use 'sim' or host[:port] of trace-agent, e.g. 127.0.0.1:7878")
            return EXIT_ERROR
    if args.run_id is not None:
        import re
        if not re.match(r"^[A-Za-z0-9_-]{1,40}$", args.run_id):
            _err(style, f"invalid --run-id '{args.run_id}': use [A-Za-z0-9_-], at most 40 characters")
            return EXIT_ERROR
        if ws.store.get_run(args.run_id) is not None:
            _err(style, f"run id '{args.run_id}' is already recorded in this workspace; choose another")
            return EXIT_ERROR
    run_id = args.run_id or new_run_id(model["name"])
    _out(f"{style('TRACE', 'bold')}  run {style(model['name'], 'bold')} {style.sym('arrow')} "
         f"{style(target, 'cyan')}" + (style("  [SIMULATED]", "yellow", "bold") if sim else ""))
    if model.get("description"):
        _out(style(f"      {model['description']}", "dim"))
    _out(style(f"      run id {run_id} {style.sym('dot')} {model['duration_ms'] / 1000:.1f} s "
               f"{style.sym('dot')} contracts {', '.join(model['contracts']) or '-'}", "grey"))
    _out()

    console = LiveConsole(style, model["duration_ms"], args.verbose)
    stop = threading.Event()
    outcome: dict = {}

    def work() -> None:
        try:
            outcome["run_id"] = execute_run(ws, model["name"], target, run_id=run_id,
                                            on_event=console.on_event, stop_event=stop)
        except RunError as exc:
            outcome["error"] = str(exc)
        except Exception as exc:  # unexpected: report, never hang the console
            outcome["error"] = f"{type(exc).__name__}: {exc}"

    worker = threading.Thread(target=work, name="trace-run", daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            worker.join(0.2)
    except KeyboardInterrupt:
        console.finish()
        _out(style("\n  stopping run (Ctrl-C again to abort) ...", "yellow"))
        stop.set()
        try:
            worker.join()
        except KeyboardInterrupt:
            _err(style, "aborted; the run is recorded as incomplete")
            return EXIT_ERROR
    console.finish()

    run = ws.store.get_run(run_id)
    verdict = (run or {}).get("verdict") or {}
    if verdict:
        _print_verdict(style, verdict)
    if "error" in outcome:
        _err(style, outcome["error"])
        if target != "sim" and not (run or {}).get("event_count"):
            for hint in _target_hint(target, outcome["error"]):
                _out(style(f"  hint: {hint}", "dim"))
        return EXIT_ERROR
    _out()
    _out(style(f"  evidence  trace show {run_id}", "grey"))
    _out(style(f"  report    trace report {run_id}", "grey"))
    if not verdict.get("passed"):
        _out(style(f"  regress   trace regress {run_id}", "grey"))
    return EXIT_OK if verdict.get("passed") else EXIT_FAIL


# ---------------------------------------------------------------------------- tune

def _print_map(style: Style, tune: dict) -> None:
    band = tune["band"]
    known = {k["priority"]: k["components"] for k in tune["known"]}
    look = {"safe": ("ok", "green"), "broken": ("fail", "red"), "mixed": ("warn", "yellow"),
            "invalid": ("warn", "grey")}
    _out(style(f"\n  {tune['component']} priority   result        worst reply, % of its deadline", "bold"))
    for p in tune["points"]:
        sym, colour = look[p["status"]]
        good = [t for t in p["trials"] if not t.get("error")]
        worst: dict[str, float] = {}
        rules: dict[str, None] = {}
        for t in good:
            for msg, s in t["latency"].items():
                worst[msg] = max(worst.get(msg, 0.0), 100.0 * s["worst_us"] / s["deadline_us"])
            for v in t["violations"]:
                rules.setdefault(f"{v['message']} {v['rule']}")
        bad = sum(bool(t["violations"]) for t in good)
        usage = "  ".join(f"{m} {v:3.0f}%" for m, v in sorted(worst.items()))
        held = len(good) - bad
        note = "recommended" if band and p["value"] == band["recommended"] else \
            f"same as {', '.join(known[p['value']])}" if p["value"] in known else ""
        _out(f"  {p['value']:>10}   {style(style.sym(sym), colour, 'bold')} {held}/{len(good)} held    {usage}"
             + (style(f"   {note}", "cyan") if note else "")
             + (style(f"   {', '.join(rules)}", "dim") if rules else ""))


def _print_conclusion(style: Style, tune: dict) -> None:
    band = tune["band"]
    comp = tune["component"]
    _out()
    if band is None:
        _out(f"  {style('No safe priority found.', 'red', 'bold')} Changing the priority of {comp} alone does not "
             f"meet every contract.")
        return
    span = str(band["lo"]) if band["lo"] == band["hi"] else f"{band['lo']} to {band['hi']}"
    _out(f"  {style(f'Safe range: {span}', 'green', 'bold')}   recommended: {style(str(band['recommended']), 'bold')}")
    for side, word in (("below", "or lower"), ("above", "or higher")):
        edge = tune[side]
        if not edge:
            continue
        what = ", ".join(f"{b['message']} {b['rule']}" for b in edge["breaks"]) or edge["status"]
        shared = f" (the priority of {', '.join(edge['shared_with'])})" if edge["shared_with"] else ""
        _out(f"    at {edge['value']}{' ' + word if edge['beyond'] else ''}{shared}: {what}")
    for gap in tune["contract_gap"]:
        _out(style(f"    the contract only asks for {gap['min_sender_priority']} on {gap['message']}; "
                   f"measured here, it takes at least {band['lo']}", "yellow"))


def cmd_tune(args, style: Style) -> int:
    from trace_qnx import tune as tuning

    ws = _workspace(args, style)
    target = args.target.strip()
    try:
        doc, model = tuning.prepare(ws, args.scenario, target, args.vary, lo=args.low, hi=args.high,
                                    repeat=args.repeat)
    except tuning.TuneError as exc:
        _err(style, str(exc))
        return EXIT_ERROR
    _out(f"{style('TRACE', 'bold')}  tune {style(doc['component'], 'bold')} in {args.scenario} "
         f"{style.sym('arrow')} {style(target, 'cyan')}"
         + (style("  [SIMULATED]", "yellow", "bold") if doc["simulated"] else ""))
    _out(style(f"      priorities {doc['lo']} to {doc['hi']} {style.sym('dot')} {model['duration_ms'] / 1000:.1f} s "
               f"per run {style.sym('dot')} up to {doc['repeat']} runs per priority", "grey"))
    stop = threading.Event()
    last: dict = {"runs": 0, "value": None}

    def report(t: dict) -> None:
        """One line per finished run. ``next`` named the priority it was measuring."""
        if t["runs_done"] != last["runs"]:
            p = next((p for p in t["points"] if p["value"] == last["value"]), None)
            if p is not None:
                colour = {"safe": "green", "broken": "red"}.get(p["status"], "yellow")
                _out(f"  {t['runs_done']:>3}  priority {p['value']:>3}  {style(p['status'], colour)}")
        last.update(runs=t["runs_done"], value=t["next"])

    worker = threading.Thread(target=tuning.execute, args=(ws, doc, model),
                              kwargs={"on_update": report, "stop": stop}, name="trace-tune", daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            worker.join(0.2)
    except KeyboardInterrupt:
        _out(style("\n  stopping after the current run ...", "yellow"))
        stop.set()
        worker.join()
    if doc["state"] == "failed":
        _err(style, doc["error"])
        for hint in _target_hint(target, doc["error"]) if target != "sim" else []:
            _out(style(f"  hint: {hint}", "dim"))
        return EXIT_ERROR
    _print_map(style, doc)
    _print_conclusion(style, doc)
    if args.save and doc["band"]:
        name, path = tuning.tuned_scenario(ws, doc)
        _out(f"\n  saved {ws.relpath(path)}; run it with: trace run {name}")
    _out(style(f"\n  {doc['runs_done']} runs, map stored as {doc['id']}; open it in Studio under Tune", "grey"))
    return EXIT_OK if doc["band"] else EXIT_FAIL


# ---------------------------------------------------------------------------- fix

def _print_trials(style: Style, trials: list[dict], from_: int = 0) -> None:
    from trace_qnx.why import fmt_us

    for i, t in enumerate(trials[from_:], from_ + 1):
        bad = ", ".join(f"{v['message']} {v['rule']} x{v['count']}" for v in t["violations"])
        worst = "  ".join(f"{m} {fmt_us(s['worst_us'])} of {fmt_us(s['deadline_us'])}"
                          for m, s in sorted(t["latency"].items()))
        mark = style(style.sym("fail"), "red", "bold") if bad else style(style.sym("ok"), "green", "bold")
        _out(f"      {mark} run {i}   slowest: {worst}" + (style(f"   {bad}", "red") if bad else ""))
        for c in t["causes"][:2]:
            _out(style(f"          {c['count']} late {c['message']}: {c['sentence']}", "dim"))


def cmd_fix(args, style: Style) -> int:
    from trace_qnx import fix as fixing
    from trace_qnx.ai import _client as ai

    if not ai.is_enabled():
        _err(style, ai.disabled_reason())
        _out(style("  hint: 'trace demo' shows recorded AI experiments, and 'trace tune' needs no AI", "dim"))
        return EXIT_ERROR
    ws = _workspace(args, style)
    target = args.target.strip()
    try:
        doc, model = fixing.prepare(ws, args.scenario, target, experiments=args.experiments, repeat=args.repeat)
    except fixing.FixError as exc:
        _err(style, str(exc))
        return EXIT_ERROR
    _out(f"{style('TRACE', 'bold')}  fix {style(args.scenario, 'bold')} {style.sym('arrow')} {style(target, 'cyan')}"
         + (style("  [SIMULATED]", "yellow", "bold") if doc["simulated"] else ""))
    _out(style(f"      the AI proposes, Trace runs it, the contracts decide {style.sym('dot')} up to "
               f"{doc['max_experiments']} experiments, {doc['repeat']} clean runs to accept one", "grey"))
    stop = threading.Event()
    seen = {"baseline": -1, "thinking": -1, "exp": -1, "trials": 0, "rejected": 0}

    def announce(n: int, x: dict) -> None:
        if seen["exp"] != n:
            seen.update(exp=n, trials=0)
            change = ", ".join(f"{c} {doc['original'].get(c) or 'unset'} {style.sym('arrow')} {p}"
                               for c, p in x["changes"].items())
            _out(f"\n  {style(f'Experiment {n + 1}', 'bold')}   {style(change, 'cyan', 'bold')}")
            _out(f"      {x['diagnosis']}")
            _out(f"      {x['reason']}")
            told = ", ".join(f"{p['message']} {'met' if p['predicted'] else 'missed'}" for p in x["predictions"])
            _out(style(f"      predicts: {told}", "dim"))
        _print_trials(style, x["trials"], seen["trials"])
        seen["trials"] = len(x["trials"])

    def report(d: dict) -> None:
        if seen["baseline"] < 0:
            seen["baseline"] = 0
            _out(f"\n  {style('The system as it is', 'bold')}")
        if len(d["baseline"]) > seen["baseline"]:
            _print_trials(style, d["baseline"], seen["baseline"])
            seen["baseline"] = len(d["baseline"])
        for r in d["rejected"][seen["rejected"]:]:
            _out(style(f"\n  Proposal refused: {r['problem']}", "yellow"))
        seen["rejected"] = len(d["rejected"])
        for n, x in enumerate(d["experiments"] + ([d["pending"]] if d["pending"] else [])):
            if n >= seen["exp"]:
                announce(n, x)
        if d["phase"] == "thinking":
            _out(style("\n  asking the model for the next experiment ...", "grey"))

    worker = threading.Thread(target=fixing.execute, args=(ws, doc, model),
                              kwargs={"on_update": report, "stop": stop}, name="trace-fix", daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            worker.join(0.2)
    except KeyboardInterrupt:
        _out(style("\n  stopping after the current step ...", "yellow"))
        stop.set()
        worker.join()
    if doc["state"] == "failed":
        _err(style, doc["error"])
        for hint in _target_hint(target, doc["error"]) if target != "sim" else []:
            _out(style(f"  hint: {hint}", "dim"))
        return EXIT_ERROR
    _out()
    answer, outcome = doc["answer"], doc["outcome"]
    if outcome == "fixed":
        runs = len(doc["experiments"][-1]["trials"])
        what = ", ".join(f"run {c} at priority {p}" for c, p in answer["changes"].items())
        _out(f"  {style('FIXED', 'green', 'bold')}  {style(what, 'bold')}. Every contract held in {runs} of {runs} runs.")
        if args.save:
            name, path = fixing.fixed_scenario(ws, doc)
            _out(f"  saved {ws.relpath(path)}; run it with: trace run {name}")
    elif outcome == "nothing_to_fix":
        _out(f"  Every contract held in {len(doc['baseline'])} runs, so there is nothing to fix.")
    elif outcome == "no_priority_fix":
        _out(f"  {style('NO PRIORITY CHANGE WILL FIX THIS', 'yellow', 'bold')} (the model's conclusion, not a measurement)")
        _out("\n".join(f"  {answer[k]}" for k in ("diagnosis", "reason") if answer[k]))
        if answer["advice"]:
            _out(f"  {style('Look at:', 'bold')} {answer['advice']}")
    elif outcome == "not_found":
        _out(f"  {style('Not fixed', 'red', 'bold')} in {len(doc['experiments'])} experiments. Map the whole range with: "
             f"trace tune {args.scenario}")
    _out(style(f"\n  {doc['runs_done']} runs" + (f" {style.sym('dot')} {doc['model']}" if doc["model"] else "")
               + f" {style.sym('dot')} stored as {doc['id']}", "grey"))
    return EXIT_OK if outcome in ("fixed", "nothing_to_fix") else EXIT_FAIL


# ---------------------------------------------------------------------------- runs / show / report / regress

def cmd_runs(args, style: Style) -> int:
    ws = _workspace(args, style)
    runs = ws.store.list_runs()[: args.limit]
    if not runs:
        _out("No runs yet. Try: trace run <scenario> --target sim")
        return EXIT_OK
    _out(style(f"  {'RUN ID':<42} {'SCENARIO':<26} {'TARGET':<20} {'STARTED (UTC)':<20} VERDICT", "bold"))
    for r in runs:
        if r["verdict_passed"] is None:
            verdict = style("running" if not r["finished_at"] else "-", "yellow")
        elif r["verdict_passed"]:
            verdict = style(f"{style.sym('ok')} pass", "green")
        else:
            verdict = style(f"{style.sym('fail')} fail", "red")
        viol = f" {r['violations']} viol." if r["violations"] else ""
        sim = style(" SIM", "yellow") if r["simulated"] else ""
        started = (r["started_at"] or "").replace("T", " ")[:19]
        _out(f"  {r['run_id']:<42} {r['scenario'][:26]:<26} {r['target'][:20]:<20} {started:<20} "
             f"{verdict}{style(viol, 'dim')}{sim}")
    return EXIT_OK


def _print_why(r: dict, style: Style) -> None:
    from trace_qnx.why import fmt_us

    _out(f"\n  {style('#' + str(r['violation_seq']), 'grey')} {style(str(r['message']), 'bold')} from {r['client']} to "
         f"{r['server']}: {fmt_us(r['kernel_us'])}"
         + (f", deadline {fmt_us(r['deadline_us'])}" if r["deadline_us"] else ""))
    _out("  " + style(r["sentence"], "bold"))
    lanes = r["lanes"]
    width, lo = 64, lanes["from_us"]
    cell = (lanes["to_us"] - lo) / width
    full, light, rest = ("#", ".", "-") if not _can_print("█░·") else ("█", "░", "·")
    _out("")
    for lane in lanes["threads"]:
        row, prios = [], {}
        for i in range(width):
            a, b = lo + i * cell, lo + (i + 1) * cell
            share = {"running": 0.0, "ready": 0.0, "blocked": 0.0}
            for s in lane["segments"]:
                d = max(0.0, min(b, s["to_us"]) - max(a, s["from_us"]))
                share[s["state"]] += d
                if d and s["state"] != "blocked":
                    prios[s["priority"]] = prios.get(s["priority"], 0) + d
            best = max(share, key=lambda k: share[k])
            row.append(" " if share[best] < cell * 0.25 else
                       style(full, "green" if lane["role"] != "other" else "red") if best == "running"
                       else style(light, "yellow") if best == "ready" else style(rest, "dim"))
        prio = max(prios, key=lambda k: prios[k]) if prios else "-"
        _out(f"    {lane['process'][:14]:<14} {prio:>4}  {''.join(row)}")
    sent = int((0 - lo) / cell)
    replied = min(width - 1, int((lanes["end_us"] - lo) / cell))
    _out(style(f"    {'':<14} {'prio':>4}  {' ' * sent}^ sent{' ' * max(1, replied - sent - 6)}^ back in {r['client']}", "dim"))
    waits = {s["what"]: 0 for lane in lanes["threads"] for s in lane["segments"] if s["state"] == "blocked"}
    _out(style(f"    {full} running   {light} ready, waiting for the CPU"
               + (f"   {rest} {r['server']} waiting {', '.join(waits)}" if waits else ""), "dim"))
    _out(f"  {r['server']} ran for {fmt_us(r['server_ran_us'])}. Waiting for the CPU: {fmt_us(r['ready_us'])}"
         + (f", of which Trace's own agent {fmt_us(r['own_us'])}" if r["own_us"] else "") + ".")
    _out(style(f"  Kernel trace {r['kernel_us']:.0f} us, measured by Trace {r['trace_us']:.0f} us", "dim"))
    need = r.get("needs_priority")
    if need:
        _out(f"  To stay ahead of {need['process']}, {need['component']} has to send above priority {need['above']}. "
             f"Check it with: trace tune <scenario> --vary {need['component']}")


def _can_print(text: str) -> bool:
    try:
        text.encode(sys.stdout.encoding or "ascii")
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def cmd_why(args, style: Style) -> int:
    from trace_qnx import why

    ws = _workspace(args, style)
    run_id = _resolve_run(ws, args.run_id, style)
    run, events = ws.store.get_run(run_id), ws.store.get_events(run_id)
    _out(f"{style('Why', 'bold')} {run_id}")
    try:
        if args.seq is not None:
            _print_why(why.explain(ws, run, events, args.seq), style)
            return 0
        if not why.late_replies(events):
            _out("  No reply was late in this run.")
            return 0
        groups = why.summarize(ws, run, events)
        for g in groups:
            if g["verdict"] == "unexplained":
                _out(f"\n  {g['count']}x {style(str(g['message']), 'bold')}: {g['sentence']}")
                continue
            _print_why(why.explain(ws, run, events, g["example_seq"]), style)
            if g["count"] > 1:
                _out(style(f"  The same cause explains {g['count']} late {g['message']} replies in this run.", "dim"))
        return 0
    except why.WhyError as exc:
        _err(style, str(exc))
        return 2


def cmd_show(args, style: Style) -> int:
    from trace_qnx.report.html import group_violations, latency_stats

    ws = _workspace(args, style)
    run_id = _resolve_run(ws, args.run_id, style)
    run = ws.store.get_run(run_id)
    events = ws.store.get_events(run_id)
    info = run.get("target_info") or {}
    _out(f"{style('Run', 'bold')} {run_id}" + (style("  [SIMULATED]", "yellow", "bold") if run["simulated"] else ""))
    _out(f"  scenario  {run['scenario']}")
    _out(f"  target    {run['target']}" + (f"  ({info.get('agent', '?')} {info.get('version', '')} "
                                            f"{info.get('os', '')} {info.get('release', '')} "
                                            f"{info.get('arch', '')} {info.get('hostname', '')})" if info else ""))
    _out(f"  started   {run['started_at']}   finished {run['finished_at'] or '-'}")
    _out(f"  events    {len(events)}")
    if run.get("verdict"):
        _print_verdict(style, run["verdict"])
    groups = group_violations(events)
    if groups:
        total = sum(g["count"] for g in groups)
        _out(style(f"\n  Violations ({total})", "bold"))
        for g in groups:
            colour = "red" if g["severity"] == "error" else "yellow"
            _out(f"    {style(str(g['rule']), colour, 'bold')} on {style(str(g['msg_id']), 'bold')} "
                 f"({g['service']}): {g['count']}x, first {(g['first_t_ns'] or 0) / 1e9:.4f}s, "
                 f"last {(g['last_t_ns'] or 0) / 1e9:.4f}s")
        per_group = max(1, args.limit // len(groups))
        for g in groups:
            items = g["items"] if args.all else g["items"][:per_group]
            for v in items:
                sev = v.get("severity", "error")
                colour = "red" if sev == "error" else "yellow"
                _out(f"    {style('#' + str(v.get('seq')), 'grey'):>8} {(v.get('t_ns') or 0) / 1e9:9.4f}s "
                     f"{style(str(v.get('rule')), colour, 'bold')} {v.get('msg_id')}  {v.get('message')}")
                _out(style(f"             expected {v.get('expected')}  observed {v.get('observed')}  "
                           f"evidence {' '.join('#' + str(s) for s in v.get('evidence') or [])}", "dim"))
            if len(g["items"]) > len(items):
                _out(style(f"             ... {len(g['items']) - len(items)} more {g['rule']} on {g['msg_id']} "
                           f"(--all lists every violation)", "dim"))
    stats = latency_stats(events, ((run.get("meta") or {}).get("deadlines_us")))
    if stats:
        _out(style("\n  Reply latency", "bold"))
        _out(style(f"    {'REQUEST':<16} {'N':>6} {'p50':>11} {'p95':>11} {'max':>11} {'deadline':>10} over", "dim"))
        for s in stats:
            over = style(str(s["over"]), "red", "bold") if s["over"] else str(s["over"])
            deadline = f"{s['deadline_us']} us" if s["deadline_us"] is not None else "-"
            _out(f"    {s['msg_id']:<16} {s['count']:>6} {_fmt_ns(s['p50_ns']):>11} {_fmt_ns(s['p95_ns']):>11} "
                 f"{_fmt_ns(s['max_ns']):>11} {deadline:>10} {over}")
    return EXIT_OK


def cmd_report(args, style: Style) -> int:
    from trace_qnx import why
    from trace_qnx.report import render_html

    ws = _workspace(args, style)
    run_id = _resolve_run(ws, args.run_id, style)
    run = ws.store.get_run(run_id)
    events = ws.store.get_events(run_id)
    html_text = render_html(run, events, run.get("verdict") or {}, ws.store.get_ai(run_id),
                            why=why.examples(ws, run, events))
    out = Path(args.output) if args.output else Path(ws.report_path(run_id))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_text, encoding="utf-8")
    _out(f"{style(style.sym('ok'), 'green')} report written to {out}")
    if args.open:
        import webbrowser
        webbrowser.open(out.resolve().as_uri())
    return EXIT_OK


def cmd_regress(args, style: Style) -> int:
    from trace_qnx.regress import RegressionError, make_regression

    ws = _workspace(args, style)
    run_id = _resolve_run(ws, args.run_id, style)
    run = ws.store.get_run(run_id)
    events = ws.store.get_events(run_id)
    try:
        name, text = make_regression(run, events, run.get("scenario_yaml") or "", args.name)
    except RegressionError as exc:
        _err(style, str(exc))
        return EXIT_FAIL
    path = ws.save_regression(name, text)
    _out(f"{style(style.sym('ok'), 'green')} regression {style(name, 'bold')} written to {ws.relpath(path)}")
    _out(style(f"  run it:  trace run {name} --target {run['target']}", "grey"))
    return EXIT_OK


# ---------------------------------------------------------------------------- serve / sim / doctor

def cmd_serve(args, style: Style) -> int:
    ws = _workspace(args, style)
    try:
        from trace_qnx.server.app import serve
    except ImportError as exc:
        _err(style, f"the Trace server is not available in this installation ({exc})")
        return EXIT_ERROR
    try:                                     # serve() prints the URL banner once it is listening
        serve(str(ws.root), host=args.host, port=args.port, open_browser=args.open)
    except KeyboardInterrupt:
        _out("\nstopped")
    except OSError as exc:
        _err(style, f"cannot serve on {args.host}:{args.port}: {exc}")
        return EXIT_ERROR
    return EXIT_OK


def cmd_demo(args, style: Style) -> int:
    import tempfile

    from trace_qnx import demo
    from trace_qnx.server.app import serve

    with tempfile.TemporaryDirectory(prefix="trace-demo-", ignore_cleanup_errors=True) as folder:
        try:
            ws, rec = demo.unpack(folder)
        except demo.DemoError as exc:
            _err(style, str(exc))
            return EXIT_ERROR
        ws.store.close()                     # the server opens its own
        _out(f"{style('TRACE', 'bold')}  demo {style.sym('dot')} {len(rec['runs'])} real runs. {rec['note']}")
        _out(style("      You are looking at recordings. New runs you start here use the simulator.", "grey"))
        try:
            serve(folder, host="127.0.0.1", port=args.port, open_browser=not args.no_open, page=rec["start"])
        except KeyboardInterrupt:
            _out("\nstopped")
        except OSError as exc:
            _err(style, f"cannot serve on port {args.port}: {exc}")
            return EXIT_ERROR
    return EXIT_OK


def cmd_sim(args, style: Style) -> int:
    try:
        from trace_qnx.sim import SimulatorServer
    except ImportError as exc:
        _err(style, f"the simulator is not available in this installation ({exc})")
        return EXIT_ERROR
    server = SimulatorServer(host=args.host, port=args.port)
    try:
        port = server.start()
    except OSError as exc:
        _err(style, f"cannot listen on {args.host}:{args.port}: {exc}")
        return EXIT_ERROR
    _out(f"{style('Trace simulator', 'bold')} listening on {args.host}:{port} "
         f"{style('[SIMULATED - not a QNX target]', 'yellow', 'bold')}")
    _out(style(f"  use: trace run <scenario> --target {args.host}:{port}    (Ctrl-C to stop)", "grey"))
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        _out("\nstopping simulator")
    finally:
        server.stop()
    return EXIT_OK


def cmd_doctor(args, style: Style) -> int:
    problems = 0

    def report(ok: bool | None, label: str, detail: str) -> None:
        nonlocal problems
        if ok is None:
            mark = style(style.sym("warn"), "yellow", "bold")
        elif ok:
            mark = style(style.sym("ok"), "green")
        else:
            mark = style(style.sym("fail"), "red", "bold")
            problems += 1
        _out(f"  {mark} {label:<18} {detail}")

    _out(style(f"Trace {__version__} doctor", "bold"))
    py_ok = sys.version_info >= (3, 10)
    report(py_ok, "python", f"{sys.version.split()[0]} ({sys.executable})" + ("" if py_ok else " - need >= 3.10"))
    try:
        import yaml
        report(True, "pyyaml", f"{yaml.__version__}" + (" (C loader)" if getattr(yaml, "__with_libyaml__", False) else ""))
    except ImportError:
        report(False, "pyyaml", "missing - pip install pyyaml")

    from trace_qnx.workspace import Workspace, WorkspaceError
    root = args.workspace or os.environ.get("TRACE_WORKSPACE") or os.getcwd()
    try:
        ws = Workspace(root)
        contracts, scenarios = ws.contracts(), ws.scenarios()
        bad = [c.id for c in contracts if not c.result.ok] + [s.name for s in scenarios if not s.result.ok]
        if not contracts and not scenarios:
            report(None, "workspace", f"{ws.root}: no contracts/ or scenarios/ found")
        else:
            detail = f"{ws.root}: {len(contracts)} contracts, {len(scenarios)} scenarios"
            report(not bad, "workspace", detail + (f"; failing to compile: {', '.join(bad)}" if bad else ""))
        try:
            if not (ws.data_dir / "trace.db").exists():     # doctor must not create runtime data
                raise FileNotFoundError
            n = len(ws.store.list_runs())
            report(True, "evidence store", f"{ws.store.db_path} ({n} runs)")
        except FileNotFoundError:
            report(True, "evidence store", f"{ws.data_dir / 'trace.db'} (created by the first run)")
        except Exception as exc:
            report(False, "evidence store", f"cannot open: {exc}")
    except WorkspaceError as exc:
        report(False, "workspace", str(exc))

    for module, label in (("trace_qnx.sim", "simulator"), ("trace_qnx.server.app", "studio server")):
        try:
            __import__(module)
            report(True, label, "available")
        except ImportError as exc:
            report(None, label, f"not available ({exc})")
    try:
        from trace_qnx.server import static
        if static.resolve("/index.html") is not None:
            report(True, "studio web app", f"built ({static.STATIC_DIR})")
        else:
            report(None, "studio web app", "not built - trace serve offers the API only; "
                                           "build it with: cd studio && npm install && npm run build")
    except ImportError:
        pass

    # The key's value is never printed, only whether it is present.
    key_set = bool(os.environ.get("OPENAI_API_KEY", "").strip())
    try:
        import openai  # noqa: F401
        sdk_ok, sdk = True, "openai SDK installed"
    except ImportError:
        sdk_ok, sdk = False, "openai SDK not installed (pip install openai)"
    try:
        from trace_qnx import ai
        enabled, model = ai.is_enabled(), ai.model_name()
    except ImportError:
        enabled, model = False, None
    if enabled:
        report(True, "AI assist", f"enabled, model {model}; OPENAI_API_KEY is set (value hidden)")
    else:
        why = "OPENAI_API_KEY is set (value hidden)" if key_set else "OPENAI_API_KEY not set"
        report(None, "AI assist", f"disabled (optional): {why}; {sdk}"
               + ("" if sdk_ok or not key_set else " - install it to enable AI assist"))

    targets = list(args.target or [])
    if not targets and os.environ.get("TRACE_TARGET"):
        targets.append(os.environ["TRACE_TARGET"])
    from trace_qnx.client import AgentError, probe
    for target in targets:
        try:
            info = probe(target, timeout=args.timeout)
            sim = " [SIMULATED]" if str(info.get("agent", "")).startswith("trace-sim") or info.get("simulated") else ""
            report(True, f"target {target}", f"{info.get('agent', '?')} {info.get('version', '')} on "
                                             f"{info.get('os', '?')} {info.get('release', '')} {info.get('arch', '')} "
                                             f"({info.get('hostname', '?')}){sim}")
        except (AgentError, ValueError) as exc:
            report(False, f"target {target}", str(exc))
            for hint in _target_hint(target, str(exc))[:-1]:
                _out(style(f"      hint: {hint}", "dim"))
    if not targets:
        report(None, "target", "none checked (use --target host:port, default agent port 7878)")
    _out(style("all good" if not problems else f"{problems} problem{'s' if problems != 1 else ''} found",
               "green" if not problems else "red", "bold"))
    return EXIT_OK if not problems else EXIT_FAIL


# ---------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-w", "--workspace", metavar="DIR",
                        help="workspace directory (default: $TRACE_WORKSPACE or the current directory)")
    common.add_argument("--no-color", action="store_true", help="disable ANSI colours")

    parser = argparse.ArgumentParser(
        prog="trace", description="Trace - contract-based integration validation for QNX 8.0 systems.",
        epilog="Docs: docs/PROTOCOL.md. Exit codes: 0 ok/pass, 1 fail, 2 error.")
    parser.add_argument("--version", action="version", version=f"trace {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    def add(name: str, func: Callable, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, parents=[common], help=help_text, description=help_text)
        p.set_defaults(func=func)
        return p

    p = add("compile", cmd_compile, "compile contract/scenario YAML to KCT/KST and print diagnostics")
    p.add_argument("files", nargs="+", metavar="yaml")
    p.add_argument("-o", "--out", metavar="DIR", help="write <name>.kct/.kst files here instead of stdout")

    add("check", cmd_check, "compile every contract and scenario in the workspace")

    p = add("run", cmd_run, "run a scenario and print live evidence")
    p.add_argument("scenario")
    p.add_argument("-t", "--target", default=os.environ.get("TRACE_TARGET", "sim"),
                   help="'sim' (built-in simulator) or host:port of trace-agent (default: $TRACE_TARGET or sim)")
    p.add_argument("--run-id", help="explicit run id ([A-Za-z0-9_-]{1,40})")
    p.add_argument("-v", "--verbose", action="store_true", help="print every message, reply and pulse")

    p = add("tune", cmd_tune, "find the priority of one component that meets every contract")
    p.add_argument("scenario")
    p.add_argument("--vary", metavar="COMPONENT[:FLAG]",
                   help="component to tune; FLAG is its priority argument (default: the only observed component "
                        "with a -p argument)")
    p.add_argument("-t", "--target", default=os.environ.get("TRACE_TARGET", "sim"),
                   help="'sim' or host:port of trace-agent (default: $TRACE_TARGET or sim)")
    p.add_argument("--from", dest="low", type=int, help="lowest priority to try (default: chosen from the scenario)")
    p.add_argument("--to", dest="high", type=int, help="highest priority to try")
    p.add_argument("--repeat", type=int, default=3, help="runs per priority (default 3)")
    p.add_argument("--save", action="store_true", help="save the recommended priority as a regression test")

    p = add("fix", cmd_fix, "let an AI model propose priority changes; Trace runs each one and the contracts decide")
    p.add_argument("scenario")
    p.add_argument("-t", "--target", default=os.environ.get("TRACE_TARGET", "sim"),
                   help="'sim' or host:port of trace-agent (default: $TRACE_TARGET or sim)")
    p.add_argument("--experiments", type=int, default=5, help="proposals to test at most (default 5)")
    p.add_argument("--repeat", type=int, default=3, help="clean runs needed to accept a change (default 3)")
    p.add_argument("--save", action="store_true", help="save a change that worked as a regression test")

    p = add("runs", cmd_runs, "list recorded runs")
    p.add_argument("-n", "--limit", type=int, default=30)

    p = add("show", cmd_show, "show a run's verdict, violations and latency ('latest' or an id prefix)")
    p.add_argument("run_id")
    p.add_argument("-n", "--limit", type=int, default=12, help="violations to list (spread over rules)")
    p.add_argument("--all", action="store_true", help="list every violation")

    p = add("why", cmd_why, "name the thread that had the CPU while a reply was late (from the kernel trace)")
    p.add_argument("run_id")
    p.add_argument("seq", nargs="?", type=int, help="a late-reply violation (default: one example per cause)")

    p = add("report", cmd_report, "write the standalone HTML evidence report of a run")
    p.add_argument("run_id")
    p.add_argument("-o", "--output", metavar="FILE", help="default: <ws>/.trace/reports/<run_id>.html")
    p.add_argument("--open", action="store_true", help="open the report in a browser")

    p = add("regress", cmd_regress, "turn a failing run into a regression scenario")
    p.add_argument("run_id")
    p.add_argument("--name", help="regression name (default regress_<scenario>_<short id>)")

    p = add("serve", cmd_serve, "start Trace Studio and the HTTP API")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("-p", "--port", type=int, default=8787)
    p.add_argument("--open", action="store_true", help="open Studio in a browser")

    p = add("demo", cmd_demo, "open Studio on real QNX runs that were recorded (no QNX, no API key needed)")
    p.add_argument("-p", "--port", type=int, default=8788)
    p.add_argument("--no-open", action="store_true", help="do not open a browser")

    p = add("sim", cmd_sim, "run the simulator (speaks the agent protocol; all output is SIMULATED)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("-p", "--port", type=int, default=7878)

    p = add("doctor", cmd_doctor, "check the environment, workspace, AI key and target reachability")
    p.add_argument("-t", "--target", action="append", metavar="HOST:PORT", help="agent to probe (repeatable)")
    p.add_argument("--timeout", type=float, default=3.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    workspace = getattr(args, "workspace", None) or os.environ.get("TRACE_WORKSPACE")
    load_env(*(start for start in (os.getcwd(), workspace) if start))
    if not getattr(args, "func", None):
        parser.print_help()
        return EXIT_ERROR
    style = Style(sys.stdout, color=False if args.no_color else None)
    try:
        return int(args.func(args, style) or 0)
    except SystemExit as exc:
        return int(exc.code or 0)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return EXIT_OK
    except OSError as exc:
        # Windows reports a closed pipe ("trace why latest | head") as EINVAL.
        if os.name != "nt" or exc.errno != errno.EINVAL or exc.filename is not None or sys.stdout.isatty():
            raise
        sys.stdout = open(os.devnull, "w")
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
